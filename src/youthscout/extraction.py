import re
from dataclasses import dataclass


@dataclass(frozen=True)
class VenueEvidence:
    country: str | None
    modality: str
    source: str | None


_COUNTRIES = {
    "albania": "Albania",
    "armenia": "Armenia",
    "austria": "Austria",
    "azerbaijan": "Azerbaijan",
    "belgium": "Belgium",
    "бельгія": "Belgium",
    "бельгії": "Belgium",
    "bosnia and herzegovina": "Bosnia and Herzegovina",
    "bulgaria": "Bulgaria",
    "croatia": "Croatia",
    "cyprus": "Cyprus",
    "czech republic": "Czechia",
    "czechia": "Czechia",
    "denmark": "Denmark",
    "estonia": "Estonia",
    "finland": "Finland",
    "фінляндія": "Finland",
    "фінляндії": "Finland",
    "france": "France",
    "georgia": "Georgia",
    "germany": "Germany",
    "greece": "Greece",
    "hungary": "Hungary",
    "iceland": "Iceland",
    "ireland": "Ireland",
    "italy": "Italy",
    "latvia": "Latvia",
    "lithuania": "Lithuania",
    "luxembourg": "Luxembourg",
    "malta": "Malta",
    "мальта": "Malta",
    "мальті": "Malta",
    "moldova": "Moldova",
    "montenegro": "Montenegro",
    "morocco": "Morocco",
    "марокко": "Morocco",
    "netherlands": "Netherlands",
    "north macedonia": "North Macedonia",
    "norway": "Norway",
    "poland": "Poland",
    "portugal": "Portugal",
    "romania": "Romania",
    "serbia": "Serbia",
    "slovakia": "Slovakia",
    "slovenia": "Slovenia",
    "spain": "Spain",
    "sweden": "Sweden",
    "turkey": "Türkiye",
    "türkiye": "Türkiye",
    "ukraine": "Ukraine",
    "україна": "Ukraine",
    "україні": "Ukraine",
    "польща": "Poland",
    "польщі": "Poland",
    "німеччина": "Germany",
    "німеччині": "Germany",
    "франція": "France",
    "франції": "France",
    "іспанія": "Spain",
    "іспанії": "Spain",
    "італія": "Italy",
    "італії": "Italy",
    "португалія": "Portugal",
    "португалії": "Portugal",
    "румунія": "Romania",
    "румунії": "Romania",
    "болгарія": "Bulgaria",
    "болгарії": "Bulgaria",
    "грузія": "Georgia",
    "грузії": "Georgia",
    "сакартвело": "Georgia",
    "туреччина": "Türkiye",
    "туреччині": "Türkiye",
    "литва": "Lithuania",
    "литві": "Lithuania",
    "латвія": "Latvia",
    "латвії": "Latvia",
    "естонія": "Estonia",
    "естонії": "Estonia",
    "чехія": "Czechia",
    "чехії": "Czechia",
    "словаччина": "Slovakia",
    "словаччині": "Slovakia",
    "словенія": "Slovenia",
    "словенії": "Slovenia",
    "хорватія": "Croatia",
    "хорватії": "Croatia",
    "угорщина": "Hungary",
    "угорщині": "Hungary",
    "греція": "Greece",
    "греції": "Greece",
    "кюрасао": "Curaçao",
    "curaçao": "Curaçao",
    "curacao": "Curaçao",
    "нідерланди": "Netherlands",
    "нідерландах": "Netherlands",
    "австрія": "Austria",
    "австрії": "Austria",
    "данія": "Denmark",
    "данії": "Denmark",
}

_UKRAINE_CITIES = ("kyiv", "kiev", "lviv", "odesa", "odessa", "kharkiv", "dnipro", "київ", "львів", "одеса", "харків", "дніпро")
_COUNTRY_PATTERN = "|".join(sorted((re.escape(name) for name in _COUNTRIES), key=len, reverse=True))


def _country_from_fragment(fragment: str) -> str | None:
    lowered = fragment.casefold()
    for city in _UKRAINE_CITIES:
        if re.search(rf"\b{re.escape(city)}\b", lowered):
            return "Ukraine"
    match = re.search(rf"\b({_COUNTRY_PATTERN})\b", lowered, re.I)
    if not match:
        return None
    return _COUNTRIES[match.group(1).casefold()]


def _trailing_country(fragment: str) -> str | None:
    """Country only as the trailing element of a '…, Country' venue value.

    Used for venue-label values that wrap across several lines, where the
    country sits on a continuation line (e.g. "Де: Regenerative Habitat
    OSADA.EARTH, Польща").  Rejects participant/nationality country lists,
    which do not end in a comma-separated country.
    """
    tail = fragment.strip()[-120:]
    match = re.search(
        rf",\s*[^,\n]{{0,60}}?\b({_COUNTRY_PATTERN})\s*$",
        tail,
        re.I,
    )
    if not match:
        return None
    return _COUNTRIES[match.group(1).casefold()]


