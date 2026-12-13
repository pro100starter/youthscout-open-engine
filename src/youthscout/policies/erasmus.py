import re
import json
from importlib.resources import files
import unicodedata
from datetime import date, datetime
from urllib.parse import urlparse
from ..extraction import extract_venue_evidence
from ..models import Decision, Post, SourceRule, evidence_binding

def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold()
    text = text.replace("моложіж", "молодіж")
    text = re.sub(r"[‐‑‒–—−]", "-", text)
    text = re.sub(r"[^\w+#]+", " ", text, flags=re.UNICODE)
    return re.sub(r"\s+", " ", text).strip()

def _matches(text: str, terms: tuple[str, ...]) -> tuple[str, ...]:
    n = normalize(text)
    return tuple(term for term in terms if normalize(term) in n)

def _has_direct_link(links: tuple[str, ...]) -> bool:
    for link in links:
        host = urlparse(link).netloc.casefold().removeprefix("www.")
        if host and host not in {"t.me", "telegram.me"}:
            return True
    return False

_POLICY_DATA = json.loads(files(__package__).joinpath("erasmus.json").read_text(encoding="utf-8"))
_FULL_FUNDING_ITEMS = tuple(_POLICY_DATA["full_funding_items"])


def _full_funding_evidence(text: str) -> bool:
    """True when the post states the Erasmus+ mobility funding formula:
    (near-)100% coverage of at least two of food / lodging / travel.

    This is the canonical funding language of Ukrainian Erasmus+ sending
    organisations (fully funded training courses and youth exchanges), and is
    treated as Erasmus evidence only when every other hard gate — program
    type, venue, deadlines, direct application link — has already passed.
    Negated coverage ("не покривається") and participant-paid phrasing do
    not count.
    """
    n = normalize(text)
    if "не покрива" in n or "не покрит" in n:
        return False
    if not re.search(r"\b100\b|відсотк\w*|повністю|повне|повних|fully", n):
        return False
    if not re.search(
        r"покрива(?:ється|ються|є)|покриття|забезпеч\w*|відшкод\w*|"
        r"cover(?:ed|s|ing)?",
        n,
    ):
        return False
    matched_items = sum(1 for item in _FULL_FUNDING_ITEMS if item in n)
    return matched_items >= 2


_MONTHS = {
    "january": 1, "jan": 1, "січня": 1,
    "february": 2, "feb": 2, "лютого": 2,
    "march": 3, "mar": 3, "березня": 3,
    "april": 4, "apr": 4, "квітня": 4,
    "may": 5, "травня": 5,
    "june": 6, "jun": 6, "червня": 6,
    "july": 7, "jul": 7, "липня": 7,
    "august": 8, "aug": 8, "серпня": 8,
    "september": 9, "sep": 9, "вересня": 9,
    "october": 10, "oct": 10, "жовтня": 10,
    "november": 11, "nov": 11, "листопада": 11,
    "december": 12, "dec": 12, "грудня": 12,
}
_MONTH_PATTERN = "|".join(sorted((re.escape(month) for month in _MONTHS), key=len, reverse=True))
MAX_UNDATED_POST_AGE_DAYS = _POLICY_DATA["max_undated_post_age_days"]


def _label_values(text: str, labels: str):
    lines: list[str] = []
    for raw in text.splitlines():
        normalized = re.sub(r"\s+", " ", raw).strip()
        if not normalized:
            continue
        lines.extend(
            statement.strip()
            for statement in re.split(r"(?<=[.!?])\s+", normalized)
            if statement.strip()
        )
    pattern = re.compile(
        rf"(?:^|[.!?]\s+)(?:{labels})"
        rf"(?:(?:\s*[:?]\s*|\s+[‐‑‒–—−-]\s*)(.*)|\s*)$",
        re.I,
    )
    seen: set[str] = set()
    for index, line in enumerate(lines):
        match = pattern.search(line)
        if not match:
            continue
        inline = (match.group(1) or "").strip()
        if inline:
            if inline not in seen:
                seen.add(inline)
                yield inline
            continue
        for following in lines[index + 1 :]:
            if not following or not any(char.isalnum() for char in following):
                continue
            if following not in seen:
                seen.add(following)
                yield following
            break
    inline_pattern = re.compile(
        rf"\b(?:{labels})(?:\s*[:?]\s*|\s+[‐‑‒–—−-]\s*)([^\n]{{1,100}})",
        re.I,
    )
    direct_numeric_pattern = re.compile(rf"\b(?:{labels})\s+(\d[^\n]{{0,99}})", re.I)
    for line in lines:
        for fallback in (inline_pattern, direct_numeric_pattern):
            for match in fallback.finditer(line):
                value = match.group(1).strip()
                if value and value not in seen:
                    seen.add(value)
                    yield value

