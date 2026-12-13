"""Read-only validation of the exact links in a card, immediately before dispatch."""
import html
import ipaddress
import json
import re
import subprocess  # nosec B404 -- fixed interpreter/module, shell disabled
import sys
from dataclasses import asdict
from urllib.parse import unquote, urlsplit

from bs4 import BeautifulSoup

from .enrichment import FetchedDocument, _validate_url_shape, classify_link, safe_fetch
from .future_formats import FutureErasmusFormats, salto_application_url
from .link_policy import is_official_training_application_url


def _publication_role(url, trusted, future_erasmus_formats):
    if future_erasmus_formats.enabled and salto_application_url(url):
        return 'application'
    return classify_link(url, trusted)

FETCH_DEADLINE_SECONDS = 25
MAX_CARD_LINKS = 3  # renderer: at most two applications and one detail/infopack


class LinkValidationError(ValueError):
    """Publication was not attempted; a link could not pass validation."""



_SALTO_HOSTS = ("salto-youth.net", "www.salto-youth.net")
_SALTO_TRAINING_PAGE = re.compile(
    r"https://(?:www\.)?salto-youth\.net/tools/european-training-calendar/training/[\w.-]+/?(?=[\"'\s<]|$)",
    re.I)


def _salto_training_page(value: str) -> bool:
    """An official SALTO European Training Calendar training page."""
    return bool(_SALTO_TRAINING_PAGE.search(value or ""))


