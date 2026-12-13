import ipaddress
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import yaml
from openpyxl import load_workbook

from .models import SourceRule
from .future_formats import FutureErasmusFormats
from datetime import datetime, timezone


class ConfigError(ValueError):
    """Raised when a YouthScout configuration is invalid."""


@dataclass(frozen=True)
class EnrichmentPolicy:
    allowed_evidence_hosts: tuple[str, ...]
    authoritative_evidence_hosts: tuple[str, ...]
    trusted_application_hosts: tuple[str, ...]
    max_links_per_post: int


@dataclass(frozen=True)
class YouthScoutConfig:
    config_version: int
    rules: dict[str, SourceRule]
    enrichment: EnrichmentPolicy
    future_erasmus_formats: FutureErasmusFormats = FutureErasmusFormats()
    main_card_layout: str = "v1"
    policy: str = "erasmus"

def _terms(value) -> tuple[str, ...]:
    if not value:
        return ()
    return tuple(x.strip().strip('"') for x in re.split(r"\s*;\s*", str(value)) if x.strip().strip('"'))


_CONFIG_FIELDS = {"config_version", "policy", "sources", "enrichment", "future_erasmus_formats", "main_card_layout"}
_SOURCE_FIELDS = {
    "type", "username", "url", "ngo", "enabled", "must", "any_of", "exclude", "categorization"
}
_ENRICHMENT_FIELDS = {
    "allowed_evidence_hosts",
    "authoritative_evidence_hosts",
    "trusted_application_hosts",
    "max_links_per_post",
}
_HOST_RE = re.compile(
    r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
)