def _dates_in(text: str, today: date) -> list[date]:
    # A trailing year belongs to both ends of this explicit named-month range,
    # not to unrelated dates elsewhere in the field or post.
    def shared_range_year(match: re.Match) -> str:
        end_year = int(match.group(5))
        start_month = _MONTHS[match.group(2).casefold()]
        end_month = _MONTHS[match.group(4).casefold()]
        start_year = end_year - (start_month > end_month)
        return (f"{match.group(1)} {match.group(2)} {start_year} – "
                f"{match.group(3)} {match.group(4)} {end_year}")

    text = re.sub(
        rf"(?<!\w)(\d{{1,2}})\s+({_MONTH_PATTERN})\s*[‐‑‒–—−-]\s*"
        rf"(\d{{1,2}})\s+({_MONTH_PATTERN})\s+(20\d{{2}})(?!\d)",
        shared_range_year, text, flags=re.I,
    )
    found: list[date] = []
    for match in re.finditer(
        rf"(?<!\d)(\d{{1,2}})\s*[‐‑‒–—−-]\s*(\d{{1,2}})\s+({_MONTH_PATTERN})(?:\s+(20\d{{2}}))?",
        text,
        re.I,
    ):
        year = int(match.group(4)) if match.group(4) else today.year
        month = _MONTHS[match.group(3).casefold()]
        for day in (match.group(1), match.group(2)):
            try:
                found.append(date(year, month, int(day)))
            except ValueError:
                pass
    for match in re.finditer(
        r"(?<!\d)(\d{1,2})\s*[‐‑‒–—−-]\s*(\d{1,2})[./](\d{1,2})[./](20\d{2})(?!\d)",
        text,
    ):
        for day in (match.group(1), match.group(2)):
            try:
                found.append(date(int(match.group(4)), int(match.group(3)), int(day)))
            except ValueError:
                pass
    for match in re.finditer(r"(?<!\d)(\d{1,2})[./-](\d{1,2})[./-](20\d{2})(?!\d)", text):
        try:
            found.append(date(int(match.group(3)), int(match.group(2)), int(match.group(1))))
        except ValueError:
            pass
    for match in re.finditer(rf"(?<!\d)(\d{{1,2}})\s+({_MONTH_PATTERN})(?:\s+(20\d{{2}}))?", text, re.I):
        year = int(match.group(3)) if match.group(3) else today.year
        try:
            found.append(date(year, _MONTHS[match.group(2).casefold()], int(match.group(1))))
        except ValueError:
            pass
    return found

def _program_dates(text: str, today: date) -> list[date]:
    candidates: list[date] = []
    labels = r"dates?|project\s+dates?|when|коли|дати(?:\s+(?:проєкту|початку))?"
    for value in _label_values(text, labels):
        candidates.extend(_dates_in(value[:100], today))
    flattened = re.sub(r"\s+", " ", text)
    for match in re.finditer(
        r"(?:відбудеться|will\s+take\s+place|takes?\s+place|will\s+be\s+held)"
        r"[^.!?]{0,140}",
        flattened,
        re.I,
    ):
        candidates.extend(_dates_in(match.group(0), today))
    return candidates

def _deadline_dates(text: str, today: date) -> list[date]:
    deadline_dates: list[date] = []
    labels = (
        r"deadline|applications?\s+close(?:s)?|"
        r"дедлайн(?:\s+подачі(?:\s+заявки)?)?|кінцев(?:ий|а)\s+термін|"
        r"подач[аі]\s+заявок\s+до|подати\s+заявк[уи]\s+до|реєстраці[яї]\s+до|реєструйся\s+до"
    )
    for value in _label_values(text, labels):
        deadline_dates.extend(_dates_in(value[:80], today))
    return deadline_dates


