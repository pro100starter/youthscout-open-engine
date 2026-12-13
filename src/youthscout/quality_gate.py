"""Bounded, persistent quality review before any Telegram dispatch.

One attempt per observation, including errors/timeouts/crashes. Never an agent loop.
"""
from dataclasses import dataclass
from pathlib import Path
import hashlib
import json
import re
import sqlite3
import os
import subprocess

from .card_quality import inspect_card, sections, _HEADINGS
from bs4 import BeautifulSoup

POLICY_VERSION='main-quality-v1'

class QualityBlocked(ValueError):
    pass

@dataclass(frozen=True)
class QualityPolicy:
    enabled: bool = False
    max_ai_per_day: int = 6
    max_request_bytes: int = 16000
    timeout_seconds: int = 40
    reviewer_command: tuple[str, ...] = ()


def load_quality_policy(path: Path) -> QualityPolicy:
    try:
        raw=json.loads(Path(path).read_text())
    except (OSError,ValueError):
        raise ValueError('cannot load quality policy') from None
    fields={'enabled','max_ai_per_day','max_request_bytes','timeout_seconds','reviewer_command'}
    if not isinstance(raw,dict) or set(raw)!=fields or type(raw['enabled']) is not bool:
        raise ValueError('invalid quality policy fields')
    for name,minimum,maximum in [('max_ai_per_day',0,24),('max_request_bytes',1000,16000),('timeout_seconds',5,60)]:
        if type(raw[name]) is not int or not minimum<=raw[name]<=maximum:
            raise ValueError('quality policy limit out of range')
    command=raw['reviewer_command']
    if not isinstance(command,list) or len(command)!=2 or any(not isinstance(value,str) or not Path(value).is_absolute() for value in command):
        raise ValueError('quality reviewer requires absolute interpreter and script paths')
    return QualityPolicy(**dict(raw,reviewer_command=tuple(command)))


def protected_view(payload):
    """Only existing purpose/programme bodies may change, not other fields/CTAs."""
    matches=list(_HEADINGS.finditer(payload))
    for index in range(len(matches)-1,-1,-1):
        match=matches[index]
        if match.group(1) not in {'Мета','В програмі'}:
            continue
        end=matches[index+1].start() if index+1<len(matches) else len(payload)
        anchor=re.search(r'(?m)^<a\b',payload[match.end():end])
        if anchor:
            end=match.end()+anchor.start()
        payload=payload[:match.end()]+'<DESCRIPTION>\n\n'+payload[end:]
    return payload


def _validate_response(response, observation, original):
    if not isinstance(response,dict) or set(response)-{'verdict','card_html','reason','usage'}:
        raise QualityBlocked('INVALID_AI_RESPONSE')
    if not isinstance(response.get('verdict'),str) or response['verdict'] not in {'ok','repair','block'}:
        raise QualityBlocked('INVALID_AI_RESPONSE')
    if response['verdict']=='block':
        raise QualityBlocked('AI_REJECTED_CARD')
    repaired=response.get('card_html') if response['verdict']=='repair' else original
    if not isinstance(repaired,str) or not 1<=len(repaired)<=1800:
        raise QualityBlocked('INVALID_AI_CARD')
    if protected_view(repaired)!=protected_view(original):
        raise QualityBlocked('AI_CHANGED_PROTECTED_FIELDS')
    hrefs=lambda value:[tag.get('href') for tag in BeautifulSoup(value,'html.parser').find_all('a')]
    if hrefs(repaired)!=hrefs(original):
        raise QualityBlocked('AI_CHANGED_LINKS')
    for key,body in sections(repaired).items():
        if key in {'Мета','В програмі'} and BeautifulSoup(body,'html.parser').find() is not None:
            raise QualityBlocked('AI_ADDED_DESCRIPTION_MARKUP')
    numbers=lambda value: sorted(re.findall(r'\d+(?:[.:,]\d+)*',value))
    if numbers(repaired)!=numbers(original):
        raise QualityBlocked('AI_CHANGED_FACTS')
    findings=inspect_card(observation.text,repaired)
    if findings.blocking or findings.suspicious:
        raise QualityBlocked('AI_REPAIR_STILL_INVALID')
    return repaired


class CommandReviewer:
    def __init__(self,policy: QualityPolicy):
        self.policy=policy

    def __call__(self,request):
        command=self.policy.reviewer_command
        if not command or any(not Path(value).is_absolute() for value in command):
            raise QualityBlocked('AI_UNAVAILABLE')
        env={key:value for key,value in os.environ.items() if key in
             {'HOME','PATH','SSL_CERT_FILE','SSL_CERT_DIR','LANG','TZ'}}
        try:
            result=subprocess.run(command,input=json.dumps(request,ensure_ascii=False),
                capture_output=True,text=True,timeout=self.policy.timeout_seconds,env=env)
        except (subprocess.TimeoutExpired,OSError):
            raise QualityBlocked('AI_UNAVAILABLE') from None
        if result.returncode or len(result.stdout.encode())>16000:
            raise QualityBlocked('AI_UNAVAILABLE')
        try:
            return json.loads(result.stdout)
        except ValueError:
            raise QualityBlocked('INVALID_AI_RESPONSE') from None


