import http.client
import ipaddress
import os
import re
import socket
import ssl
# Fixed interpreter/worker argv, shell disabled; PDF bytes are sent only over stdin.
import subprocess  # nosec B404
import sys
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from .config import EnrichmentPolicy
from .extraction import extract_venue_evidence
from .link_policy import KNOWN_APPLICATION_HOSTS, is_trusted_application_url
from .models import ExternalEvidence, Post, evidence_binding


MAX_REDIRECTS = 3
MAX_DOCUMENT_BYTES = 1_000_000
MAX_PDF_PAGES = 25
MAX_EXTRACTED_TEXT = 200_000
MAX_PDF_OBJECTS = 2_000
MAX_PDF_DECODED_BYTES = 4_000_000
PDF_MEMORY_LIMIT_BYTES = 256 * 1024 * 1024
PDF_CPU_LIMIT_SECONDS = 2
PDF_TIMEOUT_SECONDS = 5
_ALLOWED_PORTS = {None, 80, 443}
_APPLICATION_HOSTS = KNOWN_APPLICATION_HOSTS | {"docs.google.com"}
_AGGREGATOR_HOSTS = {
    "t.me",
    "telegram.me",
    "instagram.com",
    "facebook.com",
    "x.com",
    "twitter.com",
}
_DEFAULT_EVIDENCE_HOSTS = _APPLICATION_HOSTS | {
    "drive.google.com",
    "forms.cloud.microsoft",
    "bit.ly",
    "tinyurl.com",
}
_REDIRECT_STATUSES = {301, 302, 303, 307, 308}


@dataclass(frozen=True)
class FetchedDocument:
    url: str
    role: str
    text: str
    trust: str = "untrusted"


@dataclass(frozen=True)
class ValidatedTarget:
    url: str
    scheme: str
    hostname: str
    port: int
    request_target: str
    ip: str


@dataclass(frozen=True)
class _PinnedResponse:
    status: int
    headers: dict[str, str]
    body: bytes


def classify_link(
    url: str,
    trusted_application_hosts: tuple[str, ...] | None = None,
) -> str:
    parsed = urlsplit(url)
    host = (parsed.hostname or "").casefold().removeprefix("www.")
    path = parsed.path.casefold()
    if host in _AGGREGATOR_HOSTS:
        return "aggregator"
    if is_trusted_application_url(url, trusted_application_hosts):
        return "application"
    if "infopack" in path or path.endswith(".pdf") or host == "drive.google.com":
        return "infopack"
    if host and parsed.scheme in {"http", "https"}:
        return "official"
    return "other"


def _configured_hosts(name: str) -> set[str]:
    return {
        host.strip().casefold().rstrip(".")
        for host in os.environ.get(name, "").split(",")
        if host.strip()
    }


def _configured_max_links() -> int:
    try:
        value = int(os.environ.get("YOUTHSCOUT_MAX_LINKS_PER_POST", "3"))
    except ValueError:
        return 3
    return min(3, max(1, value))


def _host_matches(hostname: str, allowed_hosts: set[str]) -> bool:
    return any(hostname == allowed or hostname.endswith("." + allowed) for allowed in allowed_hosts)


def _validate_url_shape(
    url: str,
    allowed_evidence_hosts: tuple[str, ...] | None = None,
):
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("only public http/https URLs are allowed")
    if parsed.username or parsed.password:
        raise ValueError("URL credentials are forbidden")
    if not parsed.hostname:
        raise ValueError("URL hostname is missing")
    try:
        port = parsed.port
    except ValueError:
        raise ValueError("invalid URL port") from None
    if port not in _ALLOWED_PORTS:
        raise ValueError("non-standard URL ports are forbidden")
    hostname = parsed.hostname.casefold().rstrip(".")
    configured_hosts = (
        _configured_hosts("YOUTHSCOUT_ALLOWED_EVIDENCE_HOSTS")
        if allowed_evidence_hosts is None
        else set(allowed_evidence_hosts)
    )
    allowed_hosts = _DEFAULT_EVIDENCE_HOSTS | configured_hosts
    if not _host_matches(hostname, allowed_hosts):
        raise ValueError("evidence hostname is not allowlisted")
    if hostname in {"localhost", "localhost.localdomain"} or hostname.endswith(".local"):
        raise ValueError("local hostnames are forbidden")
    return parsed, hostname, port or (443 if parsed.scheme == "https" else 80)


