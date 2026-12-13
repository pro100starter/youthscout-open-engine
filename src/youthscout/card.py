import html
import re
from urllib.parse import urlsplit

from .dedup import is_generic_programme_url
from .extraction import extract_venue_evidence
from .link_policy import is_trusted_application_url


MAX_CARD_LENGTH = 1800
_SOCIAL_HOSTS = {"t.me", "telegram.me", "instagram.com", "facebook.com"}
_URL_SHORTENER_HOSTS = {"bit.ly", "cutt.ly", "is.gd", "shorturl.at", "tinyurl.com"}
_IMAGE_PATH = re.compile(r"\.(?:jpg|jpeg|png|webp)(?:$|\?)", re.I)
_IMAGE_HOSTS = frozenset({
    "lh3.googleusercontent.com", "lh4.googleusercontent.com", "lh5.googleusercontent.com",
    "lh6.googleusercontent.com", "i.imgur.com", "i.ibb.co",
})


class CardValidationError(ValueError):
    pass


def _clean(value: str) -> str:
    value = re.sub(r"[\u200b-\u200f\u2060\ufeff]", "", value)
    value = re.sub(r"\s+", " ", value).strip(" \t\n:;|•")
    value = re.sub(r"\s+([,.])", r"\1", value)
    return value


def _display_text(value: str) -> str:
    """Remove redundant semicolons from visible text before HTML escaping.

    Keep the existing punctuation, including ellipses, and leave URL tokens
    untouched. This must never run over assembled HTML or link attributes.
    """
    tokens = re.split(r"(https?://\S+)", value)
    for index in range(0, len(tokens), 2):
        tokens[index] = re.sub(r"([.,:;—–])(?:\s*;)+", r"\1", tokens[index])
    return html.escape("".join(tokens), quote=False)