class QualityGate:
    def __init__(self, db_path: Path, *, policy: QualityPolicy, reviewer=None):
        self.path=Path(db_path)
        self.policy=policy
        self.reviewer=reviewer
        with self._db() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS card_quality(
                    id INTEGER PRIMARY KEY,
                    observation_id INTEGER NOT NULL REFERENCES observations(id),
                    source_hash TEXT NOT NULL,
                    payload_hash TEXT NOT NULL,
                    policy_version TEXT NOT NULL,
                    status TEXT NOT NULL,
                    payload_text TEXT NOT NULL,
                    reason TEXT NOT NULL DEFAULT '',
                    ai_attempted INTEGER NOT NULL DEFAULT 0,
                    input_tokens INTEGER NOT NULL DEFAULT 0,
                    output_tokens INTEGER NOT NULL DEFAULT 0,
                    cached_tokens INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(observation_id,source_hash,payload_hash,policy_version)
                );
                CREATE UNIQUE INDEX IF NOT EXISTS card_quality_one_ai_attempt
                    ON card_quality(observation_id) WHERE ai_attempted=1;
            ''')

    def _db(self):
        db=sqlite3.connect(self.path,timeout=10)
        db.row_factory=sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        return db

    def _finish(self,key,status,payload,reason='',usage=None):
        usage=usage if isinstance(usage,dict) else {}
        def count(name):
            value=usage.get(name,0)
            return value if type(value) is int and 0<=value<=1000000 else 0
        with self._db() as db:
            db.execute('''UPDATE card_quality SET status=?,payload_text=?,reason=?,
                       input_tokens=?,output_tokens=?,cached_tokens=?,updated_at=CURRENT_TIMESTAMP
                       WHERE id=?''',(status,payload,reason,count('input_tokens'),count('output_tokens'),count('cached_tokens'),key))

    def evaluate(self,observation,payload: str) -> str:
        if not self.policy.enabled:
            return payload
        findings=inspect_card(observation.text,payload)
        source_hash=hashlib.sha256(observation.text.encode()).hexdigest()
        payload_hash=hashlib.sha256(payload.encode()).hexdigest()
        keyvalues=(observation.id,source_hash,payload_hash,POLICY_VERSION)
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            cached=db.execute('''SELECT * FROM card_quality WHERE observation_id=?
                AND source_hash=? AND payload_hash=? AND policy_version=?''',keyvalues).fetchone()
            if cached:
                if cached['status'] in {'passed','repaired'}:
                    # Recheck hard invariants even when a result was cached.
                    if inspect_card(observation.text,cached['payload_text']).blocking:
                        raise QualityBlocked('CACHED_CARD_INVALID')
                    return cached['payload_text']
                raise QualityBlocked(cached['reason'] or 'AI_ATTEMPT_INTERRUPTED')
            row=db.execute('''INSERT INTO card_quality(observation_id,source_hash,payload_hash,
                policy_version,status,payload_text) VALUES(?,?,?,?,?,?)''',(*keyvalues,'reserved',payload))
            key=row.lastrowid
            if findings.blocking:
                status,reason='blocked',','.join(findings.blocking)
            elif not findings.suspicious:
                status,reason='passed','LOCAL_CHECKS_OK'
            else:
                status,reason='reserved',''
            db.execute('UPDATE card_quality SET status=?,reason=? WHERE id=?',(status,reason,key))
        if status=='passed':
            return payload
        if status=='blocked':
            raise QualityBlocked(reason)
        request={'source':observation.text,'card_html':payload,'flags':list(findings.suspicious)}
        # Reservation is durable BEFORE invoking a network-capable reviewer.
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            daily=db.execute("SELECT COUNT(*) FROM card_quality WHERE ai_attempted=1 AND date(created_at)=date('now')").fetchone()[0]
            request_size=len(json.dumps(request,ensure_ascii=False).encode())
            spent=db.execute('SELECT 1 FROM card_quality WHERE observation_id=? AND ai_attempted=1',(observation.id,)).fetchone()
            if spent:
                reason='AI_ALREADY_ATTEMPTED'
            elif request_size>self.policy.max_request_bytes:
                reason='AI_INPUT_BUDGET'
            elif daily>=self.policy.max_ai_per_day:
                reason='AI_DAILY_BUDGET'
            else:
                reason=''
            if reason:
                db.execute("UPDATE card_quality SET status='blocked',reason=? WHERE id=?",(reason,key))
            else:
                db.execute('UPDATE card_quality SET ai_attempted=1 WHERE id=?',(key,))
        if reason:
            raise QualityBlocked(reason)
        response=None
        try:
            if self.reviewer is None:
                raise QualityBlocked('AI_UNAVAILABLE')
            response=self.reviewer(request)
            repaired=_validate_response(response,observation,payload)
        except (QualityBlocked,TimeoutError,OSError,ValueError) as exc:
            reason=str(exc) if isinstance(exc,QualityBlocked) else 'AI_UNAVAILABLE'
            self._finish(key,'blocked',payload,reason,response.get('usage') if isinstance(response,dict) else None)
            raise QualityBlocked(reason) from None
        self._finish(key,'repaired' if repaired!=payload else 'passed',repaired,
                     'AI_REVIEW_OK',response.get('usage'))
        return repaired