def _resolve_public_addresses(hostname: str, port: int) -> tuple[str, ...]:
    try:
        addresses = {
            str(item[4][0]).split("%", 1)[0]
            for item in socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
        }
    except socket.gaierror:
        raise ValueError("URL hostname cannot be resolved") from None
    if not addresses:
        raise ValueError("URL hostname resolved to no addresses")
    for address in addresses:
        if not ipaddress.ip_address(address).is_global:
            raise ValueError("private or non-global destination is forbidden")
    return tuple(sorted(addresses, key=lambda value: (ipaddress.ip_address(value).version, value)))


def _validated_target(
    url: str,
    allowed_evidence_hosts: tuple[str, ...] | None = None,
) -> ValidatedTarget:
    parsed, hostname, port = _validate_url_shape(url, allowed_evidence_hosts)
    addresses = _resolve_public_addresses(hostname, port)
    request_target = parsed.path or "/"
    if parsed.query:
        request_target += "?" + parsed.query
    return ValidatedTarget(url, parsed.scheme, hostname, port, request_target, addresses[0])


def validate_public_url(
    url: str,
    allowed_evidence_hosts: tuple[str, ...] | None = None,
) -> str:
    _validated_target(url, allowed_evidence_hosts)
    return url


def _verify_peer_ip(expected: str, actual: str) -> None:
    expected_ip = ipaddress.ip_address(expected.split("%", 1)[0])
    actual_ip = ipaddress.ip_address(actual.split("%", 1)[0])
    if expected_ip != actual_ip or not actual_ip.is_global:
        raise RuntimeError("connected peer IP did not match validated public destination")


class _PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, target: ValidatedTarget):
        super().__init__(target.hostname, target.port, timeout=15)
        self._pinned_ip = target.ip
        # HTTPConnection.__init__ installs an instance attribute which shadows
        # subclass methods named _create_connection. Bind after super().__init__.
        self._create_connection = self._connect_pinned

    def _connect_pinned(self, address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None):
        return socket.create_connection((self._pinned_ip, self.port), timeout, source_address)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, target: ValidatedTarget):
        super().__init__(
            target.hostname,
            target.port,
            timeout=15,
            context=ssl.create_default_context(),
        )
        self._pinned_ip = target.ip
        # HTTPConnection.__init__ installs an instance attribute which shadows
        # subclass methods named _create_connection. Bind after super().__init__.
        self._create_connection = self._connect_pinned

    def _connect_pinned(self, address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None):
        return socket.create_connection((self._pinned_ip, self.port), timeout, source_address)


def _request_pinned(target: ValidatedTarget) -> _PinnedResponse:
    connection_class = _PinnedHTTPSConnection if target.scheme == "https" else _PinnedHTTPConnection
    connection = connection_class(target)
    default_port = 443 if target.scheme == "https" else 80
    host_header = target.hostname if target.port == default_port else f"{target.hostname}:{target.port}"
    try:
        connection.connect()
        if connection.sock is None:
            raise RuntimeError("evidence transport did not establish a socket")
        _verify_peer_ip(target.ip, connection.sock.getpeername()[0])
        connection.request(
            "GET",
            target.request_target,
            headers={"Host": host_header, "User-Agent": "YouthScoutEvidenceFetcher/1.0"},
        )
        response = connection.getresponse()
        headers = {name.casefold(): value for name, value in response.getheaders()}
        length = headers.get("content-length")
        try:
            if length is not None and int(length) > MAX_DOCUMENT_BYTES:
                raise RuntimeError("official source exceeds size limit")
        except ValueError:
            raise RuntimeError("official source returned invalid Content-Length") from None
        body = response.read(MAX_DOCUMENT_BYTES + 1)
        if len(body) > MAX_DOCUMENT_BYTES:
            raise RuntimeError("official source exceeds size limit")
        return _PinnedResponse(response.status, headers, body)
    except (OSError, http.client.HTTPException, ssl.SSLError):
        raise RuntimeError("official-source fetch failed") from None
    finally:
        connection.close()