def _string(value, field: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        qualifier = "a string" if allow_empty else "a non-empty string"
        raise ConfigError(f"{field} must be {qualifier}")
    return value


def _string_list(value, field: str, *, allow_empty: bool = True) -> tuple[str, ...]:
    if (
        not isinstance(value, list)
        or (not allow_empty and not value)
        or any(not isinstance(item, str) or not item.strip() for item in value)
    ):
        raise ConfigError(f"{field} must be a list of strings")
    return tuple(value)


def _source_rule(source: object) -> SourceRule:
    if not isinstance(source, dict):
        raise ConfigError("each source must be a mapping")
    unknown = set(source) - _SOURCE_FIELDS
    missing = _SOURCE_FIELDS - set(source)
    if unknown:
        raise ConfigError("unknown source field(s): " + ", ".join(sorted(unknown)))
    if missing:
        raise ConfigError("missing source field(s): " + ", ".join(sorted(missing)))
    if source["type"] != "telegram":
        raise ConfigError("unsupported source type; expected telegram")
    username = _string(source["username"], "username")
    if not re.fullmatch(r"[A-Za-z0-9_]+", username):
        raise ConfigError("username must contain only Telegram username characters")
    url = _string(source["url"], "url")
    parsed = urlparse(url)
    try:
        port = parsed.port
    except ValueError:
        raise ConfigError("Telegram URL must match source username") from None
    if (
        parsed.scheme != "https"
        or parsed.hostname not in {"t.me", "telegram.me"}
        or parsed.username
        or parsed.password
        or port not in {None, 443}
        or parsed.query
        or parsed.fragment
        or parsed.path.strip("/").casefold() != username.casefold()
    ):
        raise ConfigError("Telegram URL must match source username")
    if type(source["enabled"]) is not bool:
        raise ConfigError("enabled must be a boolean")
    return SourceRule(
        username=username,
        ngo=_string(source["ngo"], "ngo"),
        must=_string_list(source["must"], "must", allow_empty=False),
        any_of=_string_list(source["any_of"], "any_of", allow_empty=False),
        exclude=_string_list(source["exclude"], "exclude"),
        categorization=_string(source["categorization"], "categorization", allow_empty=True),
    )


def _hosts(value: object, field: str) -> tuple[str, ...]:
    values = _string_list(value, field)
    result = tuple(host.casefold().rstrip(".") for host in values)
    for host in result:
        try:
            ipaddress.ip_address(host)
        except ValueError:
            pass
        else:
            raise ConfigError(f"{field} contains a malformed host")
        if host == "localhost" or not _HOST_RE.fullmatch(host):
            raise ConfigError(f"{field} contains a malformed host")
    return result


def _enrichment_policy(value: object) -> EnrichmentPolicy:
    if not isinstance(value, dict):
        raise ConfigError("enrichment must be a mapping")
    unknown = set(value) - _ENRICHMENT_FIELDS
    missing = _ENRICHMENT_FIELDS - set(value)
    if unknown:
        raise ConfigError("unknown enrichment field(s): " + ", ".join(sorted(unknown)))
    if missing:
        raise ConfigError("missing enrichment field(s): " + ", ".join(sorted(missing)))
    max_links = value["max_links_per_post"]
    if type(max_links) is not int or not 1 <= max_links <= 3:
        raise ConfigError("max_links_per_post must be between 1 and 3")
    allowed_hosts = _hosts(value["allowed_evidence_hosts"], "allowed_evidence_hosts")
    authoritative_hosts = _hosts(
        value["authoritative_evidence_hosts"], "authoritative_evidence_hosts"
    )
    if any(
        not any(host == allowed or host.endswith("." + allowed) for allowed in allowed_hosts)
        for host in authoritative_hosts
    ):
        raise ConfigError("authoritative evidence hosts must be allowed evidence hosts")
    return EnrichmentPolicy(
        allowed_evidence_hosts=allowed_hosts,
        authoritative_evidence_hosts=authoritative_hosts,
        trusted_application_hosts=_hosts(
            value["trusted_application_hosts"], "trusted_application_hosts"
        ),
        max_links_per_post=max_links,
    )


def _future_formats(value) -> FutureErasmusFormats:
    if value is None:
        return FutureErasmusFormats()
    if not isinstance(value, dict) or set(value) != {'enabled', 'activate_after'}:
        raise ConfigError('future_erasmus_formats requires enabled and activate_after')
    if type(value['enabled']) is not bool:
        raise ConfigError('future_erasmus_formats.enabled must be boolean')
    cutoff = value['activate_after']
    if cutoff is not None:
        try:
            if not isinstance(cutoff, str):
                raise ValueError()
            cutoff = datetime.fromisoformat(cutoff.replace('Z', '+00:00'))
            if cutoff.utcoffset() is None:
                raise ValueError()
            cutoff = cutoff.astimezone(timezone.utc)
        except ValueError:
            raise ConfigError('activate_after must be an aware ISO-8601 timestamp') from None
    if value['enabled'] and cutoff is None:
        raise ConfigError('enabled future formats require activate_after')
    return FutureErasmusFormats(value['enabled'], cutoff)


def load_config(path: Path) -> YouthScoutConfig:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigError(f"cannot load configuration: {exc}") from None
    if not isinstance(raw, dict) or type(raw.get("config_version")) is not int or raw["config_version"] != 1:
        raise ConfigError("config_version must be 1")
    unknown = set(raw) - _CONFIG_FIELDS
    if unknown:
        raise ConfigError("unknown configuration field(s): " + ", ".join(sorted(unknown)))
    policy = raw.get("policy", "erasmus")
    if policy != "erasmus":
        raise ConfigError("unknown policy; expected erasmus")
    sources = raw.get("sources")
    if not isinstance(sources, list):
        raise ConfigError("sources must be a list")
    source_rules = [_source_rule(source) for source in sources]
    usernames = [rule.username.casefold() for rule in source_rules]
    if len(usernames) != len(set(usernames)):
        raise ConfigError("duplicate source username")
    rules = {
        rule.username: rule
        for source, rule in zip(sources, source_rules)
        if source["enabled"]
    }
    enrichment = _enrichment_policy(raw.get("enrichment"))
    main_card_layout = raw.get("main_card_layout", "v1")
    if main_card_layout not in ("v1", "v2"):
        raise ConfigError("main_card_layout must be v1 or v2")
    return YouthScoutConfig(
        config_version=raw["config_version"],
        policy=policy,
        rules=rules,
        enrichment=enrichment,
        future_erasmus_formats=_future_formats(raw.get('future_erasmus_formats')),
        main_card_layout=main_card_layout,
    )


def load_rules(path: Path) -> dict[str, SourceRule]:
    ws = load_workbook(path, read_only=True, data_only=True)["Filters_Import"]
    rows = ws.iter_rows(values_only=True)
    headers = next(rows)
    col = {str(v).strip(): i for i, v in enumerate(headers)}
    result = {}
    for row in rows:
        if str(row[col["Source"]] or "").lower() != "telegram":
            continue
        url = str(row[col["URL"]]).rstrip("/")
        username = urlparse(url).path.strip("/").split("/")[-1]
        result[username] = SourceRule(
            username=username, ngo=str(row[col["NGO"]]),
            must=_terms(row[col["Must (one required)"]]),
            any_of=_terms(row[col["OR/OR (one required)"]]),
            exclude=_terms(row[col["EXCLUDE (any rejects)"]]),
            categorization=str(row[col["Categorization"]] or ""),
        )
    return result
