import hashlib
import json
import unicodedata
from dataclasses import dataclass
from datetime import datetime

@dataclass(frozen=True)
class ExternalEvidence:
    official_erasmus: bool = False
    responsible_organization: str | None = None
    venue_country: str | None = None
    official_date_conflict: bool = False
    applications_closed: bool = False
    evidence_urls: tuple[str, ...] = ()
    authoritative: bool = False
    binding: str | None = None
    venue_conflict: bool = False
    unsafe_venue_ukraine: bool = False
    authority_unknown: bool = False
    presentation: dict | None = None

@dataclass(frozen=True)
class SourceRule:
    username: str
    ngo: str
    must: tuple[str, ...]
    any_of: tuple[str, ...]
    exclude: tuple[str, ...]
    categorization: str

@dataclass(frozen=True)
class Post:
    source: str
    message_id: str
    url: str
    text: str
    links: tuple[str, ...]
    posted_at: datetime | None
    evidence: ExternalEvidence | None = None


def evidence_binding(post: Post) -> str:
    """Bind derived claims to one immutable source observation/opportunity."""
    normalized_text = " ".join(unicodedata.normalize("NFKC", post.text).split())
    payload = json.dumps(
        {
            "source": post.source,
            "message_id": post.message_id,
            "post_url": post.url,
            "text": normalized_text,
            "links": sorted(post.links),
            "posted_at": post.posted_at.isoformat() if post.posted_at else None,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode()).hexdigest()

@dataclass(frozen=True)
class Decision:
    decision: str
    reason_codes: tuple[str, ...]
    matched: dict[str, tuple[str, ...]]