def _deadline(text: str, today: date) -> tuple[bool, bool, list[date]]:
    closed = bool(re.search(r"applications?\s+(?:are\s+)?closed|registration\s+closed|набір\s+закрит|реєстраці[яю]\s+закрит|заявк\w*\s+не\s+прийма", text, re.I))
    deadline_dates = _deadline_dates(text, today)
    expired = bool(deadline_dates and max(deadline_dates) < today)
    program_dates = _program_dates(text, today)
    contradictory = bool(
        expired
        and program_dates
        and max(deadline_dates).year < min(program_dates).year
        and max(program_dates) >= today
    )
    return closed or expired, contradictory, program_dates

def _has_program_type(text: str, terms: tuple[str, ...]) -> bool:
    if _matches(text, terms):
        return True
    normalized = normalize(text)
    # Require syntactic programme binding, not same-statement co-occurrence.
    # A quoted project title may separate the designator from its type, as in
    # Erasmus+ “Synthetic Title” — міжнародний тренінг.
    erasmus = r"(?:erasmus(?:\s*\+|plus|\s+plus)|еразмус(?:\s*\+|\s+плюс))"
    title = r'(?:“[^“”\n]{1,120}”|«[^«»\n]{1,120}»|"[^"\n]{1,120}")'
    training = r"\bміжнародний\s+тренінг\b"
    association = (
        rf"\b{erasmus}\s+(?:{title}\s*)?(?:[—–:-]\s*)?{training}"
        # A named programme can state its type without the adjective international.
        # Keep the quoted title and separator mandatory for this additional syntax.
        rf"|\b{erasmus}\s+{title}\s*[—–:-]\s*\bтренінг\b"
        rf"|{training}\s+(?:у\s+межах|за\s+програмою)\s+{erasmus}(?!\w)"
    )
    for statement in re.split(r"[.!?;\n]", text):
        if (
            re.match(rf"(?:#\w+\s+)*(?:{association})", statement.strip(), re.I)
            and not re.search(r"\b(?:не|без|поза)\b", normalize(statement))
        ):
            return True
    return bool(
        re.search(
            r"#?(?:youth_exchange|training_course)|молодіжн\w*\s+обмін|"
            r"erasmus\s*\+?\s+обмін|обміни?\s*/\s*тренінг\s*и?|"
            r"тренінгов\w*\s+курс|тренінг[- ]курс",
            normalized,
        )
    )


def _is_online_information_meeting(text: str) -> bool:
    # Read an explicit venue field before country names in background stories.
    # Consume only an online-only value, not physical venues with online duties.
    # Preserve raw quote spans across soft wraps. Quoted fields are not a
    # declaration of the current venue; do not flatten/strip their punctuation.
    quote_spans = [match.span() for match in re.finditer(
        r'«[^»]*»|“[^”]*”|"[^\"]*"', text,
    )]
    for venue in re.finditer(
        r'''^[^\w\n>«»“”"]*(?:де|місце|where|venue|location)[ \t]*:[ \t]*'''
        r"(?:\n[ \t]*)?(?:(?:повністю|виключно|fully|only)[ \t]+)?"
        r"(?:онлайн|online)(?:[ \t]+only)?[ \t]*[.!]?[ \t]*$",
        text, re.I | re.M,
    ):
        if not any(start <= venue.start() < end for start, end in quote_spans):
            return True
    return bool(
        re.search(
            r"\b(?:online[- ]meeting|google\s+meet|zoom)\b|"
            r"\bонлайн[- ]зустріч\b",
            text,
            re.I,
        )
    )


_OUT_OF_SCOPE_PRIMARY = re.compile(
    r"\b(?:long[- ]term\s+)?volunteering\b|\binternship\b|стажув\w*|"
    r"волонтер(?:ство|ськ\w*|ів|и|ами)?|european\s+solidarity\s+corps|"
    r"європейськ\w*\s+корпус\w*\s+солідарност\w*",
    re.I,
)