_LOCATION_MARKER_COUNTRIES = {
    "la ferté-alais, франція": "France",
    "la ferté-alais, франція (50 км від парижа)": "France",
    "la ferté-alais, france": "France",
    "la ferté-alais, france (50 km from paris)": "France",
    "кюрасао (нідерланди, карибські острови)": "Curaçao",
    "curaçao (netherlands, caribbean islands)": "Curaçao",
    "curacao (netherlands, caribbean islands)": "Curaçao",
}


def _country_from_location_marker(fragment: str) -> str | None:
    """Recognize only audited standalone-pin location strings; all others fail closed."""
    normalized = " ".join(fragment.casefold().split())
    return _LOCATION_MARKER_COUNTRIES.get(normalized)


def extract_venue_evidence(text: str) -> VenueEvidence:
    fully_online = bool(
        re.search(
            r"\b(?:fully\s+online|online[- ]only|100%\s+online)\b|"
            r"\b(?:повністю|виключно)\s+онлайн\b|\bонлайн[- ]формат\b",
            text,
            re.I,
        )
    )
    hybrid = bool(re.search(r"\bhybrid\b|\bгібридн\w*", text, re.I))
    if fully_online and not hybrid:
        return VenueEvidence(country=None, modality="online", source="text")

    labels = re.finditer(
        r"(?<!\w)(?:(?:physical\s+venue|venue|location|project\s+place|host\s+country|where|"
        r"місце(?:\s+проведення)?|локаці[яї]|країна\s+проведення)(?!\w)\s*[:\-]?\s*|"
        r"де(?!\w)\s*(?:\?|[:\-])\s*)([^\n]{2,120})",
        text,
        re.I,
    )
    for match in labels:
        fragment = match.group(1)
        if re.match(r"^(?:online|онлайн)(?:[.!?](?:\s|$)|$)", fragment.strip(), re.I):
            quote_spans = [quoted.span() for quoted in re.finditer(r'«[^»]*»|“[^”]*”|"[^"]*"', text)]
            prefix = text[text.rfind('\n', 0, match.start()) + 1:match.start()].lstrip()
            if prefix.startswith('>') or any(start <= match.start() < end for start, end in quote_spans):
                continue
            return VenueEvidence(country=None, modality="online", source="venue_label")
        country = _country_from_fragment(fragment)
        if country:
            return VenueEvidence(country=country, modality="hybrid" if hybrid else "physical", source="venue_label")
        following = [
            line.strip()
            for line in text[match.end(1) : match.end(1) + 240].splitlines()
            if line.strip()
        ][:2]
        if following:
            country = _trailing_country(" ".join([fragment] + following))
            if country:
                return VenueEvidence(country=country, modality="hybrid" if hybrid else "physical", source="venue_label")

    for match in re.finditer(
        r"(?:^|\n)[^\S\n]*📍[^\S\n]*\n[^\S\n]*([^\n]{2,120})",
        text,
    ):
        fragment = match.group(1)
        country = _country_from_location_marker(fragment)
        if country:
            return VenueEvidence(
                country=country,
                modality="hybrid" if hybrid else "physical",
                source="location_marker",
            )

    opportunity_phrase = re.search(
        rf"(?:youth\s+exchange|training\s+course|молодіжн\w*\s+обмін\w*|"
        rf"тренінг(?:ов\w*\s+курс\w*|[- ]курс\w*)?)"
        rf"(?:\s+erasmus\+?)?\s+(?:у|в|in)\s+"
        rf"([^\n.;]{{0,70}}\b({_COUNTRY_PATTERN})\b)",
        text,
        re.I,
    )
    if opportunity_phrase:
        country = _country_from_fragment(opportunity_phrase.group(1))
        if country:
            return VenueEvidence(country=country, modality="hybrid" if hybrid else "physical", source="opportunity_phrase")

    event_phrase = re.search(
        rf"(?:відбудеться|takes\s+place|will\s+be\s+held)[\s\S]{{0,100}}?(?:\bв\b|\bin\b)\s+([\s\S]{{0,100}}?\b({_COUNTRY_PATTERN})\b)",
        text,
        re.I,
    )
    if event_phrase:
        country = _country_from_fragment(event_phrase.group(1))
        if country:
            return VenueEvidence(country=country, modality="hybrid" if hybrid else "physical", source="event_phrase")

    country_match = re.search(rf"(?:\bin\b|\bв\b|\bу\b)\s+([^\n.;]{{0,70}}\b({_COUNTRY_PATTERN})\b)", text, re.I)
    if country_match:
        country = _country_from_fragment(country_match.group(1))
        if country:
            return VenueEvidence(country=country, modality="hybrid" if hybrid else "physical", source="in_country_phrase")

    return VenueEvidence(country=None, modality="hybrid" if hybrid else "physical", source=None)
