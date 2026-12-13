"""Fail-closed Main presentation checks; classification policy is separate."""
from dataclasses import dataclass
import re
from bs4 import BeautifulSoup

_HEADINGS = re.compile(r'(?m)^[^\w<\n]*<b>(Коли|Де|Про проєкт|Мета|Портрет учасників|Для кого|В програмі|Фінансування|Внесок для підтвердження участі|Внесок учасника|Важливо|Варто знати|Дедлайн):</b>[ \t]*')


def sections(payload: str) -> dict[str, str]:
    matches=list(_HEADINGS.finditer(payload))
    result={}
    for index, match in enumerate(matches):
        end=matches[index+1].start() if index+1<len(matches) else len(payload)
        body=payload[match.end():end]
        body=re.split(r'(?m)^[^\w<\n]*<a\b',body,maxsplit=1)[0]
        # v2 renames the profile heading; checks keep one canonical key.
        key='Портрет учасників' if match.group(1)=='Для кого' else match.group(1)
        result[key]=body.strip()
    return result


def plain(value: str) -> str:
    if '<' not in value and '&' not in value:
        return value
    return BeautifulSoup(value,'html.parser').get_text(' ',strip=True)

@dataclass(frozen=True)
class Findings:
    blocking: tuple[str, ...] = ()
    suspicious: tuple[str, ...] = ()

