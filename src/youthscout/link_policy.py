import os
import re
from collections.abc import Iterable
from urllib.parse import urlsplit

KNOWN_APPLICATION_HOSTS = {
    "forms.gle",
    "forms.office.com",
    "form.jotform.com",
    "jotform.com",
    "tally.so",
    "airtable.com",
    "typeform.com",
}


def _configured_application_hosts() -> set[str]:
    return {
        host.strip().casefold().rstrip(".")
        for host in os.environ.get("YOUTHSCOUT_TRUSTED_APPLICATION_HOSTS", "").split(",")
        if host.strip()
    }


def _matches_host(hostname: str, allowed_hosts: set[str]) -> bool:
    return any(hostname == allowed or hostname.endswith("." + allowed) for allowed in allowed_hosts)


def is_official_training_application_url(url: str) -> bool:
    """Recognize concrete official application paths, never whole domains."""
    try:
        parsed = urlsplit(url)
        if parsed.scheme != 'https' or parsed.username or parsed.password or parsed.port is not None:
            return False
        if parsed.netloc == 'tcanetplatform.com':
            return bool(re.fullmatch(r'/form/[a-z0-9][a-z0-9-]*/?', parsed.path))
        return False
    except ValueError:
        return False


def is_trusted_application_url(
    url: str,
    trusted_hosts: Iterable[str] | None = None,
) -> bool:
    """Return true only for a known form service or explicitly trusted host."""
    parsed = urlsplit(url)
    hostname = (parsed.hostname or "").casefold().removeprefix("www.").rstrip(".")
    path = parsed.path.casefold()
    if not hostname or parsed.scheme != "https":
        return False
    if is_official_training_application_url(url):
        return True
    if hostname == "docs.google.com":
        return path.startswith("/forms/")
    if hostname == "typeform.com" or hostname.endswith(".typeform.com"):
        return True
    if hostname in KNOWN_APPLICATION_HOSTS:
        return True
    configured = (
        _configured_application_hosts()
        if trusted_hosts is None
        else {host.casefold().rstrip(".") for host in trusted_hosts}
    )
    return _matches_host(hostname, configured)