def _extract_pdf_text(raw: bytes) -> str:
    if not raw.startswith(b"%PDF"):
        raise RuntimeError("invalid PDF document")
    worker = Path(__file__).with_name("_pdf_worker.py")
    command = [
        sys.executable,
        "-I",
        str(worker),
        str(MAX_PDF_PAGES),
        str(MAX_EXTRACTED_TEXT),
        str(MAX_PDF_OBJECTS),
        str(MAX_PDF_DECODED_BYTES),
        str(PDF_MEMORY_LIMIT_BYTES),
        str(PDF_CPU_LIMIT_SECONDS),
    ]
    process = None
    try:
        # Command and limits are application constants; no user input reaches argv.
        process = subprocess.Popen(  # nosec B603
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
            close_fds=True,
        )
        stdout, stderr = process.communicate(input=raw, timeout=PDF_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        if process is not None:
            process.kill()
            process.communicate()
        raise RuntimeError("PDF extraction timed out") from None
    except (OSError, ValueError):
        raise RuntimeError("invalid PDF document") from None
    if process.returncode != 0:
        message = stderr.decode("utf-8", errors="replace").strip()
        if process.returncode < 0 or not message:
            message = "PDF extraction exceeded resource limit"
        raise RuntimeError(message[:300])
    if len(stdout) > MAX_EXTRACTED_TEXT * 4:
        raise RuntimeError("PDF worker output exceeds limit")
    try:
        return stdout.decode("utf-8")
    except UnicodeDecodeError:
        raise RuntimeError("invalid PDF worker output") from None


def extract_document_text(raw: bytes, content_type: str, role: str) -> str:
    if len(raw) > MAX_DOCUMENT_BYTES:
        raise RuntimeError("official source exceeds size limit")
    normalized_type = content_type.split(";", 1)[0].strip().casefold()
    if normalized_type == "application/pdf" or (role == "infopack" and raw.startswith(b"%PDF")):
        return _extract_pdf_text(raw)
    if normalized_type not in {"text/html", "text/plain"}:
        raise RuntimeError("unsupported official-source content type")
    decoded = raw.decode("utf-8", errors="replace")
    if normalized_type == "text/html":
        soup = BeautifulSoup(decoded, "html.parser")
        for tag in soup(["script", "style", "noscript"]):
            tag.decompose()
        return " ".join(soup.get_text(" ", strip=True).split())
    return " ".join(decoded.split())


def _is_authoritative(
    url: str,
    role: str,
    authoritative_evidence_hosts: tuple[str, ...] | None = None,
) -> bool:
    parsed = urlsplit(url)
    if role == "application" or parsed.scheme != "https":
        return False
    hostname = (parsed.hostname or "").casefold().rstrip(".")
    allowed = (
        _configured_hosts("YOUTHSCOUT_AUTHORITATIVE_EVIDENCE_HOSTS")
        if authoritative_evidence_hosts is None
        else set(authoritative_evidence_hosts)
    )
    return _host_matches(hostname, allowed)


def safe_fetch(
    url: str,
    role: str,
    *,
    allowed_evidence_hosts: tuple[str, ...] | None = None,
    authoritative_evidence_hosts: tuple[str, ...] | None = None,
    trusted_application_hosts: tuple[str, ...] | None = None,
    resolve_publication_shortlinks: bool = False,
) -> FetchedDocument:
    current = url
    current_role = role
    publication_shortlink_seen = False
    for _ in range(MAX_REDIRECTS + 1):
        hostname = (urlsplit(current).hostname or "").casefold()
        normalized_hostname = hostname.rstrip(".")
        if normalized_hostname == "clipr.cc" or normalized_hostname.endswith(".clipr.cc"):
            if (not resolve_publication_shortlinks or role not in {"official", "infopack"}
                    or hostname not in {"clipr.cc", "www.clipr.cc"}):
                raise ValueError("publication shortlink hostname or role is forbidden")
            publication_shortlink_seen = True
        target = _validated_target(current, allowed_evidence_hosts)
        response = _request_pinned(target)
        if not isinstance(response, _PinnedResponse):
            raise RuntimeError("official-source fetch returned an invalid response")
        if response.status in _REDIRECT_STATUSES:
            location = response.headers.get("location")
            if not location:
                raise RuntimeError("redirect is missing Location")
            current = urljoin(current, location)
            current_role = classify_link(current, trusted_application_hosts)
            if current_role not in {"application", "infopack", "official"}:
                raise ValueError("redirect destination is not an evidence URL")
            continue
        if response.status < 200 or response.status >= 300:
            raise RuntimeError(f"official source returned an HTTP error: HTTP {response.status}")
        if (resolve_publication_shortlinks and role in {"official", "infopack"}
                and target.hostname in {"clipr.cc", "www.clipr.cc"}):
            if (response.status != 200 or response.headers.get("content-type", "")
                    .split(";", 1)[0].strip().casefold() != "text/html"):
                raise ValueError("invalid publication shortlink interstitial")
            def reject_duplicate_attribute(attributes, name, value):
                raise ValueError("malformed publication shortlink attributes")

            soup = BeautifulSoup(response.body, "html.parser",
                                 on_duplicate_attribute=reject_duplicate_attribute)
            anchors = soup.select("p.fallback-link-p a")
            if len(anchors) != 1 or not isinstance(anchors[0].get("href"), str):
                raise ValueError("ambiguous or missing publication shortlink fallback")
            destination = anchors[0]["href"].strip()
            if not destination:
                raise ValueError("missing publication shortlink destination")
            current = urljoin(current, destination)
            current_role = classify_link(current, trusted_application_hosts)
            if current_role not in {"official", "infopack"}:
                raise ValueError("publication shortlink destination is not detail evidence")
            continue
        if publication_shortlink_seen and (
            current_role not in {"official", "infopack"}
            or _host_matches(target.hostname, {"bit.ly", "tinyurl.com"})
        ):
            raise ValueError("publication shortlink must end at direct detail evidence")
        text = extract_document_text(
            response.body,
            response.headers.get("content-type", ""),
            current_role,
        )
        trust = (
            "authoritative"
            if _is_authoritative(
                current,
                current_role,
                authoritative_evidence_hosts,
            )
            else "untrusted"
        )
        return FetchedDocument(current, current_role, text, trust)
    raise RuntimeError("too many official-source redirects")


def _organization(text: str) -> str | None:
    patterns = (
        r"responsible\s+organi[sz]ation\s*:\s*([^.!?]{2,120})",
        r"organizer\s*:\s*([^.!?]{2,120})",
        r"організаці[яї],?\s+яка\s+(?:проводить|організовує)\s*:\s*([^.!?]{2,120})",
    )
    for pattern in patterns:
        match = re.search(pattern, text, re.I)
        if match:
            return " ".join(match.group(1).split()).strip(" :;,–—-")
    return None


def enrich_presentation_only(
    post: Post,
    fetcher=None,
    *,
    policy: EnrichmentPolicy | None = None,
) -> Post:
    """Attach form display quotes, never classification/authority claims.

    Called only after ACCEPT on new raw backlog. Existing unbound evidence must
    not be rebound: doing so could activate previously unchecked authority flags.
    Unsupported/failed fetches leave the original post (and its hash) untouched.
    """
    from .form_presentation import aggregate_presentation

    binding = evidence_binding(post)
    previous = post.evidence
    if previous is not None and previous.binding != binding:
        return post
    if previous is not None and previous.applications_closed:
        return post
    hosts = policy.trusted_application_hosts if policy is not None else None
    max_links = policy.max_links_per_post if policy is not None else _configured_max_links()
    attempted = 0
    documents = []
    for url in dict.fromkeys(post.links):
        if classify_link(url, hosts) != 'application':
            continue
        if attempted >= max_links:
            break
        attempted += 1
        try:
            document = (fetcher(url, 'application') if fetcher is not None else safe_fetch(
                url, 'application',
                allowed_evidence_hosts=policy.allowed_evidence_hosts if policy is not None else None,
                authoritative_evidence_hosts=policy.authoritative_evidence_hosts if policy is not None else None,
                trusted_application_hosts=hosts,
            ))
            if document.role != 'application' or re.search(
                r'no\s+longer\s+accepting\s+responses|applications?\s+(?:are\s+)?closed|'
                r'registration\s+closed|форма\s+більше\s+не\s+приймає\s+відповід', document.text, re.I
            ):
                continue
            documents.append((url, document))
        except (RuntimeError, ValueError):
            continue
    presentation = aggregate_presentation(post, documents)
    if presentation is not None:
        evidence = previous if previous is not None else ExternalEvidence(binding=binding)
        return replace(post, evidence=replace(evidence, presentation=presentation))
    return post


def enrich_post(
    post: Post,
    fetcher=None,
    *,
    as_of: date | None = None,
    policy: EnrichmentPolicy | None = None,
) -> Post:
    trusted_application_hosts = (
        policy.trusted_application_hosts if policy is not None else None
    )
    max_links = policy.max_links_per_post if policy is not None else _configured_max_links()

    def fetch(url: str, role: str) -> FetchedDocument:
        if fetcher is not None:
            return fetcher(url, role)
        return safe_fetch(
            url,
            role,
            allowed_evidence_hosts=(
                policy.allowed_evidence_hosts if policy is not None else None
            ),
            authoritative_evidence_hosts=(
                policy.authoritative_evidence_hosts if policy is not None else None
            ),
            trusted_application_hosts=trusted_application_hosts,
        )

    documents: list[FetchedDocument] = []
    application_documents = []
    for url in post.links:
        role = classify_link(url, trusted_application_hosts)
        if role not in {"application", "infopack", "official"}:
            continue
        try:
            document = fetch(url, role)
        except (RuntimeError, ValueError):
            continue
        documents.append(document)
        if role == 'application' and document.role == 'application':
            application_documents.append((url, document))
        if len(documents) >= max_links:
            break

    from .form_presentation import aggregate_presentation

    presentation = aggregate_presentation(post, application_documents)
    binding = evidence_binding(post)
    previous = post.evidence if post.evidence and post.evidence.binding == binding else ExternalEvidence()
    authoritative_documents = [doc for doc in documents if doc.trust == "authoritative" and doc.role != "application"]
    untrusted_claim_documents = [
        doc
        for doc in documents
        if doc.trust != "authoritative"
        and doc.role != "application"
        and (
            re.search(r"\berasmus\s*\+|\berasmus\s+plus\b", doc.text, re.I)
            or extract_venue_evidence(doc.text).country
            or _organization(doc.text)
        )
    ]
    authoritative_venues = {
        venue.country
        for doc in authoritative_documents
        if (venue := extract_venue_evidence(doc.text)).country
    }
    all_venues = {
        venue.country
        for doc in documents
        if (venue := extract_venue_evidence(doc.text)).country
    }
    telegram_venue = extract_venue_evidence(post.text).country
    venue_conflict = previous.venue_conflict or len(authoritative_venues) > 1 or bool(
        telegram_venue and authoritative_venues and telegram_venue not in authoritative_venues
    )
    venue_country = previous.venue_country
    if len(authoritative_venues) == 1:
        venue_country = next(iter(authoritative_venues))
    official_erasmus = previous.official_erasmus or any(
        re.search(r"\berasmus\s*\+|\berasmus\s+plus\b", document.text, re.I)
        for document in authoritative_documents
    )
    applications_closed = previous.applications_closed or any(
        re.search(
            r"no\s+longer\s+accepting\s+responses|applications?\s+(?:are\s+)?closed|"
            r"registration\s+closed|форма\s+більше\s+не\s+приймає\s+відповід",
            document.text,
            re.I,
        )
        for document in documents
    )
    combined_authoritative = " ".join(document.text for document in authoritative_documents)
    organization = previous.responsible_organization or _organization(combined_authoritative)

    # A date contradiction is a fail-closed negative signal. It may come from
    # an authoritative page or a provenance-pinned corroborating archive, but
    # never from arbitrary untrusted content or an application form.
    reference_date = as_of or (post.posted_at.date() if post.posted_at else None)
    official_date_conflict = previous.official_date_conflict
    if reference_date and not official_date_conflict:
        from .rules import _program_dates

        telegram_dates = set(_program_dates(post.text, reference_date))
        official_date_conflict = any(
            telegram_dates
            and (document_dates := set(_program_dates(document.text, reference_date)))
            and telegram_dates.isdisjoint(document_dates)
            for document in documents
            if document.role != "application"
            and document.trust in {"authoritative", "corroborating"}
        )
    evidence = ExternalEvidence(
        official_erasmus=official_erasmus,
        responsible_organization=organization,
        venue_country=venue_country,
        official_date_conflict=official_date_conflict,
        applications_closed=applications_closed,
        evidence_urls=tuple(dict.fromkeys(previous.evidence_urls + tuple(doc.url for doc in documents))),
        authoritative=previous.authoritative or bool(authoritative_documents),
        binding=binding,
        venue_conflict=venue_conflict,
        unsafe_venue_ukraine=previous.unsafe_venue_ukraine or "Ukraine" in all_venues,
        authority_unknown=previous.authority_unknown or bool(untrusted_claim_documents),
        presentation=presentation if not applications_closed else None,
    )
    return replace(post, evidence=evidence)