_RECRUITMENT_HEADER = re.compile(
    r"(?:ТЕРМІНОВО\s+)?шукаємо\s+(?:заміну\s+)?учасник(?:а|ів)"
    r"\s+на\s+тренінг\s+[ув]\s+[А-ЯІЇЄҐ][а-яіїєґ'’]+[.!]?", re.I,
)
_PROFILE_HEADING = re.compile(r"Профіль\s+учасника\s*:", re.I)


def _recruitment_span(text: str) -> tuple[int, int] | None:
    """Keep raw offsets: only decoration may precede this new syntax.

    A blank/emoji is formatting, not a semantic boundary. Full header syntax
    consumes soft wraps, but not an arbitrary suffix or quoted introduction.
    """
    start = next((i for i, c in enumerate(text) if c.isalnum()), len(text))
    # Quotes/list punctuation are not invisible decoration.
    if any(c in text[:start] for c in '>«»\"“”:-'):
        return None
    match = _RECRUITMENT_HEADER.match(text, start)
    if not match or (match.end() < len(text) and text[match.end()] not in '\r\n'):
        return None
    return match.span()


def _recruitment_type(text: str, span: tuple[int, int], terms: tuple[str, ...]) -> bool:
    """Authorize only a completely parsed current declaration and navigation.

    This is intentionally a closed grammar for the NEW generic-training path,
    not a replacement for the established literal programme policy. Unknown
    context fails closed. No sentence substring or nearest-line inference.
    """
    profile = _PROFILE_HEADING.search(text, span[1])
    end = profile.start() if profile else len(text)
    region = text[span[1]:end]
    # Retain full blocks across blank/emoji/Erasmus separator lines. Decoration
    # has no authority to terminate a declaration or discard unknown prose.
    lines = []
    for raw in region.splitlines():
        line = raw.strip()
        if any(c.isalnum() for c in line):
            lines.append(line)
        elif any(c in line for c in '>«»\"“”'):
            return False
    block = ' '.join(lines)
    date_value = r"\d{1,2}(?:\s*[–—-]\s*\d{1,2})?\s+(?:січня|лютого|березня|квітня|травня|червня|липня|серпня|вересня|жовтня|листопада|грудня)(?:\s+20\d{2})?"
    word = r"[А-ЯІЇЄҐA-Z][а-яіїєґa-z'’]+"
    place = rf"{word}(?:\s+{word})?(?:,\s*{word}(?:\s+{word})?)?"
    type_value = r"(?:Програма\s*:\s*)?(?:Erasmus\+\s+)?(?:Training Course|тренінговий курс)[.!]?"
    field = re.compile(
        rf"(?:Erasmus\s*\+|Місце\s*:\s*{place}|"
        rf"Дати(?: проєкту)?\s*:\s*{date_value}|Дедлайн\s*:\s*{date_value}|{type_value})(?=\s|$)", re.I,
    )
    cursor = 0
    declared = False
    while cursor < len(block):
        match = field.match(block, cursor)
        if not match:
            return False
        value = match[0]
        declared |= bool(re.fullmatch(type_value, value, re.I) and _has_program_type(value, terms))
        cursor = match.end()
        while cursor < len(block) and block[cursor].isspace():
            cursor += 1
    if not profile:
        return declared
    # A literal navigation footer must be a COMPLETE standalone terminal block,
    # outside a fully consumed participant profile, never a quote/experience.
    footer = re.search(
        r"\n[ \t]*\n(?P<footer>Більше про тренінгові курси\s+на (?:нашому )?сайті\.)\s*\Z",
        text[profile.end():], re.I,
    )
    profile_text = text[profile.end():profile.end() + footer.start()] if footer else text[profile.end():]
    role = r"(?:молодіжні\s+працівники|активісти|волонтери|тренери|асистенти)"
    complete_roles = rf"\s*[-•]?\s*{role}(?:\s*(?:,|та|і)\s*{role})*\s*,?\s*(?:\(вік\s*\d{{1,2}}\+\s*\)\.)?\s*"
    return bool(re.fullmatch(complete_roles, profile_text, re.I) and (
        declared or (footer and _has_program_type(footer['footer'], terms))
    ))


