"""Opt-in, timestamp-bounded Erasmus+ participant-facing short formats.

No wall-clock defaults: activation must be deliberately supplied after review.
"""
import re
from urllib.parse import urlsplit
from dataclasses import dataclass
from datetime import datetime, timezone


@dataclass(frozen=True)
class FutureErasmusFormats:
    enabled: bool = False
    activate_after: datetime | None = None

    def permits(self, posted_at) -> bool:
        if isinstance(posted_at, str):
            try:
                posted_at = datetime.fromisoformat(posted_at.replace('Z', '+00:00'))
            except ValueError:
                return False
        return bool(self.enabled and self.activate_after is not None
                    and posted_at is not None and posted_at.utcoffset() is not None
                    and posted_at.astimezone(timezone.utc) > self.activate_after)


# New recognition is anchored to an explicit event declaration, not arbitrary
# Erasmus co-occurrence. A bare SALTO link, TCA acronym or organizer bio is not proof.
_ERASMUS = r'(?:Erasmus\s*\+|Erasmus\s+Plus|Еразмус\s*\+)'
_FORMAT = r'(?:forum|форум|seminar|семінар|study\s+visit|навчальний\s+візит)'
_TITLE = r'(?:«[^«»\n]{1,120}»|“[^“”\n]{1,120}”|"[^"\n]{1,120}")'
# Complete heading grammar, not a prefix followed by unrestricted prose.
# Only a paired project title may follow the programme/type declaration.
# Unknown narrative tails fail closed; this is deliberately not general NLU.
_DECLARATION = re.compile(
    rf'^(?:#\w+\s+)*(?:{_ERASMUS}\s+(?:TCA\s+)?(?:{_TITLE}\s*[—–:-]\s*)?(?:international\s+|міжнародний\s+)?(?P<front>{_FORMAT})\b'
    rf'|(?:international\s+|міжнародний\s+)?(?P<back>{_FORMAT})\s+(?:(?:у\s+межах(?:\s+програми)?|за\s+програмою|under(?:\s+the)?(?:\s+programme)?)\s+)?{_ERASMUS}(?:\s+programme)?)'
    rf'(?:\s+{_TITLE})?\s*', re.I)


def _format_declarations(text):
    # Conservative programme boundary for this opt-in branch only. Existing
    # exchanges/courses are intentionally outside this policy change.
    if re.search(r'\b(?:mundus|masters?|ESC)\b|магістр|магістер|european\s+solidarity\s+corps|корпус\w*\s+солідарност', text, re.I):
        return []
    result = []
    for raw in re.finditer(r'[^.!?;\n]+', text):
        statement = raw.group().strip()
        offset = raw.start() + len(raw.group()) - len(raw.group().lstrip())
        match = _DECLARATION.fullmatch(statement)
        if match:
            token = (match.group('front') or match.group('back')).casefold()
            label = ('Форум Erasmus+' if token in {'forum', 'форум'} else
                     'Семінар Erasmus+' if token in {'seminar', 'семінар'} else
                     'Навчальний візит Erasmus+')
            group = 'front' if match.group('front') else 'back'
            start, end = match.span(group)
            result.append((statement, label, (offset + start, offset + end)))
    return result


def format_statements(text):
    return [(statement, label) for statement, label, _ in _format_declarations(text)]


def format_label(text):
    statements = format_statements(text)
    return statements[0][1] if statements else None


def salto_application_url(url):
    """The official SALTO numbered application endpoint, not arbitrary pages."""
    if any(ord(char) < 32 or ord(char) == 127 for char in url) or '\\' in url:
        return False
    try:
        p = urlsplit(url)
        return bool(p.scheme == 'https' and p.netloc in {'salto-youth.net', 'www.salto-youth.net'}
                    and not p.query and not p.fragment
                    and re.fullmatch(r'/tools/european-training-calendar/application-procedure/[0-9]+/', p.path))
    except ValueError:
        return False


def excluded_occurrences_authorized(text, term):
    """Waive only exact format terms, and only their declaration occurrences."""
    if term.casefold() not in {'forum', 'форум', 'seminar', 'семінар', 'study visit', 'навчальний візит'}:
        return False
    spans = {span for _, _, span in _format_declarations(text)}
    occurrences = list(re.finditer(re.escape(term), text, re.I))
    # A whole sentence is never an authorization: each excluded occurrence
    # must be exactly the format token captured by a supported declaration.
    return bool(occurrences) and all(match.span() in spans for match in occurrences)