def inspect_card(source: str, payload: str) -> Findings:
    profile=plain(sections(payload).get('Портрет учасників',''))
    if re.search(r'(?:^|\n)[•\- \t]*(?:фінансування|фінансові\s+умови|costs?\s+covered|funding)(?:\s+(?:від|by|from)\b|\s*:|\s*$)',profile,re.I):
        return Findings(('PROFILE_SECTION_LEAK',))
    fields=sections(payload)
    errors=[]
    # Source-declared programme only: never infer one from a title or a
    # narrative mention. Empty headings do not invent missing source facts.
    from .card import _lines, _is_decoration, _main_is_section_boundary, _main_travel_requirements
    # v2 lists hard restrictions (e.g. travel origin) in «Варто знати».
    important = ' '.join(plain(sections(payload).get(key, '')) for key in ('Важливо', 'Варто знати'))
    normalized_profile = ' '.join(f'{profile} {important}'.casefold().split())
    for requirement in _main_travel_requirements(source):
        if ' '.join(requirement.casefold().rstrip('.!').split()) not in normalized_profile:
            errors.append('MISSING_MANDATORY_TRAVEL_REQUIREMENT')
    source_lines = _lines(source)
    explicit_programme = False
    for index, line in enumerate(source_lines):
        heading = re.fullmatch(r'(?:тема|у\s+програмі|program(?:me)?|agenda)\s*(?::\s*(.*)|$)', line, re.I)
        if heading:
            body = heading.group(1) or next((value for value in source_lines[index + 1:]
                                            if not _is_decoration(value)), '')
            if body and not _main_is_section_boundary(body) and re.search(r'\w', body):
                explicit_programme = True
    if explicit_programme and not re.search(r'\w', plain(fields.get('В програмі', ''))):
        errors.append('MISSING_EXPLICIT_PROGRAMME')
    soup=BeautifulSoup(payload,'html.parser')
    if any(tag.name not in {'b','a','i'} or (tag.attrs and (tag.name!='a' or set(tag.attrs)!={'href'})) for tag in soup.find_all()):
        errors.append('UNSAFE_HTML')
    # v1: bold title, blank line. v2: optional country flag, bold heading,
    # optional italic project title, blank line.
    if not re.match(r'^(?:(?:[\U0001F1E6-\U0001F1FF]{2})+ )?<b>[^\n]+</b>\n(?:<i>[^\n]+</i>\n)?\n',payload):
        errors.append('TITLE_SPACING')
    venue=plain(fields.get('Де',''))
    if not venue or len(venue)>140 or '\n' in fields.get('Де','') or re.search(r'about the project|про про[єе]кт|фінансування|https?://',venue,re.I):
        errors.append('VENUE_SECTION_LEAK')
    if re.search(r'https?://(?:t\.me|telegram\.me)/',payload,re.I):
        errors.append('SOURCE_URL_LEAK')
    for key in ('Портрет учасників','Фінансування','Внесок для підтвердження участі','Внесок учасника','Важливо','Варто знати'):
        if re.search(r'щоб\s+(?:взяти|подати)|заповніть|подати\s+заявку|to\s+apply|детальний\s+опис',plain(fields.get(key,'')),re.I):
            errors.append('CTA_SECTION_LEAK')
    headings=['Портрет учасників' if m.group(1)=='Для кого' else m.group(1) for m in _HEADINGS.finditer(payload)]
    if len(headings)!=len(set(headings)):
        errors.append('DUPLICATE_SECTION')
    for key,body in fields.items():
        lines=[line.strip() for line in plain(body).splitlines() if line.strip()]
        bullets=[line.lstrip('•- ').casefold() for line in lines if line.startswith('•')]
        if len(bullets)!=len(set(bullets)) or any(not value or re.fullmatch(r'(?:вік|age|робоча мова|мова)[: ]*',value) for value in bullets):
            errors.append('MALFORMED_BULLETS')
        from .card import _is_fragment_bullet
        if any(_is_fragment_bullet(line.lstrip('•- ')) for line in lines if line.startswith('•')):
            errors.append('FRAGMENTED_BULLETS')
        if key in {'Мета','Про проєкт','В програмі'} and re.search(r'\d+\s*(?:€|eur\b|грн\b|uah\b)|participants?\s+must|учасники\s+повинні|відшкод\w*|компенсаці\w*\s+проїзду|reimburse\w*|не\s+покрива\w*',plain(body),re.I):
            errors.append('BINDING_FACT_IN_DESCRIPTION')
    if errors:
        return Findings(tuple(dict.fromkeys(errors)))
    money=re.compile(r'(\d+(?:[.,]\d+)?)[ \t\n]*(€|євро|eur|грн|uah|долар\w*|usd|\$)',re.I)
    def amounts(value):
        return {(m.group(1).replace(',','.'), {'євро':'eur','€':'eur','грн':'uah','доларів':'usd','$':'usd'}.get(m.group(2).casefold(),m.group(2).casefold())) for m in money.finditer(value)}
    if not amounts(source).issubset(amounts(plain(payload))):
        return Findings(('MISSING_SOURCE_AMOUNT',))
    from .card import _cyrillic_share, _deadline, _deadline_display
    deadline=_deadline(source)
    if deadline:
        def date_key(value):
            return re.sub(r'[^\w]+',' ',value.casefold()).split()
        shown=date_key(plain(sections(payload).get('Дедлайн','')))
        # v2 writes every date as «4 листопада 2026»; a year the source left
        # out may be added from the post date, nothing else may differ.
        normalized=date_key(_deadline_display(deadline))
        # A time the source gives on another deadline line («Дедлайн
        # заповнення аплікаційної форми 15.12.2026 23:59») may be added too.
        source_times={part for line in source.splitlines() if re.search(r'дедлайн|deadline',line,re.I)
                      for time in re.findall(r'\b\d{1,2}:\d{2}\b',line) for part in time.split(':')}
        added_year=[token for token in shown if token not in normalized and token not in source_times]
        if date_key(deadline)!=shown and not (
                [token for token in shown if token in normalized]==normalized
                and all(re.fullmatch(r'20\d\d',token) for token in added_year)):
            return Findings(('DEADLINE_MISMATCH',))
    for key in ('Мета','Про проєкт','В програмі'):
        value=plain(sections(payload).get(key,''))
        # Foreign organiser names in a Ukrainian sentence are fine
        # («… від SALTO Inclusion & Diversity, SALTO EECA …»).
        if len(re.findall(r'\b[A-Za-z]{3,}\b',value))>=6 and _cyrillic_share(value)<0.7:
            return Findings((),('FOREIGN_DESCRIPTION',))
    return Findings()