def bounded_fetch(url: str, role: str, *, policy=None, future_erasmus_formats=FutureErasmusFormats()) -> FetchedDocument:
    """Bound DNS, redirects, socket reads and PDF extraction together.

    Each isolated worker reuses safe_fetch's host allowlist, validated/pinned
    public IP, TLS/peer checks and size/redirect limits. No Telegram code runs.
    subprocess.run kills and reaps its worker on a total deadline.
    """
    options = {}
    if policy is not None:
        options = {
            "allowed_evidence_hosts": list(dict.fromkeys(
                policy.allowed_evidence_hosts + policy.trusted_application_hosts
            )),
            "authoritative_evidence_hosts": policy.authoritative_evidence_hosts,
            "trusted_application_hosts": policy.trusted_application_hosts,
        }
    publication_hosts = ("sites.google.com",)
    resolve_shortlinks = role in {"official", "infopack"}
    if resolve_shortlinks:
        publication_hosts += ("clipr.cc", "www.clipr.cc")
    options["allowed_evidence_hosts"] = tuple(dict.fromkeys(
        tuple(options.get("allowed_evidence_hosts", ())) + publication_hosts
    ))
    # Only this exact opt-in application endpoint gains publication-fetch
    # permission; do not change evidence authority or host-wide form trust.
    if role == 'application' and is_official_training_application_url(url):
        options['allowed_evidence_hosts'] += (urlsplit(url).hostname,)
    if future_erasmus_formats.enabled and role == 'application' and salto_application_url(url):
        options['allowed_evidence_hosts'] += (urlsplit(url).hostname,)
    # A SALTO training-calendar page is the official infopack of a SALTO
    # training: fetch-checked like any
    # optional detail, without widening evidence authority.
    if resolve_shortlinks and _salto_training_page(url):
        options['allowed_evidence_hosts'] += (urlsplit(url).hostname,)
    options["resolve_publication_shortlinks"] = resolve_shortlinks
    try:
        result = subprocess.run(  # nosec B603 -- URL is JSON stdin, never command/argv
            [sys.executable, "-m", "youthscout.link_validation"],
            input=json.dumps({"url": url, "role": role, "options": options}),
            capture_output=True, text=True, timeout=FETCH_DEADLINE_SECONDS,
            check=False, shell=False,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError("network_uncertain: validation deadline exceeded") from None
    except OSError:
        raise RuntimeError("network_uncertain: validation worker unavailable") from None
    if result.returncode:
        raise RuntimeError("network_uncertain: validation worker failed")
    try:
        data = json.loads(result.stdout)
        if "error" in data:
            if data.get("type") == "ValueError":
                raise ValueError(data["error"])
            raise RuntimeError(data["error"])
        return FetchedDocument(**data)
    except (TypeError, KeyError, json.JSONDecodeError):
        raise RuntimeError("network_uncertain: invalid validation worker result") from None


def prepare_card_links(payload: str, policy=None, fetcher=None, *, future_erasmus_formats=FutureErasmusFormats()) -> str:
    """Prepare optional detail anchors without rewriting the rendered card.

    Application validation remains mandatory at dispatch; this helper never
    removes applications or forgives an unsafe URL/failed shortlink resolution.
    """
    trusted = policy.trusted_application_hosts if policy is not None else None
    allowed = tuple(policy.allowed_evidence_hosts + policy.trusted_application_hosts) if policy is not None else ()
    allowed += ("sites.google.com", "canva.link", "canva.com")
    if re.search(r"(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me)/", payload, re.I):
        raise LinkValidationError("unsafe_link: original-source URLs are forbidden; not sent")
    if len(BeautifulSoup(payload, "html.parser").find_all("a")) > MAX_CARD_LINKS:
        raise LinkValidationError("too_many_links: validation budget exceeded; not sent")

    def prepare_anchor(match):
        raw = match.group(0)
        anchor = BeautifulSoup(raw, "html.parser").find("a")
        url = str(anchor.get("href", ""))
        role = _publication_role(url, trusted, future_erasmus_formats)
        label = anchor.get_text(" ", strip=True)
        optional = bool(re.search(r"інфопак|деталі|infopack|details", label, re.I))
        if role == "application" or not optional:
            return raw
        hostname = (urlsplit(url).hostname or "").casefold()
        try:
            address = ipaddress.ip_address(hostname)
        except ValueError:
            address = None
        if (address is not None and not address.is_global) or hostname in {"localhost", "localhost.localdomain"} or hostname.endswith(".local"):
            raise LinkValidationError("unsafe_link: private detail destination; not sent")
        try:
            _validate_url_shape(url, allowed + ("clipr.cc", "www.clipr.cc")
                                + (_SALTO_HOSTS if _salto_training_page(url) else ()))
        except ValueError as exc:
            if str(exc) == "evidence hostname is not allowlisted":
                return ""  # unsupported OPTIONAL detail only; never an application
            raise LinkValidationError(f"unsafe_link: {exc}; not sent") from None
        if hostname not in {"clipr.cc", "www.clipr.cc"}:
            return raw
        try:
            document = fetcher(url, role) if fetcher is not None else bounded_fetch(url, role, policy=policy)
            _validate_url_shape(document.url, allowed)
            destination_host = (urlsplit(document.url).hostname or "").casefold().removeprefix("www.")
            if (any(destination_host == host or destination_host.endswith("." + host)
                    for host in {"clipr.cc", "bit.ly", "tinyurl.com"})
                    or classify_link(document.url, trusted) not in {"official", "infopack"}):
                raise ValueError("shortlink did not resolve to direct detail evidence")
        except Exception as exc:
            raise LinkValidationError(f"unsafe_link: detail resolution failed: {exc}; not sent") from None
        href = re.search(r"(?<![\w:-])href\s*=\s*([\"'])(.*?)\1", raw, re.I | re.S)
        if href is None:
            raise LinkValidationError("unsafe_link: malformed detail anchor; not sent")
        return raw[:href.start(2)] + html.escape(document.url, quote=True) + raw[href.end(2):]

    prepared = re.sub(r"<a\b[^>]*>.*?</a\s*>", prepare_anchor, payload, flags=re.I | re.S)
    # A dropped optional link must not leave an empty gap in the card.
    return re.sub(r"\n[ \t]*\n(?:[ \t]*\n)+", "\n\n", prepared).rstrip()


def fetch_form_text(payload: str, *, policy=None, fetcher=None) -> str:
    """Best-effort text of the card's first application form ('' on any failure).

    Read-only, through the same bounded fetch as validation. Used only to add
    form facts to a card; publication still validates every link separately.
    """
    trusted = policy.trusted_application_hosts if policy is not None else None
    for anchor in BeautifulSoup(payload, "html.parser").find_all("a"):
        url = str(anchor.get("href", ""))
        if classify_link(url, trusted) != "application":
            continue
        try:
            document = fetcher(url, "application") if fetcher is not None else bounded_fetch(
                url, "application", policy=policy)
        except Exception:
            return ""
        return document.text or ""
    return ""


def validate_card_links(payload: str, *, policy=None, fetcher=None, future_erasmus_formats=FutureErasmusFormats()) -> None:
    trusted = policy.trusted_application_hosts if policy is not None else None
    soup = BeautifulSoup(payload, "html.parser")
    urls = list(dict.fromkeys(str(a.get("href", "")) for a in soup.find_all("a")))
    # Source URLs are forbidden even as plain text; never create a source reply.
    if re.search(r"(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me)/", payload, re.I):
        raise LinkValidationError("unsafe_link: original-source URLs are forbidden; not sent")
    if not urls:
        raise LinkValidationError("missing_links: no checkable card links; not sent")
    if len(urls) > MAX_CARD_LINKS:
        raise LinkValidationError("too_many_links: validation budget exceeded; not sent")
    roles = [(url, _publication_role(url, trusted, future_erasmus_formats)) for url in urls]
    has_application = any(role == "application" for _, role in roles)
    for index, (url, role) in enumerate(roles, 1):
        if (role != "application" and
                (urlsplit(url).hostname or "").casefold().removeprefix("www.") in {"canva.link", "canva.com"}):
            # Only optional Canva infopacks may bypass its anti-bot content page.
            # Application closure and URL-shape checks must never be skipped.
            try:
                _validate_url_shape(url, ("canva.link", "canva.com"))
            except ValueError as exc:
                raise LinkValidationError(f"unsafe_link: {role} link {index}: {exc}; not sent") from None
            continue
        try:
            if role not in {"application", "infopack", "official"}:
                raise ValueError("not an evidence URL")
            document = (fetcher(url, role) if fetcher is not None
                        else bounded_fetch(url, role, policy=policy,
                            **({'future_erasmus_formats': future_erasmus_formats}
                               if future_erasmus_formats.enabled else {})))
        except ValueError as exc:
            code = "network_uncertain" if "resolv" in str(exc) else "unsafe_link"
            raise LinkValidationError(f"{code}: {role} link {index}: {exc}; not sent") from None
        except Exception as exc:
            status = re.search(r"HTTP (\d{3})", str(exc))
            # Google Forms can require cookies or authentication from a server-side
            # checker. 401 is therefore not evidence that a safely shaped,
            # trusted application URL is closed or unusable by a reader.
            if role == "application" and status and status.group(1) == "401":
                continue
            # Other HTTP errors still prove that the destination was unavailable.
            code = "http_unavailable" if status else "network_uncertain"
            detail = status.group(0) if status else "fetch could not be verified"
            raise LinkValidationError(f"{code}: {role} link {index}: {detail}; not sent") from None
        if role == "application" and (
            "closedform" in unquote(urlsplit(document.url).path).casefold().split("/")
            or re.search(
                r"no\s+longer\s+accepting\s+responses|applications?\s+(?:are\s+)?closed|"
                r"registration\s+closed|форма\s+більше\s+не\s+приймає\s+відповід",
                document.text, re.I,
            )
        ):
            raise LinkValidationError(f"application_closed: application link {index} is closed; not sent")
        if (not document.text.strip() or re.search(
            r"you need access|request access|access denied|file you have requested does not exist|"
            r"page not found|потрібен доступ|файл не існує",
            document.text, re.I,
        ) or (urlsplit(document.url).hostname or "").casefold() == "accounts.google.com"):
            raise LinkValidationError(f"document_unavailable: {role} link {index} is inaccessible; not sent")
    if not has_application:
        raise LinkValidationError("missing_application_link: no application link; not sent")


def _fetch_worker() -> None:
    request = json.load(sys.stdin)
    try:
        document = safe_fetch(request["url"], request["role"], **request["options"])
        result = asdict(document)
    except Exception as exc:
        result = {"type": type(exc).__name__, "error": str(exc)}
    print(json.dumps(result))


if __name__ == "__main__":
    _fetch_worker()