def _primary_category_statement(
    text: str,
    terms: tuple[str, ...],
    exclude_terms: tuple[str, ...] = (),
) -> str | None:
    span = _recruitment_span(text)
    recruited_event = re.sub(r"\s+", " ", text[slice(*span)]).strip() if span else None
    # Only the new declaration path interprets profile role lists. Existing
    # primary/type policy elsewhere remains unchanged.
    profile = _PROFILE_HEADING.search(text, span[1]) if span else None
    role = r"(?:молодіжні\s+працівники|активісти|волонтери|тренери|асистенти)"
    role_line = rf"[-•\s]*{role}(?:\s*(?:,|та|і)\s*{role})*\s*,?\s*(?:\(вік)?"
    offset = 0
    for raw_line in text.splitlines(keepends=True):
        start = offset
        offset += len(raw_line)
        if span and start < span[1]:
            continue
        line = re.sub(r"\s+", " ", raw_line).strip()
        for statement in re.split(r"(?<=[.!?])\s+", line):
            if not statement or len(re.findall(r"[A-Za-zА-Яа-яІіЇїЄєҐґ]", statement)) < 4:
                continue
            target = _has_program_type(statement, terms)
            outside = bool(_OUT_OF_SCOPE_PRIMARY.search(statement))
            excluded = bool(_matches(statement, exclude_terms))
            if recruited_event:
                if outside and not target:
                    if profile and start >= profile.end() and re.fullmatch(role_line, statement, re.I):
                        continue
                    return statement
                if excluded:
                    return statement
            elif target or outside or excluded:
                return statement
    return recruited_event

def _post_return_online_workshop_followup(text: str) -> bool:
    """Every excluded workshop mention must be a bounded post-return duty.

    Soft Telegram line wraps belong to the clause; punctuation, blank lines
    and new list items do not. Match the duty itself,
    not a post-wide return signal, so a second independent call stays excluded.
    """
    clauses = re.split(r"[.!?;:,]|\n\s*\n|\n[^\S\n]*[▫🔹•▪●·*–—-]", text)
    duty = re.compile(
        r"\bпісля повернення "
        r"(?:з (?:обміну|мобільності|проєкту|тренінгового курсу) )?"
        r"(?:разом з (?:українською|своєю|нашою) командою )?"
        r"(?:організувати та )?провести (?:\d+(?: \d+)? )?онлайн воркшоп\w*"
    )
    mentions = 0
    for clause in clauses:
        normalized = normalize(clause)
        # Fail closed on negation anywhere in this bounded workshop clause:
        # the matched return phrase may be preceded by «не готові/повинні».
        spans = [] if re.search(r"\bне\b", normalized) else [
            match.span() for match in duty.finditer(normalized)
        ]
        for mention in re.finditer("онлайн воркшоп", normalized):
            mentions += 1
            if not any(start <= mention.start() and mention.end() <= end for start, end in spans):
                return False
    return bool(mentions)


from ..future_formats import FutureErasmusFormats, format_label, excluded_occurrences_authorized


