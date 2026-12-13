"""Narrow presentation-only evidence. Never an input to eligibility rules.

Only Ukrainian labelled identity and contiguous finance/participant-cost blocks
are supported. Unknown syntax, source financial terms and conflicts are a no-op.
"""
import hashlib
import re
import unicodedata
from datetime import date
from urllib.parse import urlsplit

from .models import evidence_binding
from .extraction import extract_venue_evidence

VERSION = 'uk-finance-v1'
MAX_TEXT = 30_000


def _norm(value):
    return ' '.join(unicodedata.normalize('NFKC', value).casefold().split())


def _identity(text):
    match = re.search(r'про[єе]кт\s*:\s*(.+?)\s+коли\s*:\s*(.+?)\s+де\s*:\s*(.+?)\s+тобі\s+можна\s+подавати', text, re.I | re.S)
    if not match:
        return None
    from .rules import _dates_in

    title, dates, venue = (_norm(value) for value in match.groups())
    # A complete explicit year is mandatory: never infer it from fetch time.
    if not re.search(r'\b20\d{2}\b', dates):
        return None
    days = tuple(sorted(set(_dates_in(dates, date(2000, 1, 1)))))
    if len(days) != 2:
        return None
    return title, days, venue


def extract_presentation(post, *, application_url, document_url, text):
    """Accept only a fetched source-linked concrete Google application body."""
    if len(text) > MAX_TEXT or application_url not in post.links:
        return None
    start, end = urlsplit(application_url), urlsplit(document_url)
    if (start.scheme != 'https' or start.hostname not in {'forms.gle', 'docs.google.com'}
            or end.scheme != 'https' or end.hostname != 'docs.google.com'
            or not re.fullmatch(r'/forms/d/(?:e/)?[A-Za-z0-9_-]+/viewform', end.path)
            or end.username or end.password or end.port not in {None, 443}):
        return None
    identity = _identity(post.text)
    if not identity or identity != _identity(text):
        return None
    # Recruitment identity is distinct from event identity. Explicit declarations
    # require a single matching declaration on both sides; unknown syntax is not
    # permission to import another sending/supporting NGO's conditional fee.
    sender_pattern = r'(?:організація\s*[-–—]\s*відправник|відправляюча\s+організація|підтримуюча\s+організація|sending\s+organi[sz]ation|supporting\s+organi[sz]ation)\s*:\s*([^\n\r]+)'
    senders = [{_norm(value).strip(' .;') for value in re.findall(sender_pattern, body, re.I)}
               for body in (post.text, text)]
    if any(senders) and (len(senders[0]) != 1 or senders[0] != senders[1]):
        return None
    venue = extract_venue_evidence('Де: ' + identity[2])
    if not venue.country or venue.country == 'Ukraine' or venue.modality != 'physical':
        return None
    deadlines = [re.findall(r'дедлайн\s+подачі\s*:\s*(\d{1,2}\.\d{1,2}\.\d{2,4})', body, re.I)
                 for body in (post.text, text)]
    if not deadlines[0] or deadlines[0] != deadlines[1]:
        return None
    # Explicit current terms must never be replaced by an older application.
    if re.search(r'фінанс|внесок|витрати|компенс|страхув|оплач|покрива|безкоштов|відшкодов|квитк|кошт|проїзд', post.text, re.I):
        return None
    block = re.search(r'Фінансові умови:\s*(.+?)\s*Витрати учасника:\s*(.+?)\s*Слідкуйте за новинами', text, re.S | re.I)
    if not block:
        return None
    if (len(re.findall(r'Фінансові\s+умови\s*:', text, re.I)) != 1
            or len(re.findall(r'Витрати\s+учасника\s*:', text, re.I)) != 1
            or re.search(r'оновлен\w*\s+фінанс', text, re.I)):
        return None
    # Display quotes are not link-policy inputs. Suppress, rather than strip or
    # silently publish URL-bearing financial prose (including Telegram autolinks).
    if re.search(r'(?:[a-z][a-z0-9+.-]*:|//|www\.|\b[\w-]+\.(?:[a-z]{2,})(?:/|\b))',
                 block.group(1) + ' ' + block.group(2), re.I):
        return None
    # Financial prose outside the supported section may be a competing update.
    outside = text[:block.start()] + text[block.end():]
    if re.search(r'фінанс|внесок|витрати|компенс|страхув|оплач|покрива|відшкодов|квитк|кошт|проїзд', outside, re.I):
        return None
    # Preserve full spans, including negative coverage and all qualifiers.
    digest = hashlib.sha256(text.encode()).hexdigest()
    fields = {}
    for name, group in [('funding', 1), ('participant_costs', 2)]:
        span = block.span(group)
        fields[name] = {'quote': text[slice(*span)], 'span': list(span),
                        'url': document_url, 'document_sha256': digest,
                        'source_binding': evidence_binding(post), 'extractor': VERSION}
    return {'version': VERSION, 'application_url': application_url,
            'document_url': document_url, 'document_text': text,
            'source_binding': evidence_binding(post), 'fields': fields}


def aggregate_presentation(post, documents):
    """Fail closed instead of choosing financial truth by source-link order."""
    candidates = []
    for application_url, document in documents:
        if document.role != 'application':
            continue
        candidate = extract_presentation(post, application_url=application_url,
            document_url=document.url, text=document.text)
        if candidate is not None:
            candidates.append(candidate)
    signatures = {tuple(_norm(candidate['fields'][name]['quote'])
                  for name in ('funding', 'participant_costs')) for candidate in candidates}
    if len(signatures) != 1:
        return None
    return min(candidates, key=lambda candidate: (candidate['application_url'], candidate['document_url']))


def validated_presentation(post):
    evidence = getattr(post, 'evidence', None)
    data = getattr(evidence, 'presentation', None)
    if not isinstance(data, dict) or evidence.applications_closed:
        return None
    if data.get('version') != VERSION or data.get('source_binding') != evidence_binding(post):
        return None
    if not all(isinstance(data.get(key), str) for key in ('application_url', 'document_url', 'document_text')):
        return None
    rebuilt = extract_presentation(post, application_url=data['application_url'],
                                   document_url=data['document_url'], text=data['document_text'])
    return rebuilt if rebuilt == data else None