def _truncate_words(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    shortened = value[:limit].rstrip()
    if " " in shortened:
        shortened = shortened.rsplit(" ", 1)[0]
    return shortened.rstrip(" ,;:")


def _is_decoration(value: str) -> bool:
    value = _clean(value).replace("️", "")
    return not value or not any(char.isalnum() for char in value)


def _lines(text: str) -> list[str]:
    return [line for raw in text.splitlines() if (line := _clean(raw))]


_SECTION_HEADER = re.compile(
    r"^(?:(?:physical\s+)?venue|location|where|де\??|місце(?:\s+проведення)?|локаці[яї]|"
    r"dates?|when|дати(?:\s+(?:проєкту|початку))?|коли|deadline|дедлайн(?:\s+подачі(?:\s+заявки)?)?|"
    r"подача\s+заявок\s+до|costs?\s+covered|funding|financial\s+conditions|фінансування|"
    r"фінансові\s+умови|організатори\s+покривають|contribution|fee|внесок|requirements|"
    r"participant\s+profile|for\s+whom|вимоги|профіль(?:\s+учасник(?:а|ів))?|для\s+кого|"
    r"умови\s+(?:участі|проєкту)|ми\s+шукаємо\s+учасників(?:/ць)?(?:,?\s+які)?|"
    r"participants?|учасники|age(?:\s+of\s+participants)?|вік(?:\s+учасників)?|"
    r"infopack|інфопак|заявка\s+та\s+інфопак|apply|application|подати(?:\s+заявку)?|реєстраці\w*|"
    r"responsible\s+organization|organization|організація|language|мова)$",
    re.I,
)


def _is_section_header(value: str) -> bool:
    return bool(_SECTION_HEADER.match(_clean(value)))


_CTA_BOUNDARY = re.compile(
    r"^(?:щоб\s+подати|подати\s+заявку|apply\s+now|to\s+apply|submit\s+(?:an?\s+)?application|"
    r"більше\s+деталей|more\s+details|підписатися)\b",
    re.I,
)


def _is_section_boundary(value: str) -> bool:
    clean_value = _clean(value)
    label = re.split(r"\s*[:?—–-]\s*", clean_value, maxsplit=1)[0]
    return (
        _is_section_header(clean_value)
        or _is_section_header(label)
        or bool(_CTA_BOUNDARY.match(clean_value))
    )


def _is_title_noise(value: str) -> bool:
    clean_value = _clean(value)
    tokens = clean_value.split()
    hashtag_banner = bool(tokens) and all(
        token.startswith("#") or _is_decoration(token) for token in tokens
    )
    return hashtag_banner or _is_section_boundary(clean_value)


def _title(text: str) -> str:
    semantic_lines = [line for line in _lines(text) if not _is_decoration(line)]
    broken_quoted_title = re.search(
        r"(?:training|course|тренінг\w*|проєкт\w*|project)"
        r"[^\n]{0,80}[\"“«]\s*\n\s*([^\"\n”»]{3,240})",
        text,
        re.I,
    )
    title_line = (
        _clean(broken_quoted_title.group(1))
        if broken_quoted_title
        else next(
            (line for line in semantic_lines[:8] if not _is_title_noise(line)),
            None,
        )
    )
    if title_line:
        first = title_line
        # Synthetic policy fixtures carry several sentence fields on one line.
        first = re.split(r"\.\s+(?=(?:Hybrid,\s+)?(?:physical\s+)?Venue\s*:)", first, maxsplit=1, flags=re.I)[0]
        first = re.split(
            r"\s+(?=(?:коли|де|when|dates?|(?:physical\s+)?venue|location)\s*:)",
            first,
            maxsplit=1,
            flags=re.I,
        )[0]
        parts = re.split(r"(?<=[!?])\s+|(?<=\.)\s{2,}", first, maxsplit=2)
        first = parts[0]
        if len(parts) > 1 and re.fullmatch(r"(?:терміново|urgent)\s*[!?]", first, re.I):
            first = f"{first} {parts[1]}"
        cropped = first[:240]
        if len(first) > 240 and " " in cropped:
            cropped = cropped.rsplit(" ", 1)[0]
        return cropped
    flat = _clean(text)
    start = next((index for index, char in enumerate(flat) if char.isalpha() or char.isdigit()), None)
    if start is None:
        return ""
    title = flat[start:]
    # Preserve the first complete source statement when practical, rather than
    # treating a leading flag/rocket as the opportunity title.
    sentence = re.match(r"(.{12,240}?(?:[.!?](?=\s)|$))", title)
    return _clean(sentence.group(1) if sentence else title[:240])


def _urgency_line(text: str) -> str | None:
    for line in _lines(text)[:12]:
        if re.match(
            r"^(?:термінов(?:ий|а|о)|urgent)\b.*(?:набір|пошук|шукаємо|recruitment)",
            line,
            re.I,
        ) or re.fullmatch(r"urgent(?:\s+recruitment)?\s*[!.]*", line, re.I):
            return "Терміновий набір!"
    return None


def _named_program_title(text: str) -> str | None:
    pattern = re.compile(
        r"^(?:молодіжний\s+обмін|тренінговий\s+курс|youth\s+exchange|training\s+course)"
        r"\s+[«“\"]([^»”\"]{2,160})[»”\"]\s*$",
        re.I,
    )
    for line in _lines(text):
        if pattern.match(line):
            return _clean(line)
    return None


def _program_type(text: str) -> str | None:
    if re.search(r"erasmus\s*\+?\s+обмін\s+для\s+молодіжних\s+працівників", text, re.I):
        return "Обмін для молодіжних працівників"
    patterns = (
        ("Молодіжний обмін", r"youth[_ ]exchange|моло(?:д|ж)іжн\w*\s+обмін|обмін\s+молоді"),
        ("Міжнародний семінар", r"international\s+seminar|міжнародн\w*\s+семінар"),
        ("Тренінговий курс", r"training[_ ]course|тренінгов\w*\s+курс|тренінг[- ]курс|тренінг\s+erasmus|тренінг\b"),
    )
    matches = []
    for label, pattern in patterns:
        match = re.search(pattern, text, re.I)
        if match:
            matches.append((match.start(), label))
    return min(matches)[1] if matches else None


def _after_label(lines: list[str], pattern: str, limit: int = 320) -> str | None:
    for index, line in enumerate(lines):
        match = re.match(pattern, line, re.I)
        if not match:
            continue
        value = _clean(match.group(1)) if match.lastindex else ""
        if value:
            return value[:limit].rstrip(" .,:;")
        for following in lines[index + 1 :]:
            if _is_decoration(following):
                continue
            if _is_section_boundary(following):
                break
            return following[:limit].rstrip(" .,:;")
    return None


def _marker_value(lines: list[str], markers: set[str]) -> str | None:
    for index, line in enumerate(lines):
        bare = line.replace("️", "")
        if bare not in markers:
            continue
        for following in lines[index + 1 :]:
            if _is_decoration(following):
                continue
            return following.rstrip(" .")
    return None


def _venue(text: str, evidence) -> str | None:
    lines = _lines(text)
    inline = re.search(
        r"(?:^|[.!?]\s+)(?:hybrid,\s*)?(?:physical\s+venue|venue|location)\s*:\s*([^.!?]{2,140})",
        _clean(text),
        re.I,
    )
    if inline:
        return _clean(inline.group(1)).rstrip(" .")
    value = _after_label(
        lines,
        r"^(?:physical\s+venue|venue|location|where|де(?:\?|\b)|місце(?:\s+проведення)?|локаці[яї])\s*[:?\-]?\s*(.*)$",
        140,
    )
    if value and not re.match(r"^(?:можна|тобі|хочеш)\b", value, re.I):
        return value

    flat = _clean(text)
    prose = re.search(
        r"відбудеться\s+.{0,80}?\s+року\s+в\s+(?:[^\wА-Яа-яІіЇїЄєҐґ]+)?([^.!?]{3,100})",
        flat,
        re.I,
    )
    if prose:
        value = re.sub(r"^[^\wА-Яа-яІіЇїЄєҐґ]+", "", prose.group(1))
        return _clean(value).rstrip(" .")
    marker = _marker_value(lines, {"📍", "🌎"})
    if marker:
        # A marker may precede a label, in which case resolve the label's value.
        if re.match(r"^(?:де|місце|локаці)", marker, re.I):
            value = _after_label(lines, r"^(?:де(?:\?|\b)|місце(?:\s+проведення)?|локаці[яї])\s*[:?\-]?\s*(.*)$", 140)
        else:
            value = marker
        if value:
            return value
    if evidence and evidence.venue_country:
        return _clean(evidence.venue_country)
    return extract_venue_evidence(text).country


def _date_value(text: str) -> str | None:
    lines = _lines(text)
    value = _after_label(
        lines,
        r"^(?:дати(?:\s+(?:проєкту|початку))?|коли|dates?|when)"
        r"(?:\s*[:?\-]\s*|\s*$)(.*)$",
        100,
    )
    if value:
        return value
    marker = _marker_value(lines, {"📅", "📆", "🗓"})
    if marker and re.search(r"\d", marker):
        return marker
    flat = _clean(text)
    match = re.search(r"відбудеться\s+((?:\d{1,2}[.–—/-])?\d{1,2}.{0,35}?20\d{2})\s+року", flat, re.I)
    return _clean(match.group(1)) if match else None


def _deadline(text: str) -> str | None:
    lines = _lines(text)
    value = _after_label(
        lines,
        r"^(?:дедлайн(?:\s+подачі(?:\s+заявки)?)?|deadline|подача\s+заявок\s+до)\s*[:?\-]?\s*(.*)$",
        100,
    )
    if value:
        return value
    for line in lines:
        match = re.match(
            r"^подати\s+заявк[уи]\s+до\s+"
            r"(\d{1,2}\s+(?:січня|лютого|березня|квітня|травня|червня|"
            r"липня|серпня|вересня|жовтня|листопада|грудня)\b"
            r"(?:\s+20\d{2})?(?:\s+(?:о\s+)?\d{1,2}:\d{2})?)",
            line,
            re.I,
        )
        if match:
            return _clean(match.group(1))
    flat = _clean(text)
    match = re.search(
        r"(?:аплікаційну\s+форму|реєстраційну\s+форму).{0,40}?\bдо\s+"
        r"(\d{1,2}\s+[A-Za-zА-Яа-яІіЇїЄєҐґ]+(?:\s+20\d{2})?(?:\s+\d{1,2}:\d{2})?)",
        flat,
        re.I,
    )
    return _clean(match.group(1)) if match else None


def _eligibility(text: str) -> str | None:
    lines = _lines(text)
    section = re.compile(
        r"^(?:participant\s+profile|requirements|for\s+whom|participants?|age(?:\s+of\s+participants)?|"
        r"профіль\s+учасник(?:а|ів)|вимоги|для\s+кого|умови\s+участі|умови\s+проєкту|"
        r"ми\s+шукаємо\s+учасників(?:/ць)?(?:,?\s+які)?|учасники|вік(?:\s+учасників)?)"
        r"(?:\s*[:?]\s*|\s*$)(.*)$",
        re.I,
    )
    for index, line in enumerate(lines):
        match = section.match(line)
        if not match:
            continue
        values = [_clean(match.group(1))] if _clean(match.group(1)) else []
        for following in lines[index + 1 : index + 7]:
            if _is_decoration(following):
                continue
            if _is_section_boundary(following):
                break
            values.append(following.lstrip("-•✔️🔸 "))
            if len(values) >= 3 or len("; ".join(values)) >= 220:
                break
        if not values:
            return None
        result = "; ".join(values).rstrip(" ,;:")
        for later_index, later_line in enumerate(lines[index + 1 :], start=index + 1):
            if not re.match(r"^(?:age(?:\s+of\s+participants)?|вік(?:\s+учасників)?)$", later_line, re.I):
                continue
            later_age = next(
                (value for value in lines[later_index + 1 :] if not _is_decoration(value)),
                None,
            )
            if later_age and re.search(r"\d", later_age) and not _is_section_header(later_age):
                later_age = later_age[:80].rstrip(" ,;:")
                if later_age not in result:
                    result = _truncate_words(result, max(0, 258 - len(later_age))) + "; " + later_age
            break
        return _truncate_words(result, 260)
    for pattern in (
        r"^(.*\b(?:віком?|вік|age)\s*(?:від\s*|from\s*)?\d.{0,100})$",
        r"^(.*\byouth worker\b.{0,100})$",
    ):
        for line in lines:
            match = re.match(pattern, line, re.I)
            if match:
                return _clean(match.group(1))[:260]
    return None


def _participant_items(text: str, *, project_language_label: bool = False) -> list[str]:
    items: list[str] = []
    flat = _clean(text)
    if re.search(
        r"шукаємо\s+тільки\s+українців.{0,100}?офіційно\s+або\s+тимчасово\s+"
        r"проживають\s+у\s+Чехії.{0,20}?чи\s+Польщі",
        flat,
        re.I,
    ):
        items.append("українці, які офіційно або тимчасово проживають у Чехії чи Польщі")
    eligibility_text = text
    if project_language_label:
        eligibility_text = re.sub(
            r"(?im)^(?:робоча[ \t]+мова|working[ \t]+language|мова[ \t]+спілкування(?:[ \t]+на[ \t]+проєкті)?)\b[ \t]*:?[ \t]*(.*)$",
            r"Language: \1",
            text,
        )
    eligibility = _eligibility(eligibility_text)
    if eligibility:
        items.extend(_clean(part) for part in eligibility.split(";") if _clean(part))
    lines = _lines(text)
    for index, line in enumerate(lines):
        if re.fullmatch(r"вік", line, re.I):
            age = next(
                (candidate for candidate in lines[index + 1 : index + 4] if re.search(r"\d", candidate)),
                None,
            )
            if age and (not project_language_label or _clean(age) not in items):
                items.append(f"Вік {_clean(age)}")
            break
    language = next(
        (line for line in lines if re.match(r"^(?:володіння|знання)\s+англійськ", line, re.I)),
        None,
    )
    if language:
        items.append(_clean(language))
    if project_language_label:
        for index, line in enumerate(lines):
            match = re.match(
                r"^(?:робоча\s+мова|working\s+language|мова\s+спілкування(?:\s+на\s+проєкті)?)\b\s*:?\s*(.*)$",
                line,
                re.I,
            )
            if not match:
                continue
            value = match.group(1).strip()
            if not value:
                value = next((candidate for candidate in lines[index + 1:] if not _is_decoration(candidate)), "")
            if value and not _is_section_boundary(value) and re.match(r"^(?:англійськ\w*|english)\b", value, re.I):
                value = re.sub(r"^English\b", "англійська", value, flags=re.I)
                items.append(f"Мова спілкування на проєкті: {value}")
            break
    unique: list[str] = []
    for item in items:
        if item and item not in unique:
            unique.append(item)
    return unique


def _funding(text: str) -> str | None:
    lines = _lines(text)
    keywords = re.compile(
        r"фінансу|покрива|відшкодов|компенсаці[яї]\s+проїзду|безкоштовне\s+проживання|funding|costs?\s+covered",
        re.I,
    )
    labels = re.compile(r"^(?:фінансування|фінансові\s+умови|організатори\s+покривають|funding|costs?\s+covered)\s*[:?\-]?\s*(.*)$", re.I)
    boundary = re.compile(
        r"^(?:apply|deadline|дедлайн|форма|реєстраці\w*|підписатись|внесок|"
        r"(?:членський|організаційний|благодійний)\s+внесок|участь\s+у\s+проєкті|подати|для\s+участі|"
        r"вимоги|профіль|інфопак|деталі|місце|локаці|коли|дати|вік)\b",
        re.I,
    )

    def join_values(values: list[str]) -> str:
        parts: list[str] = []
        for value in values:
            part = _clean(value.lstrip("-• ")).rstrip(" ;")
            if not part or _is_decoration(part):
                continue
            # Telegram formatting can put an amount on its own source line.
            # Join only an explicit unfinished amount label, never a new bullet.
            if (
                parts
                and not value.startswith(("•", "- "))
                and re.search(r"(?:\bдо|\bup to|[—–:\-])$", parts[-1], re.I)
                and re.match(r"\d", part)
            ):
                parts[-1] += " " + part
            else:
                parts.append(part)
        prose_continuation = bool(
            parts and re.search(r"\b(?:програмою|programme|program)$", parts[0], re.I)
        )
        result = (" " if prose_continuation else "; ").join(parts)
        result = re.sub(r"\bErasmus\s+\+\s*\.", "Erasmus+.", result, flags=re.I)
        return result[:320].rstrip(" ,;:")

    def ends_section(line: str) -> bool:
        clean_line = line.lstrip("-• ")
        return bool(_is_section_header(clean_line) or boundary.match(clean_line) or re.search(
            r"\b(?:членський|організаційний|благодійний)\s+внесок\b",
            clean_line,
            re.I,
        ))

    def with_adjacent_decoration_closer(line_index: int, value: str) -> str:
        missing = value.count("(") - value.count(")")
        if missing <= 0:
            return value
        for following in lines[line_index + 1 : line_index + 4]:
            if not _is_decoration(following):
                break
            available = following.count(")")
            if available:
                count = min(missing, available)
                punctuation = "." if "." in following else ""
                return value + (")" * count) + punctuation
        return value

    for index, line in enumerate(lines):
        label = labels.match(line)
        if label:
            inline = _clean(label.group(1))
            if inline:
                return with_adjacent_decoration_closer(index, inline[:320].rstrip(" ,;:"))
            values = []
            last_value_index = index
            for following_index in range(index + 1, min(len(lines), index + 7)):
                following = lines[following_index]
                if _is_decoration(following):
                    continue
                if ends_section(following):
                    break
                values.append(following)
                last_value_index = following_index
                if (
                    len(values) == 1
                    and keywords.search(following)
                    and re.search(r"[.!?]$", following)
                ):
                    break
                if len(" ".join(values)) >= 260:
                    break
            if values:
                return with_adjacent_decoration_closer(last_value_index, join_values(values))
    candidates = [
        (index, line)
        for index, line in enumerate(lines)
        if keywords.search(line) and not labels.match(line)
    ]
    if candidates:
        # Prefer the richest explicit financial statement. Short headings or
        # values split by Telegram formatting are joined with their details.
        index, candidate = max(candidates, key=lambda pair: len(pair[1]))
        candidate = candidate.lstrip("-• ")
        last_value_index = index
        if re.match(r"^(?:компенсація\s+проїзду|проєкт\s+фінансується)$", candidate, re.I):
            values = [candidate]
            for following_index in range(index + 1, min(len(lines), index + 6)):
                following = lines[following_index]
                if _is_decoration(following):
                    continue
                if ends_section(following):
                    break
                values.append(following.lstrip("-• "))
                last_value_index = following_index
                if len("; ".join(values)) >= 260:
                    break
            if len(values) > 1:
                candidate = f"{values[0]}: {values[1]}"
                if len(values) > 2:
                    candidate += "; " + "; ".join(values[2:])
        candidate = candidate[:320].rstrip(" ,:;")
        return with_adjacent_decoration_closer(last_value_index, candidate)
    return None


def _responsible_organization(text: str, evidence) -> str | None:
    if evidence and evidence.responsible_organization:
        return _clean(evidence.responsible_organization)
    flat = _clean(text)
    for pattern in (
        r"організація,?\s+яка\s+проводить\s+відбір\s*:\s*([^.!?]{2,120})",
        r"ngo\s+[\"“]?([^\"”]{2,100})[\"”]?\s+шукає",
        r"sending\s+organization\s*:\s*([^.!?]{2,100})",
    ):
        match = re.search(pattern, flat, re.I)
        if match:
            return _clean(match.group(1))
    return None


def _contribution(text: str) -> str | None:
    lines = _lines(text)
    contribution = re.compile(
        r"(?:(?:членський|організаційний|благодійний)\s+внесок|оргвнесок|внесок\s+за\s+участь|внесок|участь\s+у\s+проєкті)",
        re.I,
    )
    amount = re.compile(
        r"\b\d[\d\s.,]*\s*(?:грн|грив(?:ень|ні|ня)|євро|EUR)\b|\b\d[\d\s.,]*\s*€",
        re.I,
    )
    for index, line in enumerate(lines):
        if not contribution.search(line):
            continue
        candidates = [line, *lines[index + 1 : index + 3]]
        for candidate in candidates:
            match = amount.search(candidate)
            if not match:
                continue
            member_contribution = bool(re.search(r"членський\s+внесок", candidate, re.I))
            member_label = re.search(r"членський\s+внесок", line, re.I)
            value = (
                _clean(candidate[: match.end()]).lstrip("-• ")
                if member_contribution
                else (
                    f"{_clean(line.lstrip('-• ').rstrip(' :—–-'))}: {_clean(match.group(0))}"
                    if member_label
                    else _clean(match.group(0))
                )
            )
            qualifier = re.match(r"\s*(,\s*для\s+відібраних\s+учасників)", candidate[match.end() :], re.I)
            if qualifier:
                value += qualifier.group(1)
            return value.rstrip(" ,;:")
        return None
    return None


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").casefold().removeprefix("www.")


def _safe_https_url(url: str | None) -> str | None:
    url = html.unescape(url) if url else None
    if not url or any(ord(char) < 32 or ord(char) == 127 for char in url):
        return None
    try:
        parsed = urlsplit(url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username is not None or parsed.password is not None:
            return None
        # Backslashes are parsed inconsistently by clients and can obscure hosts.
        if "\\" in url:
            return None
    except ValueError:
        return None
    return url


def _application_links(
    links: tuple[str, ...],
    trusted_application_hosts: tuple[str, ...] | None = None,
) -> tuple[str, ...]:
    applications: list[str] = []
    for raw_link in links:
        link = _safe_https_url(raw_link)
        if not link or link in applications:
            continue
        if is_trusted_application_url(link, trusted_application_hosts):
            applications.append(link)
            if len(applications) == 2:
                break
    return tuple(applications)


def _is_map_url(url: str) -> bool:
    parsed = urlsplit(url)
    host = _host(url)
    path = parsed.path.casefold()
    return (
        host == "maps.apple.com"
        or host == "maps.app.goo.gl"
        or host.startswith("maps.google.")
        or ((host == "google.com" or host.startswith("google.")) and path.startswith("/maps"))
        or (host == "goo.gl" and path.startswith("/maps"))
    )


def _official_link(links: tuple[str, ...], excluded: tuple[str, ...]) -> str | None:
    for raw_link in links:
        link = _safe_https_url(raw_link)
        if not link or link in excluded:
            continue
        host = _host(link)
        if (
            host not in _SOCIAL_HOSTS
            # Controller Bot attachment URLs can lack a file extension; they
            # are Telegram media transport, never project details/infopacks.
            and host.rstrip(".") != "controller.bot"
            and not host.rstrip(".").endswith(".controller.bot")
            and host not in _URL_SHORTENER_HOSTS
            and not is_generic_programme_url(link)
            and not _is_map_url(link)
            and not _IMAGE_PATH.search(link)
            # Cover pictures hidden behind a zero-width link are not details.
            # Google image hosting is never the infopack.
            and host.rstrip(".") not in _IMAGE_HOSTS
        ):
            return link
    return None


def _program_items(text: str) -> list[str]:
    """Return only explicitly labelled programme content from the source."""
    lines = _lines(text)
    for index, line in enumerate(lines):
        if _named_program_title(line):
            purpose = next(
                (
                    following
                    for following in lines[index + 1 : index + 4]
                    if not _is_decoration(following) and not _is_section_boundary(following)
                ),
                None,
            )
            if purpose:
                return [_truncate_words(purpose, 260)]
    label = re.compile(
        r"^(?:у\s+програмі|program(?:me)?|agenda|про\s+проєкт|about\s+(?:the\s+)?project|що\s+будемо\s+робити)\s*[—:\-]?\s*(.*)$",
        re.I,
    )
    for index, line in enumerate(lines):
        match = label.match(line)
        if not match:
            continue
        values = [_clean(match.group(1))] if _clean(match.group(1)) else []
        for following in lines[index + 1 : index + 4]:
            if _is_decoration(following):
                continue
            if _is_section_boundary(following):
                break
            values.append(following.lstrip("-•✔️🔸 "))
        return [_truncate_words(value, 260) for value in values if value]
    return []


def _bullet_lines(icon: str, value: str | None) -> list[str]:
    if not value:
        return []
    parts = [_clean(part) for part in value.split(";")]
    prefix = f"• {icon} " if icon else "• "
    return [f"{prefix}{_display_text(part)}" for part in parts if part]


def _html_link(label: str, url: str) -> str:
    return f'<a href="{html.escape(url, quote=True)}">{label}</a>'


def render_card(
    item,
    *,
    trusted_application_hosts: tuple[str, ...] | None = None,
) -> str:
    text = item.text
    links = tuple(item.links)
    evidence = getattr(item, "evidence", None)
    source_url = _safe_https_url(getattr(item, "url", None) or getattr(item, "post_url", None))

    urgency = _urgency_line(text)
    title = _named_program_title(text)
    if not title:
        title_lines = [
            line
            for line in _lines(text)
            if not (
                urgency
                and re.match(r"^(?:термінов(?:ий|а|о)|urgent)\b", line, re.I)
            )
        ]
        title = _title("\n".join(title_lines))
    program_type = _program_type(text)
    venue = _venue(text, evidence)
    applications = _application_links(links, trusted_application_hosts)
    funding = _funding(text)
    if not title:
        raise CardValidationError("title is missing")
    if not program_type:
        raise CardValidationError("program type is missing")
    if not venue:
        raise CardValidationError("venue is missing")
    if not applications and not _official_link(links, ()):
        raise CardValidationError("application link is missing (no safe details link available)")
    if not source_url and not links:
        raise CardValidationError("safe source link is missing")

    dates = _date_value(text)
    deadline = _deadline(text)
    participant_items = _participant_items(text)
    contribution = _contribution(text)
    organization = _responsible_organization(text, evidence)

    fields = ([urgency, ""] if urgency else []) + [_display_text(title[:240])]
    if dates:
        fields.append(f"Коли: {_display_text(dates)}")
    fields.append(f"Де: {_display_text(venue)}")
    fields.append(f"Формат: {_display_text(program_type)}")
    program_items = _program_items(text)
    if program_items:
        fields.extend(["", "💡 Про проєкт:", *[f"• {_display_text(item)}" for item in program_items]])
    if participant_items:
        fields.extend([
            "",
            "👤 Портрет учасника:",
            *[f"• {_display_text(item)}" for item in participant_items],
        ])
    funding_lines = _bullet_lines("", funding)
    if funding_lines:
        fields.extend(["", "💶 Фінансування:", *funding_lines])
    contribution_lines = _bullet_lines("", contribution)
    if contribution_lines:
        fields.extend(["", "💳 Внесок для підтвердження участі:", *contribution_lines])
    if organization:
        fields.append(f"Організація: {_display_text(organization)}")
    if deadline:
        fields.extend(["", f"Дедлайн: {_display_text(deadline)}"])
    official = _official_link(links, applications)
    if official:
        fields.extend(["", _html_link("Інфопак і деталі", official)])
    if len(applications) == 1:
        fields.extend(["", _html_link("Подати заявку", applications[0])])
    elif applications:
        for application in applications:
            fields.extend(["", _html_link("Подати заявку", application)])

    card = "\n".join(fields)
    if len(card) > MAX_CARD_LENGTH:
        raise CardValidationError(f"card exceeds {MAX_CARD_LENGTH} characters")
    return card


_MAIN_FEE_PATTERN = r"\b(?:participation\s+fee|(?:членський|організаційний|благодійний)\s+внесок|внесок\s+учасника|участь\s+у\s+проєкті\s*[—–:\-]\s*(?:\d|$))"


def _main_is_section_boundary(value: str, *, continuation: str = "") -> bool:
    """Recognize qualified headings without treating body qualifiers as labels."""
    shared_boundary = _is_section_boundary(value)
    value = value.lstrip("-•✔️🔸 ")
    cta_intro = r"(?:щоб\s+(?:взяти\s+участь|долучитися)|to\s+participate)"
    # Look across a soft wrap only for an unfinished invitation, never borrow
    # an application verb from the next CTA to erase a complete fee qualifier.
    if not re.fullmatch(
        cta_intro + r"\s*,?\s*(?:(?:якнайшвидше|потрібно|please)\s*)?", value, re.I,
    ):
        continuation = ""
    application_cta = re.match(
        r"^" + cta_intro + r"\b"
        r"[^.!?]{0,200}\b(?:заповн\w*|подати\s+заявк\w*|submit\b|apply\b)",
        _clean(value + " " + continuation), re.I,
    )
    return shared_boundary or bool(application_cta) or bool(re.match(
        r"^тема\s*(?::.*|$)|"
        r"^(?:вимоги\s+для\s+учасників|кого\s+шукаємо)\s*[:?]?$|"
        # Standalone source navigation/contact/promotion, never embedded prose.
        r"^(?:деталі\s+тренінгу|(?:гугл|google)\s+форма|набір\s+терміновий|"
        r"для\s+участі\s+та\s+швидкого\s+зв['’]язку|підписатись|"
        r"твій\s+космос\s+можливостей|instagram)\s*[.:!?]?$|"
        r"^@[A-Za-z][A-Za-z0-9_]{4,31}$|"
        r"^будемо\s+вдячні\s+за\s+поширення\s+серед\s+українців\s+в\s+австрії\s*[.!]?$|"
        r"^передбачено\s+сертифікат\b|"
        r"^(?:фінансування|funding)(?:\s+(?:від|from|by)\b|\s*[:?—–-]|$)|"
        r"^(?:детальний\s+опис\s+про[єе]кту|(?:detailed\s+)?project\s+(?:description|details))"
        r"(?:\s*[:—–-].*|\s*)$|"
        r"^(?:про\s+про[єе]кт|about\s+(?:the\s+)?project)(?:\s*[:—–-].*|\s*)$",
        value, re.I,
    ))


def _lines_with_marks(text: str) -> tuple[list[str], list[bool]]:
    """_lines(), plus whether each line started its own bullet item.

    _clean() strips «•», so the marker is read from the raw line, or from a
    marker-only/decoration line just before it (Telegram formatting).
    """
    lines: list[str] = []
    marks: list[bool] = []
    after_marker = False
    for raw in text.splitlines():
        clean = _clean(raw)
        if not clean:
            after_marker = after_marker or bool(re.fullmatch(r"\s*[-•▪▫]\s*", raw))
            continue
        marks.append(after_marker or bool(re.match(r"\s*[-•✔🔸▪▫➡✅👉🔹]", raw)))
        lines.append(clean)
        after_marker = _is_decoration(clean)
    return lines, marks


def _main_section(text: str, pattern: str, *, stop_pattern: str = r"(?!)") -> list[str]:
    """Collect a source section without dropping later requirements or qualifiers."""
    lines, line_marks = _lines_with_marks(text)
    for index, line in enumerate(lines):
        match = re.match(pattern, line, re.I)
        if not match:
            continue
        values = [match.group(1)] if match.group(1) else []
        marks = [False] * len(values)
        for following_index in range(index + 1, len(lines)):
            following = lines[following_index]
            if _is_decoration(following):
                # A closing parenthesis can be a Telegram formatting-only line.
                if values and following.startswith(")"):
                    values[-1] += following
                continue
            # Explicit activity headings and a project heading followed by a
            # quoted title end Main sections. A soft-wrapped «Проєкт / фінансує…»
            # remains financial prose, including all subsequent qualifiers.
            if re.fullmatch(r"що\s+на\s+вас\s+чекає\s*\?|(?:ми\s+)?шукаємо\s*:?", following, re.I):
                break
            if re.fullmatch(r"про[єе]кт\s*:?", following, re.I):
                next_content = next((value for value in lines[following_index + 1:]
                                     if not _is_decoration(value)), "")
                if next_content.startswith(('«', '“', '"')):
                    break
            if re.match(stop_pattern, following.lstrip("-•✔️🔸 "), re.I):
                break
            if _main_is_section_boundary(
                following, continuation=" ".join(lines[following_index + 1:following_index + 4])
            ) or re.match(
                r"^(?:у програмі|programme?|agenda|мета|purpose|objective|для\s+заявки\s+потрібно|"
                r"(?:членський|організаційний|благодійний) внесок)\b|"
                r"^(?:ми\s+)?шукаємо\s+(?:учасник\w*(?:\s+та\s+учасниць)?|молод\w+(?:\s+люд\w+)?),?\s+які\b|"
                r"^тобі\s+можна\s+подавати\s+заявку\b|"
                # Source sign-offs and navigation never belong to a section.
                r"^(?:оплачується|покривається|фінансування\s+про[єе]кту)\s*:?$|"
                r"^підписатис[ья](?:\s+на\s+[^\s.]+(?:\s+[«\"“][^»\"”]*[»\"”])?)?\s*[.!]?$|"
                r"^деталі\s+в\s+(?:гугл|google)|"
                r"^(?:більше\s+інформації|детальніше)\b[^.\n]{0,60}(?:анкет|форм)\w*\s*:?$|"
                r"^заповн\w+\s+(?:аплікаційн\w+\s+)?форм|^дякуємо\s+за\s+поширення|^з\s+повагою\b|"
                r"^#\w+$|^https?://", following, re.I
            ):
                break
            values.append(following)
            # A bullet marker on the line itself or on a marker-only line before it.
            marks.append(line_marks[following_index])
        bulleted = any(marks)
        joined: list[str] = []
        for value, marked in zip(values, marks):
            if joined and (
                (bulleted and not marked and value[:1].islower()
                 and not re.search(r"[.;!?:]$", joined[-1].rstrip())
                 and not _BARE_LABEL.fullmatch(_clean(joined[-1].lstrip("-•✔️🔸 "))))
                or
                joined[-1].count("(") > joined[-1].count(")")
                or (re.search(r"(?:\bдо|\bup to|[—–:\-])$", joined[-1], re.I)
                    and re.match(r"(?:до\s+|up\s+to\s+)?\d", value, re.I))
                or (re.search(r"\d\s*(?:€|EUR)$", joined[-1], re.I)
                    and re.match(r"^залежно\s+від\b", value, re.I))
            ):
                joined[-1] += " " + value
            else:
                joined.append(value)
        return [_clean(value.lstrip("-•✔️🔸 ")) for value in joined if _clean(value)]
    return []


def _main_venue(text: str, evidence) -> str | None:
    """Resolve Main location lines before any prose fallback flattens them."""
    lines = _lines(text)
    label = re.compile(
        r"^(?:physical\s+venue|venue|location|where|де(?:\?|\b)|"
        r"місце(?:\s+проведення)?|локаці[яї])\s*[:?\-]?\s*(.*)$", re.I,
    )
    for index, line in enumerate(lines):
        match = label.match(line)
        marker = line.replace("️", "") in {"📍", "🌎"}
        if not match and not marker:
            continue
        value = match.group(1) if match else ""
        for following in lines[index + 1:]:
            if _is_decoration(following):
                continue
            if _is_section_boundary(following):
                break
            if not value:
                # A marker may itself introduce a location label.
                following_label = label.match(following)
                value = following_label.group(1) if following_label else following
            elif following.startswith(",") or value.endswith(","):
                value += " " + following
            else:
                break
        if value:
            return _clean(value).rstrip(" .")
    return _venue(text, evidence)


def _main_deadline(text: str) -> str | None:
    """Read a wrapped application date, never a bare funding/travel 'до'."""
    match = re.search(
        r"\b(?:заявк[уи]|application|аплікаційну\s+форму|реєстраційну\s+форму)"
        r"\s+(?:до|by|until)\s+"
        r"(\d{1,2}\s+(?:січня|лютого|березня|квітня|травня|червня|"
        r"липня|серпня|вересня|жовтня|листопада|грудня))"
        r"(?:\s*(20\d{2}))?(?!\w)"
        r"(?:\s+(?:о\s+)?(\d{1,2}:\d{2}))?",
        _clean(text), re.I,
    )
    if match:
        return " ".join(part for part in match.groups() if part)
    return _deadline(text)


def _main_concise(value: str) -> str:
    """Normalize source phrasing, never infer programme or funding claims.

    Protect URL tokens: punctuation/word substitutions apply only to prose.
    """
    substitutions = (
        (r"на практиці протестувати", "Протестувати"),
        (r"та навчити учасників створювати", "та створювати"),
        (r"Учасники виступатимуть співорганізаторами", "Співорганізація"),
        (r"і безпосередньо розроблятимуть їхні програми та практичні інструменти адаптації активностей", "і розробка їхніх програм та інструментів адаптації активностей"),
        (r"Рівень англійської мови, достатній для активної участі в обговореннях та груповій роботі", "Англійська для обговорень і групової роботи"),
        (r"До участі активно заохочуються", "Заохочуються"),
        (r"проєкт фінансується програмою Erasmus\s*\+\.", "Erasmus+:"),
        (r"Витрати на проїзд \(туди-назад\) покриваються на", "Проїзд туди-назад:"),
        (r"Харчування та проживання буде забезпечено", "Харчування та проживання забезпечено"),
    )
    tokens = re.split(r"(https?://\S+)", value)
    for index in range(0, len(tokens), 2):
        for pattern, replacement in substitutions:
            tokens[index] = re.sub(pattern, replacement, tokens[index], flags=re.I)
    return "".join(tokens)


def _main_program_items(text: str, *, v2: bool = False) -> list[str]:
    """Prefer complete, explicitly bounded activities over title heuristics."""
    extra = r"|під\s+час\s+(?:тренінгу|обміну|про[єе]кту)\s+(?:ви|ти)\s+(?:зможете|зможеш)" if v2 else ""
    values = _main_section(
        text, r"^(?:тема\s*(?=:|$)|у\s+програмі|program(?:me)?|agenda|про\s+проєкт|"
        r"about\s+(?:the\s+)?project|що\s+будемо\s+робити|що\s+на\s+тебе\s+чекає\??" + extra + ")"
        r"(?:\s*[:—–]\s*|\s+-\s*|-\s+|\s+|$)(.*)$",
        stop_pattern=_MAIN_FEE_PATTERN,
    )
    if values:
        return values
    # A title can introduce a descriptive activity, but never skip a section
    # heading to scavenge its date or venue value as programme content.
    lines = _lines(text)
    for index, line in enumerate(lines):
        if _named_program_title(line):
            following = next((value for value in lines[index + 1:]
                              if not _is_decoration(value)), "")
            if following and not _is_section_boundary(following) and re.search(
                r"\b(?:використовує|воркшоп\w*|тренінг\w*|workshops?|"
                r"activities|sessions?|дослідж\w*|навч\w*|обговор\w*)\b", following, re.I
            ):
                return [following]
    return []


def _main_purpose(text: str) -> list[str]:
    values = _main_section(
        text, r"^(?:мета|purpose|objective|про[єе]кт\s+націлений(?:\s+на)?)(?:\s+проєкту)?\s*[:—-]?\s*(.*)$",
        stop_pattern=_MAIN_FEE_PATTERN,
    )
    if values:
        # A quoted project name is a heading, not the project's purpose.
        values[0] = re.sub(r'^[«“"]+[^»”"]+[»”"]\s*[:—-]?\s*', "", values[0])
        return [_main_concise(value) for value in values if value]
    direct = [line for line in _lines(text) if re.match(
        r"^(?:це\s+)?(?:молодіжний\s+обмін|проєкт|project)\s+(?:про|для)\b", line, re.I
    )][:1]
    if direct:
        return direct
    # A same-line invitation with an explicit thematic «про» is source
    # purpose, not a licence to search adjacent eligibility/finance prose.
    for line in _lines(text):
        invitation = re.fullmatch(
            r"запрошує\s+на\s+(?:міжнародний\s+)?тренінг\s+Erasmus\s*\+\s+про\s+(.+)",
            line, re.I,
        )
        if invitation:
            return [invitation.group(1)]
    # Recruitment introductions can be soft-wrapped around a quoted title.
    # Read only this bounded paragraph, require an explicit thematic clause,
    # and never borrow eligibility, logistics or financial statements.
    lines = _lines(text)
    for index, line in enumerate(lines):
        if not re.search(r"відкрива\w*\s+набір|opens?\s+(?:applications?|recruitment)", line, re.I):
            continue
        start = index
        if index and re.match(r"^(?:ГО|NGO|organization|організація)\s", lines[index - 1], re.I):
            start -= 1
        paragraph = []
        for following_index in range(start, min(len(lines), start + 8)):
            following = lines[following_index]
            if following_index > index:
                # A recruitment paragraph continues through its quoted title
                # and relative clause, not through arbitrary adjacent prose.
                previous = paragraph[-1] if paragraph else ""
                title = re.match(r'^[«“\"]', following) and re.search(
                    r"(?:обмін\w*|exchange|course|курс\w*)\s*$", previous, re.I
                )
                relative = re.search(r'[»”\"]\s*,?$', previous) and re.match(
                    r"^,?\s*(?:як(?:ий|а|е|і)|which|that)\b", following, re.I
                )
                thematic_wrap = re.search(
                    r"(?:як(?:ий|а|е|і)|which|that)\b", previous, re.I
                ) and re.match(r"^(?:для|to|for|focus\w*\s+on)\b", following, re.I)
                if not (title or relative or thematic_wrap):
                    break
            if _is_section_boundary(following) or re.match(
                _MAIN_FEE_PATTERN, following.lstrip("-•✔️🔸 "), re.I
            ) or re.match(
                r"^(?:у\s+програмі|program(?:me)?|agenda|мета|purpose|objective)\b", following, re.I
            ):
                break
            paragraph.append(following)
            if re.search(r"[.!?]$", following) or re.search(
                r"для\s+(?:дослідження|вивчення|розвитку|обговорення)|"
                r"(?:to|for)\s+(?:explor\w*|stud\w*|develop\w*|discuss\w*)|focus\w*\s+on",
                following, re.I,
            ):
                break
        intro = _clean(" ".join(paragraph))
        if len(intro) <= 1200 and re.search(
            r"молодіжн\w*\s+обмін\w*|youth\s+exchange|training\s+course|тренінгов\w*\s+курс\w*", intro, re.I
        ) and re.search(
            r"для\s+(?:дослідження|вивчення|розвитку|обговорення)|"
            r"(?:to|for)\s+(?:explor\w*|stud\w*|develop\w*|discuss\w*)|focus\w*\s+on", intro, re.I
        ):
            return [intro]
    return []


def _main_travel_requirements(text: str) -> list[str]:
    """Preserve explicit mandatory round-trip origins, including soft wraps.

    Match a complete positive declaration, not incidental travel/Ukraine prose
    or a negated/optional condition. This affects presentation only.
    """
    pattern = (
        r"(?im)^[^\w\n]*(подорож\s+(?:на\s+цей\s+про[єе]кт\s+)?"
        r"має\s+розпочатися\s+та\s+завершитися\s+в\s+"
        r"[^\W\d_]+(?:[ \t]+[^\W\d_]+)*[.!]?)\s*$"
    )
    return list(dict.fromkeys(_clean(match.group(1)) for match in re.finditer(pattern, text)))


def _main_age_pairs(text: str) -> tuple[str, list[str]]:
    """Bind explicit age labels only to adjacent, self-contained age values.

    Keep this normalization local to Main participant extraction; legacy cards
    and every other Main field continue to use their original source text.
    """
    # Join only an explicit prose age cue with an adjacent age value; a
    # comma-led relative clause belongs to that same requirement, not a bullet.
    text = re.sub(
        r"(?im)(\b(?:віком|aged)[ \t]*)\n[ \t]*"
        r"((?:від[ \t]+)?\d{1,2}(?:\+|[ \t]*[–—-][ \t]*\d{1,2})?"
        r"(?:[ \t]+(?:рок(?:ів|у|и)|years?(?:[ \t]+old)?))?)(?=[ \t]*(?:\n|$))",
        r"\1 \2", text,
    )
    text = re.sub(
        r"(?im)(\b(?:віком|aged)[^\n]*\d[^\n]*)\n[ \t]*(,[ \t]*(?:як\w*|who)\b)",
        r"\1\2", text,
    )
    lines, line_marks = _lines_with_marks(text)
    values: list[str] = []
    ages: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        if line_marks[index]:
            line = "• " + line
        index += 1
        label = re.fullmatch(r"вік(?:\s*:\s*|\s+)?(.*)", line.lstrip("-•✔️🔸 "), re.I)
        if label:
            inline = label.group(1)
            candidate = inline or (lines[index] if index < len(lines) else "")
            if re.fullmatch(r"(?:від\s+)?\d{1,2}(?:\+|\s*[–—-]\s*\d{1,2})?(?:\s+рок(?:ів|у|и))?", candidate, re.I):
                age = f"Вік: {candidate}"
                if age not in ages:
                    ages.append(age)
                    values.append("- " + age)
                if not inline:
                    index += 1
                continue
            if not inline:
                continue
        values.append(line)
    return "\n".join(values), ages



# --- Main bullet tidy-up (presentation only; never changes decisions) -------
# Source posts are often soft-wrapped by Telegram formatting, so one clause can
# arrive as several "lines". These helpers rejoin such fragments, drop leaked
# source headings and give list items one consistent shape.
_DANGLING_END = re.compile(
    r"(?:^|\s)(?:у|в|до|з|із|зі|на|для|від|по|при|про|та|і|й|або|чи|але|що|щоб|"
    r"як(?:ий|а|е|і)?|межах|of|to|for|and|or|the|in|with|from)$",
    re.I,
)
_BARE_LABEL = re.compile(
    r"(?:(?:робоча\s+)?мова(?:\s+(?:навчання|спілкування|проєкту|тренінгу))?|"
    r"working\s+language|кількість\s+місць|важливо|примітка|note)\s*[:—–-]?",
    re.I,
)
_LEAKED_HEADING = re.compile(
    r"(?:вимоги\s+(?:до|для)\s+учасник\w*|учасники(?:\s*\(-?ці\))?|"
    r"підписатис[ья]|instagram|facebook|telegram|твій\s+космос\s+можливостей)\s*[:.!?]?",
    re.I,
)
_LATIN_NAME = re.compile(r"[A-Z][\w&'’.+-]*(?:\s+[A-Z][\w&'’.+-]*){0,2}")
_CONTINUATION_START = re.compile(
    r"(?:,|(?:у|в|з|із|зі|на|для|від|до|при|та|і|й|а|але|що|як|де|which|that|in|at|with)\b)", re.I)


def _is_fragment_bullet(value: str) -> bool:
    """A bullet that cannot stand on its own in a published card."""
    value = value.strip()
    return bool(value) and (
        value.startswith("(")
        or bool(_DANGLING_END.search(value))
        or bool(_LEAKED_HEADING.fullmatch(value))
        or bool(_BARE_LABEL.fullmatch(value))
    )


def _normalize_item(value: str) -> str:
    value = value.strip()
    if value[:1].islower():
        value = value[0].upper() + value[1:]
    # Drop a lone closing full stop, but keep abbreviations ("р.", "etc.")
    # and multi-sentence items untouched.
    if (value.endswith(".") and not value.endswith("..")
            and not re.search(r"(?:^|\s)\w{1,3}\.$", value)
            and len(re.findall(r"[.!?](?:\s|$)", value)) == 1):
        value = value[:-1]
    return value


def _tidy_items(values: list[str]) -> list[str]:
    """Rejoin soft-wrapped fragments, drop leaked headings, normalize items."""
    merged: list[str] = []
    after_name = False
    for raw in values:
        value = _clean(raw)
        if not value or _LEAKED_HEADING.fullmatch(value):
            after_name = False
            continue
        if merged:
            previous = merged[-1]
            open_end = not re.search(r"[.!?;:]$", previous)
            if _BARE_LABEL.fullmatch(previous) and not _BARE_LABEL.fullmatch(value):
                merged[-1] = re.sub(r"\s*[:—–-]$", "", previous) + ": " + value
                after_name = False
                continue
            if value.startswith(","):
                # «Вік: 18+» / «, без верхнього обмеження»: one clause.
                merged[-1] = previous + value
                after_name = False
                continue
            if re.search(r"\b(?:вік|віком)$", previous, re.I) and re.fullmatch(
                    r"(?:від\s+)?\d{1,2}(?:\+|\s*[–—-]\s*\d{1,2}|\s+до\s+\d{1,2})(?:\s+рок\w*)?[.;]?",
                    value, re.I):
                # «громадянство України, вік» / «18–25 років»: one requirement.
                merged[-1] = previous + " " + value
                after_name = False
                continue
            if (value.startswith("(")
                    or (open_end and _DANGLING_END.search(previous))
                    or (open_end and after_name and _CONTINUATION_START.match(value))):
                merged[-1] = previous + " " + value
                after_name = False
                continue
            if open_end and previous[-1:].isalpha() and _LATIN_NAME.fullmatch(value):
                merged[-1] = previous + " " + value
                after_name = True
                continue
        merged.append(value)
        after_name = False
    return list(dict.fromkeys(value for value in merged if value))


_FEE_AMOUNT = re.compile(r"(\d+(?:[.,]\d+)?)\s*(€|євро|eur|грн|uah)", re.I)


def _fee_amounts(value: str) -> set[tuple[str, str]]:
    names = {"€": "eur", "євро": "eur", "грн": "uah"}
    return {(m.group(1).replace(",", "."), names.get(m.group(2).casefold(), m.group(2).casefold()))
            for m in _FEE_AMOUNT.finditer(value)}


def _merge_fee_items(funding: list[str], fee_text: str) -> tuple[list[str], str | None]:
    """Keep each fee once, in the fee section, without losing its context.

    A funding bullet that restates the fee is moved into the fee section when
    that section only has a bare amount, or dropped when the fee section
    already contains the same wording. Anything else stays in Funding.
    """
    fee_amounts = _fee_amounts(fee_text)
    if not fee_amounts:
        return funding, None
    bare = re.fullmatch(r"[\d\s.,]+\s*(?:€|євро|eur|грн|uah)\.?", fee_text.strip(), re.I)
    kept, moved = [], []
    for value in funding:
        restates_fee = (re.search(r"внес\w*|\bfee\b", value, re.I)
                        and _fee_amounts(value) and _fee_amounts(value) <= fee_amounts)
        if restates_fee and (bare or value.casefold().rstrip(". ") in fee_text.casefold()):
            moved.append(value)
        else:
            kept.append(value)
    return kept, (" ".join(moved) if bare and moved else None)


from .future_formats import FutureErasmusFormats, format_label, salto_application_url


_COUNTRY_FLAGS = {
    "австрія": "🇦🇹", "austria": "🇦🇹", "бельгія": "🇧🇪", "belgium": "🇧🇪",
    "болгарія": "🇧🇬", "bulgaria": "🇧🇬", "хорватія": "🇭🇷", "croatia": "🇭🇷",
    "кіпр": "🇨🇾", "cyprus": "🇨🇾", "чехія": "🇨🇿", "czechia": "🇨🇿", "czech republic": "🇨🇿",
    "данія": "🇩🇰", "denmark": "🇩🇰", "естонія": "🇪🇪", "estonia": "🇪🇪",
    "фінляндія": "🇫🇮", "finland": "🇫🇮", "франція": "🇫🇷", "france": "🇫🇷",
    "німеччина": "🇩🇪", "germany": "🇩🇪", "греція": "🇬🇷", "greece": "🇬🇷",
    "угорщина": "🇭🇺", "hungary": "🇭🇺", "ірландія": "🇮🇪", "ireland": "🇮🇪",
    "італія": "🇮🇹", "italy": "🇮🇹", "латвія": "🇱🇻", "latvia": "🇱🇻",
    "литва": "🇱🇹", "lithuania": "🇱🇹", "люксембург": "🇱🇺", "luxembourg": "🇱🇺",
    "мальта": "🇲🇹", "malta": "🇲🇹", "нідерланди": "🇳🇱", "netherlands": "🇳🇱",
    "польща": "🇵🇱", "poland": "🇵🇱", "португалія": "🇵🇹", "portugal": "🇵🇹",
    "румунія": "🇷🇴", "romania": "🇷🇴", "словаччина": "🇸🇰", "slovakia": "🇸🇰",
    "словенія": "🇸🇮", "slovenia": "🇸🇮", "іспанія": "🇪🇸", "spain": "🇪🇸",
    "швеція": "🇸🇪", "sweden": "🇸🇪", "норвегія": "🇳🇴", "norway": "🇳🇴",
    "ісландія": "🇮🇸", "iceland": "🇮🇸", "ліхтенштейн": "🇱🇮", "liechtenstein": "🇱🇮",
    "швейцарія": "🇨🇭", "switzerland": "🇨🇭", "туреччина": "🇹🇷", "turkey": "🇹🇷", "türkiye": "🇹🇷",
    "сербія": "🇷🇸", "serbia": "🇷🇸", "північна македонія": "🇲🇰", "north macedonia": "🇲🇰",
    "албанія": "🇦🇱", "albania": "🇦🇱", "чорногорія": "🇲🇪", "montenegro": "🇲🇪",
    "боснія і герцеговина": "🇧🇦", "bosnia and herzegovina": "🇧🇦",
    "грузія": "🇬🇪", "сакартвело": "🇬🇪", "georgia": "🇬🇪", "вірменія": "🇦🇲", "armenia": "🇦🇲",
    "азербайджан": "🇦🇿", "azerbaijan": "🇦🇿", "молдова": "🇲🇩", "moldova": "🇲🇩",
    "україна": "🇺🇦", "ukraine": "🇺🇦", "велика британія": "🇬🇧", "united kingdom": "🇬🇧",
    "японія": "🇯🇵", "japan": "🇯🇵",
    "марокко": "🇲🇦", "morocco": "🇲🇦", "туніс": "🇹🇳", "tunisia": "🇹🇳",
    "єгипет": "🇪🇬", "egypt": "🇪🇬", "йорданія": "🇯🇴", "jordan": "🇯🇴",
}
_COUNTRY_UA = {
    "austria": "Австрія", "belgium": "Бельгія", "bulgaria": "Болгарія", "croatia": "Хорватія",
    "cyprus": "Кіпр", "czechia": "Чехія", "czech republic": "Чехія", "denmark": "Данія",
    "estonia": "Естонія", "finland": "Фінляндія", "france": "Франція", "germany": "Німеччина",
    "greece": "Греція", "hungary": "Угорщина", "ireland": "Ірландія", "italy": "Італія",
    "latvia": "Латвія", "lithuania": "Литва", "luxembourg": "Люксембург", "malta": "Мальта",
    "netherlands": "Нідерланди", "poland": "Польща", "portugal": "Португалія", "romania": "Румунія",
    "slovakia": "Словаччина", "slovenia": "Словенія", "spain": "Іспанія", "sweden": "Швеція",
    "norway": "Норвегія", "iceland": "Ісландія", "liechtenstein": "Ліхтенштейн",
    "switzerland": "Швейцарія", "turkey": "Туреччина", "türkiye": "Туреччина", "serbia": "Сербія",
    "north macedonia": "Північна Македонія", "albania": "Албанія", "montenegro": "Чорногорія",
    "bosnia and herzegovina": "Боснія і Герцеговина", "georgia": "Грузія", "armenia": "Вірменія",
    "azerbaijan": "Азербайджан", "moldova": "Молдова", "ukraine": "Україна",
    "united kingdom": "Велика Британія", "japan": "Японія",
    "morocco": "Марокко", "tunisia": "Туніс", "egypt": "Єгипет", "jordan": "Йорданія",
    "сакартвело": "Грузія",
}
def card_country(venue: str | None) -> tuple[str, str] | None:
    """Return (Ukrainian country name, flag) when the venue names a known country."""
    if not venue:
        return None
    folded = venue.casefold()
    for name in sorted(_COUNTRY_FLAGS, key=len, reverse=True):
        if re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", folded):
            label = _COUNTRY_UA.get(name, name[:1].upper() + name[1:])
            return label, _COUNTRY_FLAGS[name]
    return None


# --- Card layout v2: compact grouped fields -----------------------------------
# Key facts first, money summarised in one line, hard restrictions flagged,
# every item capitalised, fee/infopack/apply at the bottom, no hashtags.
_IMPORTANT_ITEM = re.compile(
    r"дозв\w*\s+на\s+проживання|residence\s+permit|"
    r"\b(?:проживають|проживає|мешкають|мешкає)\s+(?:в|у)\s+(?!україн)|"
    r"подорож\s+(?:на\s+цей\s+про[єе]кт\s+)?має\s+розпочатися|"
    r"^обов['’]язково\b",
    re.I,
)
_UA_MONTH_DAY = re.compile(
    r"\b\d{1,2}\s+(?:січня|лютого|березня|квітня|травня|червня|липня|серпня|"
    r"вересня|жовтня|листопада|грудня)\b",
    re.I,
)
_FUND_LODGING = re.compile(r"прожива\w*|житл\w*|accommodation", re.I)
_FUND_FOOD = re.compile(r"харчуван\w*|\bmeals?\b|\bfood\b", re.I)
_FUND_TRAVEL = re.compile(r"проїзд\w*|дорог\w*|переліт\w*|подорож\w*|\btravel\b|транспорт\w*", re.I)
_FUND_VISA = re.compile(r"\bвіз(?:а|и|овий|ові|ового)\b|\bvisa\b", re.I)
_FUND_COVERED = re.compile(
    r"покрива\w*|забезпеч\w*|фінансу\w*|оплачу\w*|компенс\w*|відшкод\w*|"
    r"\bcovered\b|\bprovided\b|\breimburs\w*|100\s*%|[ув]\s+межах",
    re.I,
)
_FUND_NOT_COVERED = re.compile(
    r"\bне\s+(?:покрива|компенсу|відшкодов|забезпеч|оплачу)|власн\w+\s+кошт|самостійно|"
    r"спочатку|можлив\w*|уточн\w*|залежно|not\s+covered|own\s+expense|depending|possible",
    re.I,
)
_FUND_REDUNDANT = re.compile(
    r"(?:(?:від|from)\s+)?erasmus\s*\+?\s*:?|"
    r"[^\d]*\bфінансу\w*[^\d]*(?:erasmus|європейськ\w+\s+союз\w*)[^\d]*",
    re.I,
)
_FUND_MONEY = re.compile(
    r"(\d[\d \u00a0]*(?:[.,]\d+)?)\s*(€|євро|eur\b|грн|uah\b)|(€)\s*(\d+(?:[.,]\d+)?)",
    re.I,
)


def _capitalize(value: str) -> str:
    """Upper-case the first letter of an item; leave leading digits alone."""
    for index, char in enumerate(value):
        if char.isalpha():
            return value[:index] + char.upper() + value[index + 1:]
        if char.isdigit():
            break
    return value


def _money_text(match) -> str:
    number = (match.group(1) or match.group(4) or "").strip()
    currency = (match.group(2) or match.group(3) or "").casefold()
    return f"{number} {'грн' if currency in {'грн', 'uah'} else '€'}"


def _funding_summary(values: list[str]) -> tuple[str | None, list[str]]:
    """Summarise plainly covered costs in one line; return the rest verbatim.

    Only unconditional coverage of lodging, food, travel and visa is folded
    into the summary. Anything conditional, negative or with several amounts
    stays as a separate note, so no source fact or amount is dropped.
    """
    lodging = food = False
    travel: str | None = None
    visa: str | None = None
    notes: list[str] = []
    for value in values:
        clauses = re.split(
            r"(?<=\.)\s+|\s*;\s*|,\s+(?=(?:а\s+)?(?:дорог|проїзд|переліт|квитк|travel)\w*)",
            value, flags=re.I,
        )
        for clause in clauses:
            clause = clause.strip(" .;,")
            if not clause or _is_decoration(clause):
                continue
            money = list(_FUND_MONEY.finditer(clause))
            has_lodging = bool(_FUND_LODGING.search(clause))
            has_food = bool(_FUND_FOOD.search(clause))
            has_travel = bool(_FUND_TRAVEL.search(clause))
            has_visa = bool(_FUND_VISA.search(clause))
            topics = has_lodging or has_food or has_travel or has_visa
            bare = topics and len(clause) <= 40 and not re.search(r"\d", clause)
            usable = (
                topics
                and not _FUND_NOT_COVERED.search(clause)
                and len(money) <= 1
                and (bool(_FUND_COVERED.search(clause)) or bare)
                and not (has_travel and has_visa)
                and not (money and not (has_travel or has_visa))
                and not (money and _money_text(money[0]).endswith("грн"))
                and not (has_travel and travel is not None)
                and not (has_visa and visa is not None)
            )
            if not usable:
                if not topics and not money and _FUND_REDUNDANT.fullmatch(clause):
                    continue
                notes.append(clause)
                continue
            if has_travel:
                # "" = fully covered; "ліміт" = within a limit with no amount given.
                travel = (_money_text(money[0]) if money else
                          "ліміт" if re.search(r"меж\w*|ліміт\w*|\blimit", clause, re.I) else
                          # «витрати на дорогу відшкодовує …»: paid back, not prepaid.
                          "відшкод" if re.search(r"відшкод|компенс|reimburs", clause, re.I) else "")
                # Keep the source's travel qualifiers, they matter to readers.
                qualifiers = []
                if re.search(r"обидві\s+сторони|туди[- ](?:і\s+)?назад|round[- ]trip", clause, re.I):
                    qualifiers.append("в обидві сторони")
                after = re.search(r"після\s+(поїздки|про[єе]кту|повернення|обміну|тренінгу)", clause, re.I)
                if after:
                    qualifiers.append(f"компенсація після {after.group(1)}")
                if money and qualifiers:
                    travel += f" ({', '.join(qualifiers)})"
            if has_visa:
                visa = _money_text(money[0]) if money else ""
            lodging = lodging or has_lodging
            food = food or has_food
    parts = []
    covered = [name for name, flag in (("дорога", travel == ""), ("житло", lodging), ("харчування", food)) if flag]
    if len(covered) > 1:
        parts.append(", ".join(covered[:-1]) + " та " + covered[-1] + " покриваються програмою")
    elif covered:
        parts.append(f"{covered[0]} покривається програмою")
    if travel == "відшкод":
        parts.append("дорога відшкодовується")
    elif travel == "ліміт":
        parts.append("дорога покривається в межах ліміту")
    elif travel:
        parts.append(f"дорога покривається в межах ліміту {travel}")
    if visa is not None:
        parts.append(f"віза до {visa}" if visa else "віза покривається")
    if not parts:
        return None, list(values)
    return _capitalize(", ".join(parts)), list(dict.fromkeys(_capitalize(note) for note in notes))


def _fee_display(value: str) -> str:
    """Neutral fee wording: «Внесок учасника», never «благодійний/членський»."""
    value = _clean(value)
    money = list(_FUND_MONEY.finditer(value))
    condition = re.search(
        r"для\s+тих|для\s+учасник\w*,?\s+які|якщо|only\s+if|залежно|depending|можлив\w*", value, re.I)
    if len(money) == 1 and not condition:
        confirmed = re.search(r"підтвердж\w*|confirmed", value, re.I)
        return _money_text(money[0]) + (" (після підтвердження участі)" if confirmed else "")
    value = re.sub(r"\b(?:благодійн|членськ|організаційн)\w*\s+(внес\w*)", r"\1", value, flags=re.I)
    value = re.sub(r"^внесок(?:\s+учасника)?\s*[:—–-]?\s*(?=\w)", "", value, flags=re.I)
    value = re.sub(r"^(можлив\w*)\s+внесок(?:\s+учасника)?\s+", r"\1, ", value, flags=re.I)
    # «для ГО … для тих, хто …, — 1000 грн (…)» → amount first, then for whom.
    if len(money) == 1:
        for_whom = re.fullmatch(r"(для\s+.+?),?\s*[—–-]\s*(" + re.escape(money[0].group(0)) + r")(.*)",
                                value.rstrip(" ."), re.I | re.S)
        if for_whom:
            rest = for_whom.group(3).strip()
            value = f"{_money_text(money[0])}{' ' + rest if rest else ''}, {for_whom.group(1)}"
    return _capitalize(value).rstrip(" .")


def _fee_money_only(display: str) -> tuple[str, str]:
    """(amount, condition): the fee line shows money only.

    «2000 грн для учасників, які …» → («2000 грн», «Внесок - для учасників,
    які …»). A sentence with several amounts keeps every amount in the fee
    line and goes to «Варто знати» whole. No amount at all («залежить від
    країни»): no fee line, the sentence goes to «Варто знати».
    """
    money = list(_FUND_MONEY.finditer(display))
    if not money:
        rest = display.strip(" ,.;:-–—")
        return "", (f"Внесок - {rest[0].lower()}{rest[1:]}" if rest else "")
    if len(money) == 1:
        amount = _money_text(money[0])
        rest = display[:money[0].start()] + " " + display[money[0].end():]
        rest = re.sub(r"[()]", " ", rest)
        rest = re.sub(r"\s+([,.;])", r"\1", " ".join(rest.split())).strip(" ,.;:-–—")
        if not rest:
            return amount, ""
        return amount, f"Внесок - {rest[0].lower()}{rest[1:]}"
    if not re.search(r"[^\W\d_]", _FUND_MONEY.sub(" ", display)):
        return display, ""  # «70 € + 1500 грн»: money already
    amounts = []
    for match in money:
        low = re.search(r"(\d+\s*[-–]\s*)$", display[:match.start()])  # «250-400 грн»
        amounts.append(((low.group(1).replace(" ", "") if low else "") + _money_text(match)).strip())
    return " + ".join(dict.fromkeys(amounts)), display


def _v2_venue_display(venue):
    """«Azerbaijan / Азербайджан (місто уточнюється)» → the Ukrainian name only."""
    if not venue:
        return venue
    return re.sub(r"^[A-Za-z][A-Za-z .'’-]*\s*/\s*(?=[А-ЯІЇЄҐ])", "", venue) or venue


_V2_TITLE_PREFIX = re.compile(
    r"^(?:(?:пошук|набір)\s+учасник\w*(?:\s+та\s+\w+)?\s+на\s+)?(?:міжнародн\w+\s+)?"
    r"(?:тренінгов\w+\s+курс|тренінг[- ]курс|тренінг|молодіжн\w+\s+обмін|"
    r"training\s+course|youth\s+exchange)(?:\s+erasmus\s*\+?)?\s*[:\-–—]?\s*",
    re.I,
)


def _v2_title(title: str) -> str:
    """Project name only: the type is already in the header line."""
    quoted = re.search(r"[«“\"]\s*([^»”\"]{2,160}?)\s*[»”\"]", title)
    if quoted:
        return f"«{quoted.group(1)}»"
    name = _V2_TITLE_PREFIX.sub("", title).strip() or title
    if not re.search(r"[А-Яа-яІіЇїЄєҐґ]", name):
        return f"«{name}»"
    return _capitalize(name)


def _v2_project_name(text: str, title: str) -> str:
    """Prefer the project's own name over a recruitment slogan.

    «ТЕРМІНОВО шукаємо…», «Хочеш…?», «В сонячній Іспанії!» are not names.
    Only names the source states are used: «Назва проєкту: …», «Проєкт
    "…"», «проєкту «…»», or a Latin name line followed by «- це …».
    """
    if not re.search(r"[А-Яа-яІіЇїЄєҐґ]", title) or re.search(r"[«“\"][^»”\"]{2,}[»”\"]", title):
        return title
    patterns = (
        r"(?im)^[^\S\n]*назва\s+про[єе]кту\s*:[^\S\n]*\n?[^\S\n]*(\S[^\n]{2,200})$",
        r"(?i)\bпро[єе]кт[уа]?[^\S\n]*\n?[^\S\n]*[«“\"]([^»”\"\n]{3,160})[»”\"]",
        r"(?m)^[^\S\n]*([A-Z][^\n]{2,120}?)[^\S\n]*\n[^\S\n]*[-–—][^\S\n]*це\b",
        # A quoted project title must not be replaced by its venue country.
        r"(?i)\b(?:тренінг\w*|обмін\w*|курс\w*|семінар\w*)(?:[^\S\n]+Erasmus[^\S\n]*\+?)?[^\S\n]*"
        r"[«“\"]([^»”\"\n]{3,160})[»”\"]",
        r"(?m)^[^\S\n]*[«“\"]([^»”\"\n]{3,160})[»”\"][^\S\n]*[-–—][^\S\n]*це\b",
    )
    for pattern in patterns:
        match = re.search(pattern, text)
        if match:
            name = _clean(match.group(1)).strip(" «»“”\"")
            return f"«{name}»"
    return title


_ERASMUS_CODES = {
    "KA151": "акредитовані проєкти мобільності молоді",
    "KA152": "молодіжні обміни",
    "KA153": "мобільність молодіжних працівників",
    "KA154": "проєкти участі молоді",
    "KA210": "малі партнерства",
    "KA220": "партнерства для співпраці",
}


def _explain_codes(lines: list[str]) -> list[str]:
    """«KA153» → «KA153 (мобільність молодіжних працівників)», first mention only.

    A source explanation in brackets (often English) is replaced by ours.
    """
    explained: set[str] = set()
    result = []
    for line in lines:
        parts = re.split(r'(href="[^"]*")', line)
        for index in range(0, len(parts), 2):
            def explain(match):
                code = match.group(1).upper().replace(" ", "")
                if code in explained:
                    return code
                explained.add(code)
                return f"{code} ({_ERASMUS_CODES[code]})"
            parts[index] = re.sub(
                r"\b(KA\s?(?:151|152|153|154|210|220))\b(?:\s*\([^)]{0,60}\))?",
                explain, parts[index], flags=re.I)
        result.append("".join(parts))
    return result


_YOUTHPASS_NOTE = "офіційний документ Erasmus+ про навички, здобуті на проєкті"


def _explain_youthpass(lines: list[str]) -> list[str]:
    """«Youthpass» → «Youthpass (офіційний документ …)», first mention only."""
    result = []
    done = False
    for line in lines:
        if not done:
            parts = re.split(r'(href="[^"]*")', line)
            for index in range(0, len(parts), 2):
                if done:
                    break
                replaced, count = re.subn(
                    r"\b(Youth\s?pass)\b(?!\s*\()", rf"\1 ({_YOUTHPASS_NOTE})",
                    parts[index], count=1, flags=re.I)
                if count or re.search(r"\bYouth\s?pass\b", parts[index], re.I):
                    parts[index] = replaced
                    done = True
            line = "".join(parts)
        result.append(line)
    return result


def _no_long_dash(line: str) -> str:
    """Replace em dashes in card text while leaving hrefs untouched."""
    parts = re.split(r'(href="[^"]*")', line)
    for index in range(0, len(parts), 2):
        parts[index] = parts[index].replace("—", "-")
    return "".join(parts)


def _v2_fields(*, title, program_type, country, future_label, deadline, dates, venue,
               purpose_items, participant_items, programme_items, funding_values, funding,
               funding_fees, contribution, presentation, official, applications, source_text="",
               date_items=(), contribution_values=(), about="", form_facts=()):
    def bullets(items):
        items = [re.sub(r"^[-–—•]\s+", "", value) for value in items if value]
        return [f"• {_display_text(_normalize_item(_capitalize(value)))}" for value in items if value]

    flag = country[1] + " " if country else ""
    heading = " · ".join(value for value in (program_type, country[0] if country else None) if value)
    if heading:
        fields = [f"{flag}<b>{_display_text(heading)}</b>", f"<i>{_display_text(_v2_title(title[:240]))}</i>", ""]
    else:
        fields = [f"{flag}<b>{_display_text(title[:240])}</b>", ""]
    if future_label:
        fields.append(f"<b>Формат:</b> {_display_text(future_label)}")
    # Keep date/place headings plain; part labels are bold.
    if date_items:
        fields.append("<b>Коли:</b>")
        for value in date_items:
            label, sep, rest = _normalize_item(_capitalize(value)).partition(":")
            if sep and rest.strip():
                head, comma, place = label.partition(",")
                fields.append(f"• <b>{_display_text(head)}</b>{_display_text(comma + place)}:"
                              f"{_display_text(rest)}")
            else:
                fields.extend(bullets([value]))
    elif dates:
        fields.append(f"<b>Коли:</b> {_display_text(dates)}")
    venue = _v2_venue_display(venue)
    fields.append(f"<b>Де:</b> {_display_text(venue)}")
    if about:
        fields.extend(["", f"💡 <b>Про проєкт:</b> {_display_text(_capitalize(about))}"])

    # Hard restrictions (travel origin, residence permit) are listed in
    # «Варто знати» follows the money lines, without duplicates.
    important = [value for value in participant_items if _IMPORTANT_ITEM.search(value)]
    if len(important) == len(participant_items):
        important = []  # the whole profile is one sentence: keep it there
    profile = []
    for value in participant_items:
        if value in important:
            continue
        # A profile written as one paragraph reads better as separate items.
        profile.extend(part for part in re.split(r"(?<=[.!])\s+(?=[А-ЯІЇЄҐA-Z])", value) if part)
    purpose_start = len(fields)
    if len(purpose_items) == 1:
        fields.extend(["", f"💡 <b>Мета:</b> {_display_text(_capitalize(purpose_items[0]))}"])
    elif purpose_items:
        fields.extend(["", "💡 <b>Мета:</b>", *bullets(purpose_items)])
    purpose_end = len(fields)
    if profile:
        fields.extend(["", "👤 <b>Портрет учасників:</b>", *bullets(profile)])
    if programme_items:
        fields.extend(["", "🎯 <b>В програмі:</b>", *bullets(programme_items)])

    # Money lives in «Варто знати»: the one-line summary first, then the
    # remaining source details (conditions, certificate, places, …).
    values = list(funding_values) or ([_clean(funding)] if funding else [])
    if presentation:
        summary, notes = None, values
    else:
        summary, notes = _funding_summary(values)
    # A fee block can carry other cost notes (e.g. «страхування - власним
    # коштом»): those belong in «Варто знати», not inside the fee line.
    fee_sources = list(funding_fees)
    if not fee_sources and contribution_values:
        fee_items, cost_notes = [], []
        for value in contribution_values:
            separate = (not re.search(r"внес\w*|\bfee\b", value, re.I) and not _FUND_MONEY.search(value)
                        and not value.startswith("(")
                        and re.search(r"страхуван\w*|insurance|\bвіз\w*|\bvisa\b|квит\w*|проїзд\w*", value, re.I))
            (cost_notes if separate and fee_items else fee_items).append(value)
        notes = list(notes) + cost_notes
        fee_sources = [" ".join(fee_items)] if fee_items else []
    elif not fee_sources and contribution:
        fee_sources = [contribution]
    if not fee_sources:
        # «Учасники сплачують 1800 грн благодійного внеску …» inside the money prose.
        fee_notes = [note for note in notes if re.search(r"внес\w*", note, re.I) and _FUND_MONEY.search(note)]
        if fee_notes:
            notes = [note for note in notes if note not in fee_notes]
            fee_sources = fee_notes
    # The fee line holds money only; who pays and when
    # goes to «Варто знати» as «Внесок - …».
    fees, fee_conditions = [], []
    for value in dict.fromkeys(_fee_display(source) for source in fee_sources):
        amount, condition = _fee_money_only(value)
        if amount:
            fees.append(amount)
        if condition:
            fee_conditions.append(condition)
    fees = list(dict.fromkeys(fees))
    # «Дедлайн заповнення аплікаційної форми 15.12.2026 23:59» repeats the
    # deadline: only its time is kept, on the deadline line.
    notes = list(notes)
    for note in [note for note in notes if re.match(r"^дедлайн\b", _clean(note), re.I)]:
        notes.remove(note)
        time = re.search(r"\b(\d{1,2}:\d{2})\b", note)
        if deadline and time and not re.search(r"\d{1,2}:\d{2}", deadline):
            deadline = f"{deadline}, {time.group(1)}"
    know = ([summary] if summary else []) + fee_conditions + list(notes) + important + _v2_extras(
        source_text, participant_items + programme_items + purpose_items + list(notes)) + list(form_facts)
    seen_know: set[str] = set()
    unique_know = []
    for value in know:
        key = " ".join(_clean(value).casefold().rstrip(".!").split())
        if key and key not in seen_know:
            seen_know.add(key)
            unique_know.append(value)
    if unique_know:
        fields.extend(["", "📌 <b>Варто знати:</b>", *bullets(unique_know)])
    if presentation:
        fields.extend(["", "💳 <b>Витрати учасника:</b>",
                       _display_text(presentation['fields']['participant_costs']['quote'])])
    if len(fees) == 1:
        fields.extend(["", f"💳 <b>Внесок учасника:</b> {_display_text(fees[0])}"])
    elif fees:
        fields.extend(["", "💳 <b>Внесок учасника:</b>", *bullets(fees)])
    # Bottom block: deadline → infopack → apply.
    if deadline:
        fields.extend(["", f"<b>Дедлайн:</b> {_display_text(deadline)}"])
    if official:
        fields.extend(["", f'<a href="{html.escape(official, quote=True)}"><b>Інфопак і деталі</b></a>'])
    for application in applications:
        fields.extend(["", f'<a href="{html.escape(application, quote=True)}"><b>Подати заявку</b></a>'])
    return (_explain_youthpass(_explain_codes([_no_long_dash(line) for line in fields])),
            purpose_start, purpose_end)


_ABOUT_SENTENCE = re.compile(
    r"\s[-–—]\s*це\s|^це\s+(?:молодіжн|тренінг|про[єе]кт|обмін)|"
    # The project's name and organisers may stand between «курс» and the verb:
    # «Тренінговий курс "Generations Together" від SALTO … присвячений …».
    r"\b(?:про[єе]кт|обмін|тренінг|курс)\w*(?:\s+[^.!?]{0,160}?)?\s+(?:присвячен|спрямован|має\s+на\s+меті|розповіда|"
    r"об[’'`ʼ]?єдна|збере|зосереджен|досліджу|допоможе)|"
    r"\bпід\s+час\s+(?:про[єе]кту|обміну|тренінгу|курсу)\b.{10,}?\b(?:учасник|молод|ви\s|ти\s|разом)",
    re.I)
_ABOUT_SKIP = re.compile(
    r"https?://|t\.me/|\d+\s*(?:€|eur\b|євро|грн|uah)|дедлайн|deadline|заявк|анкет|форм[уиі]\b|"
    r"відшкод|компенсац|покрива|внес\w*", re.I)
_CYRILLIC = re.compile(r"[А-ЯІЇЄҐа-яіїєґ]")


def _cyrillic_share(value: str) -> float:
    """Share of Cyrillic letters, not counting quoted names and Latin proper
    names or acronyms («SALTO Inclusion & Diversity», «Erasmus+»): a Ukrainian
    sentence naming foreign organisers is still Ukrainian."""
    rest = re.sub(r"[\"“”«»][^\"“”«»]{1,80}[\"“”«»]", " ", value)
    rest = re.sub(r"\b[A-Z][A-Za-z]*\b", " ", rest)
    letters = re.findall(r"[^\W\d_]", rest)
    if not letters:
        return 0.0
    return len(_CYRILLIC.findall(rest)) / len(letters)


def _about_candidates(lines, seen: str, limit: int, pattern=_ABOUT_SENTENCE, skip=_ABOUT_SKIP) -> list[str]:
    picked: list[str] = []
    for line in lines:
        for sentence in re.split(r"(?<=[.!?])\s+", line):
            value = re.sub(r"^[^\w«\"“]+", "", _clean(sentence)).strip()
            letters = re.findall(r"[^\W\d_]", value)
            if not (40 <= len(value) <= 320) or not letters:
                continue
            if _cyrillic_share(value) < 0.7 or skip.search(value):
                continue
            if value.endswith("?") or (pattern is not None and not pattern.search(value)):
                continue
            key = " ".join(value.casefold().rstrip(".!").split())
            if key[:60] in seen or any(key[:60] in " ".join(item.casefold().split()) for item in picked):
                continue
            picked.append(value)
            if len(picked) >= limit:
                return picked
    return picked


def _v2_about(text: str, existing: list[str]) -> str:
    """One or two describing sentences taken verbatim from the post intro."""
    seen = " ".join(" ".join(value.casefold().split()) for value in existing)
    lines = [line for line in _lines(text) if not _is_section_boundary(line)]
    # A post often breaks one sentence over several lines («ГО «…»» /
    # «відкриває набір на обмін, присвячений …»). The part of a line that
    # continues the previous one (lowercase or dash start) or runs on into the
    # next is only a fragment, never «Про проєкт»; whole sentences stay.
    def whole_sentences(index: int) -> str:
        line = _clean(lines[index]).strip()
        if re.match(r"^[-–—]|^[а-яіїєґa-z]", line):
            line = re.split(r"(?<=[.!?])\s+", line, maxsplit=1)[1] if re.search(r"[.!?]\s", line) else ""
        following = _clean(lines[index + 1]).strip() if index + 1 < len(lines) else ""
        if line and not re.search(r"[.!?…»\"”)]$", line) and re.match(r"^[-–—]?\s*[а-яіїєґa-z0-9]", following):
            line = re.split(r"(?<=[.!?])\s+(?=[^.!?]*$)", line, maxsplit=1)[0] if re.search(r"[.!?]\s", line) else ""
        return line
    lines = [whole for whole in (whole_sentences(index) for index in range(len(lines))) if whole]
    picked = _about_candidates(lines, seen, 2)
    about = " ".join(picked)
    return about if len(about) <= 420 else (picked[0] if picked else "")


_FORM_FACT = re.compile(
    # Food/lodging coverage is already in the funding summary; only where
    # participants will live («проживатимуть у …») is new.
    r"паспорт|страхуван|\bвіз[аиу]\b|компенс|відшкод|квитк|проживатим\w*|youthpass|"
    r"сертифікат|обов[’'`ʼ]?язков", re.I)
_FORM_QUESTION = re.compile(
    r"\b(?:ваш\w*|вас|вам|вкажіть|оберіть|напишіть|опишіть|розкажіть|чи\s+є|чи\s+маєте|"
    r"прикріпіть|завантажте|зазначте|поясніть)\b|\*|"
    # Profile lines addressed to the reader («маєш …», «можеш …») stay in the profile.
    r"^\s*(?:маєш|можеш|хочеш|готов\w*|зацікавлен\w*|віком|ти\b)", re.I)


def _v2_form_facts(form_text: str, source_text: str, existing: list[str]) -> list[str]:
    """Up to two Ukrainian facts from the application form missing in the post.

    Only statements (no questions or instructions to the applicant) about
    documents, insurance, travel and certificates are kept, verbatim.
    """
    if not form_text:
        return []
    seen = " ".join(" ".join(value.casefold().split()) for value in [source_text, *existing])
    # Fetched form text is one flat line: split it at sentence ends, list
    # dashes, brackets and «Label:» starts, then judge every piece alone.
    pieces = re.split(
        r"\n+|(?<=[.!?])\s+|\s+[-–—•]\s+|\s*[()]\s*|"
        r"\s(?=[А-ЯІЇЄҐA-Z][\w’'ʼ-]*(?:\s[\w’'ʼ-]+){0,3}:\s)", form_text)
    lines = [piece for piece in pieces if piece and not _FORM_QUESTION.search(piece)]
    # Food/lodging coverage is already in the funding summary.
    lines = [line for line in lines
             if not re.search(r"проживанн|харчуванн", line, re.I) or re.search(r"проживатим", line, re.I)]
    facts = _about_candidates(lines, seen, 2, pattern=_FORM_FACT, skip=re.compile(r"https?://|t\.me/|@"))
    # The flat form text glues the next heading on: «… у межах €395 Внесок».
    return [re.sub(r"(?<=[\d€$])\s+[А-ЯІЇЄҐA-Z][\w’'ʼ-]*$", "", value.rstrip(".")) for value in facts]


_FEE_BLOCK_STOP = re.compile(
    r"^(?:деталі\s+(?:та|і)\s+подання|подання\s+заявки|подати\s+заявку|заповн\w+\s+|реєстрац\w*|"
    r"підписатис|дедлайн|deadline|https?://|#)", re.I)


def _v2_fee_block(text: str):
    """(fee, notes) when a fee bullet is followed by other conditions.

    A fee ends with its own list item. Following items are conditions for
    «Варто знати»; an application call-to-action is not part of the fee.
    Return None when the fee item is the last item in its block.
    """
    raw = [line.strip() for line in text.splitlines()]
    items: list[str] = []  # source items: a bullet starts one, wrapped lines continue it
    new_item = True
    for line in raw:
        if not line or _is_decoration(line):
            new_item = new_item or line in {"•", "-", "–", "—"}
            continue
        # A wrapped line continues the item only when it starts in lowercase
        # or with a number («для учасників…», «395 €»).
        starts = bool(re.match(r"^[•\-–—]\s*", line)) or new_item or bool(
            items and re.search(r"[.;:!?]$", items[-1])) or bool(re.match(r"[A-ZА-ЯІЇЄҐ«“\"]", line))
        value = re.sub(r"^[•\-–—]\s*", "", line)
        if not value:
            new_item = True
            continue
        if starts or not items:
            items.append(value)
        else:
            items[-1] = f"{items[-1]} {value}"
        new_item = False
    start = next((index for index, item in enumerate(items)
                  if re.match(_MAIN_FEE_PATTERN, item, re.I)), None)
    if start is None:
        return None
    # Only the rest of the same list (lowercase items) and a «Важливо:» note
    # belong here; a capitalised sentence is the next part of the post
    # (posts 722/775/1186: the project description after the fee).
    notes = []
    important = False
    for item in items[start + 1:]:
        if _FEE_BLOCK_STOP.match(item):
            break
        if re.fullmatch(r"(?i)важливо\s*:?", item):
            important = True
            continue
        value = re.sub(r"(?i)^важливо\s*:\s*", "", item)
        if not (important or value != item or re.match(r"[a-zа-яіїєґ]", value)):
            break
        important = False
        notes.append(value.rstrip(" ;"))
    if not notes:
        return None
    return items[start].rstrip(" ;"), notes[:3]


def is_short_card(payload: str) -> bool:
    """A v2 card with no description, goal or programme (held for a manual addition)."""
    return not any(f"<b>{name}:</b>" in payload for name in ("Про проєкт", "Мета", "В програмі"))


def _v2_extras(text: str, existing: list[str]) -> list[str]:
    """Useful source facts outside the sections: Youthpass, number of places.

    Taken verbatim from the source, and only when no section already says it.
    """
    flat = _clean(text)
    seen = " ".join(existing).casefold()
    extras = []
    youthpass = re.search(
        r"((?:після\s+(?:завершення|проєкту|тренінгу)\s*[—–-]?\s*)?"
        r"(?:усі\s+учасники\s+отримають\s+)?сертифікат\w*\s+Youthpass)", flat, re.I)
    if youthpass and "youthpass" not in seen:
        extras.append(_clean(youthpass.group(1)))
    both = re.search(r"(участь\s+обов\S?язков\w*\s+(?:в|у)\s+(?:обох|усіх|всіх)\s+"
                     r"(?:частинах|етапах)(?:\s+про[єе]кту)?)", flat, re.I)
    if both and "обох частинах" not in seen and "усіх етапах" not in seen:
        extras.append(both.group(1))
    if re.search(r"(?:більше\s+інформації|детальніше|деталі)[^.\n]{0,40}?\s(?:в|у)\s+(?:аплікаційн\w+\s+)?"
                 r"(?:анкеті|формі|гугл[- ]?формі|google[- ]?формі)", flat, re.I) and "у формі" not in seen:
        extras.append("Детальніше про проєкт - у формі заявки")
    places = re.search(r"кількість\s+місць\s*:?\s*(\d{1,3}(?:\s+учасник\w*)?)", flat, re.I)
    if places and "кількість місць" not in seen:
        extras.append(f"Кількість місць: {places.group(1)}")
    return extras


_UA_MONTHS = ("січня", "лютого", "березня", "квітня", "травня", "червня", "липня",
              "серпня", "вересня", "жовтня", "листопада", "грудня")


def _deadline_display(value: str, posted=None) -> str:
    """One consistent deadline shape: «4 листопада 2026», time after a comma.

    «08.11.26» → «8 листопада 2026»; «4.10.2026 23:59.» → «4 жовтня 2026,
    23:59»; «26 листопада (9:00)» → «26 листопада 2026, 9:00». A missing
    year is taken from the post date (next year if the month already
    passed). Text such as «ASAP» is left as it is.
    """
    def year_for(month: int):
        if posted is None:
            return None
        return posted.year + 1 if month < posted.month else posted.year

    def numeric(match):
        day, month, year = int(match.group(1)), int(match.group(2)), match.group(3)
        if not (1 <= day <= 31 and 1 <= month <= 12):
            return match.group(0)
        year = (int(year) + 2000 if len(year) == 2 else int(year)) if year else year_for(month)
        return f"{day} {_UA_MONTHS[month - 1]}" + (f" {year}" if year else "")

    def worded(match):
        month = match.group(2).casefold()
        year = match.group(3) or year_for(_UA_MONTHS.index(month) + 1)
        return f"{int(match.group(1))} {month}" + (f" {year}" if year else "")

    value = re.sub(r"(?<![\d.:])(\d{1,2})\.(\d{1,2})(?:\.(\d{4}|\d{2}))?(?![\d:])", numeric, value)
    value = re.sub(r"\b(\d{1,2})\s+(" + "|".join(_UA_MONTHS) + r")(?:\s+(20\d{2}))?(?:\s+(?:року|р\.?)(?!\w))?",
                   worded, value, flags=re.I)
    value = re.sub(r"\s*\((\d{1,2}:\d{2})\)", r", \1", value)
    value = re.sub(r"(\b20\d{2})\s+(?:о\s+)?(\d{1,2}:\d{2})", r"\1, \2", value)
    return value.strip().rstrip(".")


_STAGE_LINE = re.compile(
    r"^((?:перш|друг|трет|четверт)\w*\s+(?:частин\w*|етап\w*)|(?:part|stage)\s+\d)\s*:\s*(.*\d.*)$",
    re.I,
)


def _localize_country(place: str) -> str:
    """«Bankya, Bulgaria» → «Bankya (Болгарія)»; unknown countries stay as-is."""
    found = card_country(place)
    if not found:
        return place
    for name in sorted(_COUNTRY_FLAGS, key=len, reverse=True):
        pattern = rf",?\s*(?<![\w-]){re.escape(name)}(?![\w-])"
        if re.search(pattern, place, re.I):
            town = _clean(re.sub(pattern, "", place, count=1, flags=re.I)).strip(" ,")
            return f"{town} ({found[0]})" if town else found[0]
    return place


def _v2_stages(text: str) -> list[tuple[str, str, str | None]]:
    """Multi-part projects: «Перша частина: 20-26.01.2027 / у Bankya, / Bulgaria».

    Returns (label, dates, place) per part, only when the source lists two or
    more parts; every value is taken from the source lines.
    """
    lines = _lines(text)
    stages = []
    index = 0
    while index < len(lines):
        match = _STAGE_LINE.match(lines[index])
        if not match:
            index += 1
            continue
        label, when = _capitalize(match.group(1)), match.group(2)
        place_parts: list[str] = []
        inline = re.match(r"(.*\d)\s+[ув]\s+(\D.+)$", when)
        if inline:
            when, place_parts = inline.group(1), [inline.group(2)]
        following = index + 1
        while following < len(lines):
            value = lines[following]
            if _is_decoration(value):
                following += 1
                continue
            if _STAGE_LINE.match(value) or _is_section_boundary(value):
                break
            if not place_parts:
                # «у Bankya,» or «, "Storytelling for Social Change" у Anykščiai,»
                place = re.search(r'(?:^|[\s"»”])[ув]\s+([A-ZА-ЯІЇЄҐ][^\d"«»“”]*)$', value)
                if not place:
                    break
                place_parts.append(place.group(1))
            elif place_parts[-1].endswith(",") and len(value) <= 40 and not re.search(r"\d", value):
                place_parts.append(value)
            else:
                break
            following += 1
        place = _clean(" ".join(place_parts)).strip(" ,.") or None
        stages.append((label, _clean(when), place))
        index = following
    return stages if len(stages) >= 2 else []


def _v2_date_items(text: str) -> list[str]:
    """Several dated lines under one «Коли:» label (e.g. APV and the exchange).

    «APV (підготовчий візит для лідера команди): 21-23.11.2026» becomes
    «Підготовчий візит для лідера команди: 21-23.11.2026»: the source's own
    explanation replaces the bare code.
    """
    lines = _lines(text)
    for index, line in enumerate(lines):
        if not re.fullmatch(r"(?:дати(?:\s+про[єе]кту)?|коли|dates?|when)\s*[:?\-]?", line, re.I):
            continue
        found = []
        for value in lines[index + 1:]:
            if _is_decoration(value):
                continue
            if _is_section_boundary(value) or not re.search(r"\d", value) or len(value) > 120:
                break
            code = re.match(r"^[A-Z]{2,6}\s*\(([^)]{3,80})\)\s*[:\-–]\s*(.+)$", value)
            # Only labelled lines («Етап: дата»), never a soft-wrapped single date.
            if not code and not re.match(r"^[^\d:]{2,80}:\s*\S*\d", value):
                break
            found.append(f"{_capitalize(code.group(1))}: {code.group(2)}" if code else value)
        return found if len(found) >= 2 else []
    # Labelled project dates and preparatory visit dates may occupy separate lines.
    found = []
    for line in lines:
        match = re.match(r"^дати\s+([^:\d]{3,60}?)\s*:\s*(.*\d.*)$", line, re.I)
        if not match:
            continue
        label = re.sub(r"\s*\([A-Z]{2,6}\)", "", match.group(1)).strip().casefold()
        label = next((name for pattern, name in _DATE_LABELS if re.fullmatch(pattern, label)), None)
        if label is None:
            return []
        when = re.sub(r"\s+(?:року|р\.?)$", "", _clean(match.group(2)).rstrip(". "))
        found.append(f"{label}: {when}")
    return found if len(found) >= 2 else []


_DATE_LABELS = (
    (r"про[єе]кту", "Проєкт"), (r"обміну", "Обмін"), (r"тренінгу", "Тренінг"), (r"курсу", "Курс"),
    (r"(?:підготовчого\s+)?(?:планувального\s+)?візиту", "Підготовчий візит"),
)


CARD_LAYOUTS = ("v1", "v2")


def render_main_card(item, *, trusted_application_hosts: tuple[str, ...] | None = None,
                     future_erasmus_formats: FutureErasmusFormats = FutureErasmusFormats(),
                     layout: str = "v1", about_text: str | None = None,
                     form_text: str = "") -> str:
    """Compact, semantically grouped HTML card for Main publication.

    layout="v1" is the published format. layout="v2" (opt-in, Demo first)
    puts a type+country header, the deadline, dates, venue and a one-line
    funding summary first, flags hard restrictions, and ends with the fee,
    infopack and a dated apply link. No hashtags.
    """
    if layout not in CARD_LAYOUTS:
        raise ValueError(f"unknown card layout: {layout}")
    # Telegram can wrap a minimum-age plus onto its own formatting line.
    text = re.sub(r"(?m)(\b\d{1,2})[ \t]*\n[ \t]*\+(?=[ \t]*(?:\n|$))", r"\1+", item.text)
    links = tuple(item.links)
    quoted_title = re.search(r"(?:молодіжний\s+обмін|тренінговий\s+курс|youth\s+exchange|training\s+course).*?[«“\"]\s*([^»”\"]{2,160})", text, re.I)
    project_title = re.search(r"(?im)^[^\S\n]*(?:про[єе]кт|project)[^\S\n]*:[^\S\n]*([^\s\n][^\n]*)", text)
    if not project_title and layout == "v2":
        # «Проєкт:» with the name on the next line (Telegram formatting).
        next_line = re.search(r"(?im)^[^\S\n]*(?:про[єе]кт|project)[^\S\n]*:[^\S\n]*\n[^\S\n]*([^\s\n][^\n]*)", text)
        if (next_line and not _is_decoration(next_line.group(1))
                and not _is_section_boundary(next_line.group(1)) and len(_clean(next_line.group(1))) <= 160):
            project_title = next_line
    title = (_clean(project_title.group(1)) if project_title else
             _clean(quoted_title.group(1)) if quoted_title else (_named_program_title(text) or _title(text)))
    dates = _date_value(text)
    venue = _main_venue(text, getattr(item, "evidence", None))
    applications = _application_links(links, trusted_application_hosts)
    future_label = (format_label(text) if
                    _program_type(text) not in {'Молодіжний обмін', 'Тренінговий курс', 'Обмін для молодіжних працівників'}
                    and future_erasmus_formats.permits(getattr(item, 'posted_at', None)) else None)
    if future_label or (future_erasmus_formats.enabled and _program_type(text) in {
        'Молодіжний обмін', 'Тренінговий курс', 'Обмін для молодіжних працівників'
    }):
        applications = tuple(dict.fromkeys(applications + tuple(link for link in links if salto_application_url(link))))[:2]
    if not title or not venue or not applications:
        raise CardValidationError("compact card requires title, venue, and application link")
    purpose_items = _tidy_items(_main_purpose(text))
    participant_text, ages = _main_age_pairs(text)
    section_text = re.sub(
        r"(?im)^(?:•[ \t]+)?(?:робоча[ \t]+мова|working[ \t]+language)\b[ \t]*:?[ \t]*"
        r"(?:\n(?:•[ \t]+)?[ \t]*(?=англійськ|english))?(.*)$",
        lambda match: "Мова спілкування на проєкті: " + re.sub(
            r"^English\b", "англійська", match.group(1), flags=re.I),
        participant_text,
    ) if ages else participant_text
    participant_items = _main_section(
        section_text, r"^(?:participant\s+profile|requirements|for\s+whom|participants?|"
        r"профіль\s+учасник(?:а|ів)|вимоги(?:\s+для\s+учасників)?|кого\s+шукаємо|для\s+кого|умови\s+участі|умови\s+проєкту|"
        + (r"(?:ми\s+)?шукаємо\s+учасник\w*(?:/ць|\s+та\s+учасниць)?(?:,?\s+які)?|"
           r"профіль\s+(?:потенційних\s+)?учасник\w*(?:\s+про[єе]кту)?|ми\s+шукаємо|"
           r"тобі\s+можна\s+подавати\s+заявку\s+на\s+участь\s+в\s+(?:обміні|тренінгу|про[єе]кті),\s+якщо\s+ти|"
           if layout == "v2" else "")
        + r"ми\s+шукаємо\s+учасників(?:/ць)?(?:,?\s+які)?|учасники|"
        r"тобі\s+можна\s+подавати\s+заявку\s+на\s+участь\s+в\s+обміні,\s+якщо\s+ти)"
        r"(?:\s*[:?]\s*|\s*$)(.*)$",
    )
    age_fallback = not participant_items and bool(ages)
    if age_fallback:
        participant_items = _main_section(section_text, r"^- (Вік:.*)$")
    if not participant_items:
        participant_items = _participant_items(participant_text, project_language_label=True)
    else:
        for value in _participant_items(participant_text, project_language_label=True):
            if (age_fallback or value.startswith(("Вік ", "Мова спілкування на проєкті:"))) and value not in participant_items:
                participant_items.append(value)
    for age in ages:
        if age not in participant_items:
            participant_items.append(age)
    for requirement in _main_travel_requirements(text):
        if not any(requirement.casefold().rstrip('.!') in value.casefold() for value in participant_items):
            participant_items.append(requirement)
    participant_items = _tidy_items([_main_concise(value) for value in participant_items])
    programme_items = _tidy_items(_main_program_items(text, v2=layout == "v2"))
    funding_values = _main_section(
        text, r"^(?:фінансування|фінансові\s+умови|funding|costs?\s+covered)\s*[:?—-]?\s*(.*)$"
        if layout != "v2" else
        r"^(?:фінансування(?:\s+про[єе]кту)?|фінансові\s+умови|оплачується|funding|costs?\s+covered)"
        r"\s*[:?—-]?\s*(.*)$")
    if not funding_values:
        participation_costs = _main_section(
            text, r"^умови\s+участі\s*[:?]?\s*(.*)$",
            stop_pattern=r"^деталі\s+та\s+подання\s+заявки\b",
        )
        # This heading can also contain eligibility. Use it as funding only
        # when every complete item is explicitly about coverage/costs.
        if participation_costs and all(re.search(
            r"проживання|харчування|компенсац\w*\s+проїзду|внесок\s+учасника",
            value, re.I,
        ) for value in participation_costs):
            funding_values = participation_costs
    fee_pattern = _MAIN_FEE_PATTERN
    funding_fees = []
    coverage_values = []
    for value in funding_values:
        fee = re.search(fee_pattern, value, re.I)
        if not fee:
            coverage_values.append(value)
            continue
        # Split only at a source clause boundary immediately before the fee
        # (including optionality qualifiers). Keep coverage/negation verbatim.
        boundary = re.search(
            r"[,;.]\s+(?:(?:необов[’']язковий|добровільний|optional|voluntary)\s+)?$",
            value[:fee.start()], re.I)
        if boundary:
            coverage_values.append(value[:boundary.start()])
            funding_fees.append(value[boundary.start() + 1:].lstrip())
        else:
            funding_fees.append(value)
    funding_values = coverage_values
    # Keep source bullets, but rejoin formatting-wrapped prose (e.g. Erasmus +).
    if funding_values and re.search(r"\b(?:програмою|programme|program)$", funding_values[0], re.I):
        funding_values = [" ".join(funding_values)]
    funding_values = _tidy_items([_main_concise(value) for value in funding_values])
    funding = None if funding_values or funding_fees else _funding(text)
    fee_lines = _lines(text)
    fee_starts = [index for index, line in enumerate(fee_lines)
                  if re.match(_MAIN_FEE_PATTERN, line, re.I)]
    contribution_values = []
    for position, start in enumerate(fee_starts):
        end = fee_starts[position + 1] if position + 1 < len(fee_starts) else len(fee_lines)
        values = _main_section(
            "\n".join(fee_lines[start:end]), rf"^({_MAIN_FEE_PATTERN}.*)$"
        )
        # A wrapped fee already extracted from Funding is the same source
        # clause, not another contribution. Its following prose stays there.
        if values and values[0] in funding_fees:
            continue
        contribution_values.extend(values)
    fee_block_notes: list[str] = []
    if layout == "v2" and contribution_values:
        block = _v2_fee_block(text)
        if block:
            contribution_values, fee_block_notes = [block[0]], block[1]
    contribution = " ".join(contribution_values) if contribution_values else _contribution(text)
    if funding_fees and contribution_values:
        separate_fee = " ".join(contribution_values)
        if separate_fee not in funding_fees:
            funding_fees.append(separate_fee)
    funding_values, moved_fee = _merge_fee_items(
        funding_values, " ".join(funding_fees) if funding_fees else (contribution or ""))
    if moved_fee and not funding_fees:
        contribution = moved_fee
    deadline = _main_deadline(text)
    from .form_presentation import validated_presentation
    from .models import Post
    from datetime import datetime

    # Observation timestamps are ISO strings; source binding uses the original
    # Post representation. No derived text is passed into the parser/classifier.
    presentation = None
    if getattr(getattr(item, 'evidence', None), 'presentation', None):
        posted = item.posted_at
        if isinstance(posted, str):
            posted = datetime.fromisoformat(posted)
        presentation_post = Post(item.source, item.message_id,
                                 getattr(item, 'url', getattr(item, 'post_url', '')),
                                 item.text, tuple(item.links), posted, item.evidence)
        presentation = validated_presentation(presentation_post)
    if presentation:
        funding_values = [presentation['fields']['funding']['quote']]
        funding = None
    v2 = layout == "v2"
    official = _official_link(links, applications)
    if v2:
        title = _v2_project_name(text, title)
        if deadline:
            posted_at = getattr(item, "posted_at", None)
            if isinstance(posted_at, str):
                try:
                    posted_at = datetime.fromisoformat(posted_at)
                except ValueError:
                    posted_at = None
            deadline = _deadline_display(deadline, posted_at)
        country = card_country(venue)
        date_items = _v2_date_items(text)
        stages = _v2_stages(text)
        if stages:
            # One card, several countries: every part with its own dates.
            places = [_localize_country(place) for _, _, place in stages if place]
            found = [card_country(place) for _, _, place in stages if place]
            found = list(dict.fromkeys(value for value in found if value))
            if found:
                country = (" та ".join(name for name, _ in found), "".join(flag for _, flag in found))
            date_items = [
                f"{label}{', ' + card_country(place)[0] if place and card_country(place) else ''}: {when}"
                for label, when, place in stages
            ]
            if places:
                venue = ", ".join(dict.fromkeys(places))
        v2_args = dict(
            title=title, program_type=_program_type(text), country=country,
            date_items=date_items, contribution_values=contribution_values,
            future_label=future_label, deadline=deadline, dates=dates, venue=venue,
            purpose_items=purpose_items, participant_items=participant_items,
            programme_items=programme_items, funding_values=funding_values, funding=funding,
            funding_fees=funding_fees, contribution=contribution, presentation=presentation,
            official=official, applications=applications, source_text=text)
        described = purpose_items + participant_items + programme_items
        # An explicitly supplied manual description takes precedence
        # over the sentences found in the post intro.
        v2_args["about"] = _clean(about_text) if about_text else _v2_about(text, described)
        # Conditions that followed the fee in the post, then form facts.
        v2_args["form_facts"] = list(fee_block_notes) + _v2_form_facts(
            form_text, text, described + list(funding_values) + list(fee_block_notes))
        fields, purpose_start, purpose_end = _v2_fields(**v2_args)
        # Too long for Telegram: drop the added lines first (form facts, the
        # intro description), then the activity list (the infopack/form still
        # has it). Binding facts stay.
        for trimmed in ({"form_facts": list(fee_block_notes)}, {"about": ""}, {"programme_items": []}):
            if len("\n".join(fields)) <= MAX_CARD_LENGTH:
                break
            v2_args.update(trimmed)
            fields, purpose_start, purpose_end = _v2_fields(**v2_args)
    else:
        fields = [f"<b>{_display_text(title[:240])}</b>", ""]
        if future_label:
            fields.append(f"<b>Формат:</b> {_display_text(future_label)}")
        if dates:
            fields.append(f"<b>Коли:</b> {_display_text(dates)}")
        fields.append(f"<b>Де:</b> {_display_text(venue)}")
        purpose_start = len(fields)
        if purpose_items:
            if len(purpose_items) == 1:
                fields.extend(["", f"💡 <b>Мета:</b> {_display_text(purpose_items[0])}"])
            else:
                fields.extend(["", "💡 <b>Мета:</b>", *[f"• {_display_text(value)}" for value in purpose_items]])
        purpose_end = len(fields)
        if participant_items:
            fields.extend(["", "👤 <b>Портрет учасників:</b>",
                           *[f"• {_display_text(value)}" for value in participant_items]])
        if programme_items:
            fields.extend(["", "🎯 <b>В програмі:</b>", *[f"• {_display_text(value)}" for value in programme_items]])
        if funding_values:
            if len(funding_values) > 1:
                fields.extend(["", "💶 <b>Фінансування:</b>", *[f"• {_display_text(value)}" for value in funding_values]])
            else:
                fields.extend(["", f"💶 <b>Фінансування:</b> {_display_text(funding_values[0])}"])
        elif funding:
            fields.extend(["", f"💶 <b>Фінансування:</b> {_display_text(_clean(funding))}"])
        if funding_fees:
            fee_heading = ("Внесок учасника:" if any(re.match(r"можливий\s+внесок", value, re.I)
                            for value in funding_fees) else "Внесок для підтвердження участі:")
            fields.extend(["", f"💳 <b>{fee_heading}</b>", *[f"• {_display_text(value)}" for value in funding_fees]])
        elif contribution:
            fields.extend(["", f"💳 <b>Внесок для підтвердження участі:</b> {_display_text(_clean(contribution))}"])
        if presentation:
            fields.extend(["", "💳 <b>Витрати учасника:</b>",
                           _display_text(presentation['fields']['participant_costs']['quote'])])
        if deadline:
            fields.extend(["", f"📅 <b>Дедлайн:</b> {_display_text(deadline)}"])
        if official:
            fields.extend(["", f'<a href="{html.escape(official, quote=True)}"><b>Інфопак і деталі</b></a>'])
        for application in applications:
            fields.extend(["", f'<a href="{html.escape(application, quote=True)}"><b>Подати заявку</b></a>'])
    card = "\n".join(fields)
    if len(card) > MAX_CARD_LENGTH and purpose_items:
        # Remove only adjacent verbatim repeated purpose sentences, never
        # truncate source clauses or touch financial/eligibility sections.
        for original in purpose_items:
            unique = []
            for sentence in re.split(r"(?<=[.!?])\s+", original):
                if not unique or sentence != unique[-1]:
                    unique.append(sentence)
            compact = " ".join(unique)
            if original != compact:
                for index in range(purpose_start, purpose_end):
                    fields[index] = fields[index].replace(
                        _display_text(original), _display_text(compact))
        card = "\n".join(fields)
        # Multiple long goals can overflow the card. The first goals
        # stay verbatim, the last ones go; a single goal sits on the heading line.
        goal_lines = list(range(purpose_start + 2, purpose_end))
        while len(card) > MAX_CARD_LENGTH and len(goal_lines) > 1:
            fields[goal_lines.pop()] = None
            if len(goal_lines) == 1:
                fields[purpose_start + 1] = "💡 <b>Мета:</b> " + fields[goal_lines[0]][2:]
                fields[goal_lines.pop()] = None
            card = "\n".join(value for value in fields if value is not None)
        fields = [value for value in fields if value is not None]
    if len(card) > MAX_CARD_LENGTH:
        raise CardValidationError(f"card exceeds {MAX_CARD_LENGTH} characters")
    return card