class RuleEngine:
    def __init__(self, today: date | None = None, *, future_erasmus_formats: FutureErasmusFormats = FutureErasmusFormats(), historical_guard=None):
        self.today = today or datetime.now().date()
        self.future_erasmus_formats = future_erasmus_formats
        self.historical_guard = historical_guard

    def decide(self, post: Post, rule: SourceRule) -> Decision:
        decision = self._decide(post, rule)
        if decision.decision == "REVIEW":
            return Decision("REJECT", decision.reason_codes, decision.matched)
        return decision

    def _decide(self, post: Post, rule: SourceRule) -> Decision:
        supplied_evidence = post.evidence
        evidence_is_bound = bool(
            supplied_evidence and supplied_evidence.binding == evidence_binding(post)
        )
        evidence = supplied_evidence if evidence_is_bound else None
        unbound_external = bool(
            supplied_evidence
            and not evidence_is_bound
            and any(
                (
                    supplied_evidence.official_erasmus,
                    supplied_evidence.responsible_organization,
                    supplied_evidence.venue_country,
                    supplied_evidence.official_date_conflict,
                    supplied_evidence.applications_closed,
                    supplied_evidence.evidence_urls,
                    supplied_evidence.authority_unknown,
                )
            )
        )
        must = _matches(post.text, rule.must)
        if evidence and evidence.authoritative and evidence.official_erasmus and not must:
            must = ("OFFICIAL_SOURCE_ERASMUS",)
        if not must and _full_funding_evidence(post.text):
            must = ("FULLY_FUNDED_MOBILITY",)
        any_of = _matches(post.text, rule.any_of)
        excluded = _matches(post.text, rule.exclude)
        matched = {"must": must, "or": any_of, "exclude": excluded}
        n = normalize(post.text)
        digest = bool(re.search(r"\bдайджест\b|\bдобірка\b|digest|актуальні проєкти|opportunit(?:y|ies)\s*[:#]", n))
        legacy_type = _has_program_type(post.text, rule.any_of)
        future_type = bool(not legacy_type and self.future_erasmus_formats.permits(post.posted_at) and format_label(post.text))
        has_program_type = legacy_type or future_type
        if future_type:
            matched['format'] = (format_label(post.text),)
            if self.historical_guard and self.historical_guard(post, self.future_erasmus_formats.activate_after):
                return Decision('REJECT', ('PRE_ACTIVATION_IDENTITY',), matched)
            if re.search(r'\bUkrainians?\s+(?:are\s+)?not\s+eligible\b|українц\w*\s+не\s+можуть\s+брати\s+участь', post.text, re.I):
                return Decision('REJECT', ('UA_INELIGIBLE',), matched)
            if re.search(r'not\s+an?\s+open\s+call|applications?\s+(?:are\s+)?not\s+accepted', post.text, re.I):
                return Decision('REJECT', ('NOT_OPEN_CALL',), matched)
        mixed = digest and has_program_type and (bool(excluded) or len(re.findall(r"(?:youth exchange|training course|internship|volunteering|стажув|волонтер)", n)) >= 2)
        if mixed:
            return Decision("REVIEW", ("MIXED_DIGEST",), matched)
        primary = _primary_category_statement(post.text, rule.any_of, rule.exclude)
        recruitment_span = _recruitment_span(post.text)
        if (
            recruitment_span
            and primary == re.sub(r"\s+", " ", post.text[slice(*recruitment_span)]).strip()
            and not _has_program_type(primary, rule.any_of)
        ):
            has_program_type = _recruitment_type(post.text, recruitment_span, rule.any_of)
        if (
            primary
            and _OUT_OF_SCOPE_PRIMARY.search(primary)
            and not _has_program_type(primary, rule.any_of)
        ):
            return Decision("REJECT", ("PRIMARY_OUT_OF_SCOPE",), matched)
        if _is_online_information_meeting(post.text):
            return Decision("REJECT", ("FULLY_ONLINE",), matched)
        expired, contradictory, program_dates = _deadline(post.text, self.today)
        if evidence and evidence.applications_closed:
            return Decision("REJECT", ("APPLICATION_CLOSED_OFFICIAL",), matched)
        if re.search(r"applications?\s+(?:are\s+)?closed|registration\s+closed|набір\s+закрит|реєстраці[яю]\s+закрит|заявк\w*\s+не\s+прийма", post.text, re.I):
            return Decision("REJECT", ("APPLICATION_CLOSED",), matched)
        if evidence and evidence.official_date_conflict:
            return Decision("REJECT", ("OFFICIAL_DATE_CONFLICT",), matched)
        if contradictory:
            return Decision("REVIEW", ("CONTRADICTORY_DATES",), matched)
        if expired:
            return Decision("REJECT", ("DEADLINE_EXPIRED",), matched)
        if re.search(r"що\s+таке\s+(?:той\s+)?erasmus|what\s+is\s+erasmus|наш\s+досвід|our\s+experience|звіт\s+про\s+участь|повернулися\s+з|проєкт\s+завершив", post.text, re.I):
            return Decision("REJECT", ("NOT_OPEN_CALL",), matched)
        cross_source_only = excluded and set(excluded) <= {"покривають всі витрати"}
        primary_target = bool(primary and _has_program_type(primary, rule.any_of))
        primary_excluded = bool(primary and _matches(primary, rule.exclude))
        incidental = bool(
            re.search(
                r"agenda\s+includes|workshop\s+about|тема\s+(?:курсу|воркшопу)|"
                r"у\s+програмі|participants?\s+with\s+(?:prior\s+)?volunteering\s+experience\s+"
                r"(?:are\s+)?welcome|досвід\s+волонтерства\s+(?:вітається|буде\s+перевагою)",
                post.text,
                re.I,
            )
        )
        if cross_source_only:
            return Decision("REVIEW", ("CROSS_SOURCE_CONFIRMATION_REQUIRED",), matched)
        blocking_excluded = excluded
        if future_type:
            blocking_excluded = tuple(term for term in excluded
                                      if not excluded_occurrences_authorized(post.text, term))
            if blocking_excluded != excluded:
                matched['context'] = ('FUTURE_ERASMUS_FORMAT_DECLARATION',)
        source_venue = extract_venue_evidence(post.text)
        if (
            any(normalize(term) == "онлайн воркшоп" for term in excluded)
            and primary_target
            and not primary_excluded
            and source_venue.country not in {None, "Ukraine"}
            and source_venue.modality == "physical"
            and _post_return_online_workshop_followup(post.text)
        ):
            blocking_excluded = tuple(
                term for term in excluded if normalize(term) != "онлайн воркшоп"
            )
            matched["context"] = ("POST_RETURN_ONLINE_WORKSHOP_FOLLOWUP",)
        online_workshop_blocked = any(
            normalize(term) == "онлайн воркшоп" for term in blocking_excluded
        )
        if blocking_excluded and (
            online_workshop_blocked or primary_excluded or not (primary_target and incidental)
        ):
            return Decision("REJECT", ("SOURCE_EXCLUDE",), matched)
        if not has_program_type:
            return Decision("REJECT", ("OUT_OF_SCOPE",), matched)
        if program_dates and max(program_dates) < self.today:
            return Decision("REJECT", ("PROGRAM_ENDED",), matched)
        if program_dates and min(program_dates) <= self.today <= max(program_dates):
            return Decision("REJECT", ("PROGRAM_STARTED",), matched)
        if (
            not program_dates
            and not _deadline_dates(post.text, self.today)
            and post.posted_at is not None
            and (self.today - post.posted_at.date()).days > MAX_UNDATED_POST_AGE_DAYS
        ):
            return Decision("REVIEW", ("STALE_UNDATED_POST",), matched)
        venue = extract_venue_evidence(post.text)
        if venue.country == "Ukraine" or (evidence and evidence.unsafe_venue_ukraine):
            matched["venue"] = ("Ukraine", "fail_closed")
            return Decision("REJECT", ("VENUE_IN_UKRAINE",), matched)
        if evidence and evidence.venue_conflict:
            return Decision("REVIEW", ("VENUE_CONFLICT",), matched)
        if evidence and evidence.authority_unknown:
            return Decision("REVIEW", ("UNKNOWN_EVIDENCE_AUTHORITY",), matched)
        if evidence and evidence.authoritative and evidence.venue_country:
            venue = type(venue)(evidence.venue_country, venue.modality, "official_source")
        matched["venue"] = tuple(value for value in (venue.country, venue.modality, venue.source) if value)
        if venue.modality == "online":
            return Decision("REJECT", ("FULLY_ONLINE",), matched)
        if venue.country is None:
            reasons = ["MISSING_VENUE"]
            if unbound_external:
                reasons.append("UNBOUND_EXTERNAL_EVIDENCE")
            return Decision("REVIEW", tuple(reasons), matched)
        reasons = []
        if unbound_external:
            reasons.append("UNBOUND_EXTERNAL_EVIDENCE")
        if not must:
            reasons.append("MISSING_ERASMUS_EVIDENCE")
        if not _has_direct_link(post.links):
            reasons.append("MISSING_DIRECT_SOURCE")
        if reasons:
            return Decision("REVIEW", tuple(reasons), matched)
        return Decision("ACCEPT", ("MATCHED_MUST_AND_TYPE",), matched)
