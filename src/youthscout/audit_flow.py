from collections.abc import Callable
from dataclasses import dataclass

from .audit import render_audit_card
from .cursor import _message_number
from .models import Decision, Post
from .storage import PublicationRepository
from .publisher import DefinitivePublicationError, validate_receipt


@dataclass(frozen=True)
class CaptureResult:
    posts: tuple[Post, ...]
    revision_candidates: tuple[Post, ...]
    reached_cursor: bool
    pages_fetched: int


def collect_unseen_pages(
    source: str,
    cursor_message_id: str,
    *,
    fetch_page: Callable[[str, str | None], list[Post]],
    max_pages: int = 100,
) -> CaptureResult:
    cursor = _message_number(cursor_message_id)
    before: str | None = None
    seen_page_boundaries: set[int] = set()
    unseen: dict[int, Post] = {}
    revision_candidates: dict[int, Post] = {}

    for page_number in range(1, max_pages + 1):
        page = fetch_page(source, before)
        if not page:
            return CaptureResult(
                tuple(unseen[item] for item in sorted(unseen)),
                tuple(revision_candidates[item] for item in sorted(revision_candidates)),
                False,
                page_number,
            )

        numbered = [(_message_number(post.message_id), post) for post in page]
        oldest = min(message_id for message_id, _ in numbered)
        if oldest in seen_page_boundaries:
            raise RuntimeError(f"pagination repeated boundary for {source}: {oldest}")
        seen_page_boundaries.add(oldest)

        found_cursor = any(message_id == cursor for message_id, _ in numbered)
        found_immediate_predecessor = any(
            message_id == cursor - 1 for message_id, _ in numbered
        )
        found_immediate_successor = any(
            message_id == cursor + 1 for message_id, _ in numbered
        )
        crossed_cursor = any(message_id < cursor for message_id, _ in numbered)
        for message_id, post in numbered:
            if message_id > cursor:
                unseen.setdefault(message_id, post)
            else:
                revision_candidates.setdefault(message_id, post)
        if found_cursor or crossed_cursor:
            return CaptureResult(
                tuple(unseen[item] for item in sorted(unseen)),
                tuple(revision_candidates[item] for item in sorted(revision_candidates)),
                found_cursor or (
                    found_immediate_predecessor and found_immediate_successor
                ),
                page_number,
            )
        before = str(oldest)

    raise RuntimeError(f"pagination limit reached before cursor for {source}")


class CursorGapError(RuntimeError):
    def __init__(self, message: str, *, details: dict | None = None):
        super().__init__(message)
        self.details = dict(details or {})


@dataclass(frozen=True)
class AuditCycleReport:
    source: str
    captured: int
    enqueued: int
    pending_after: int
    pages_fetched: int
    gap_verified_missing: tuple[int, ...] = ()


MAX_GAP_PROBES = 30


def verify_deleted_cursor_window(
    source: str,
    cursor_message_id: str,
    capture: CaptureResult,
    probe_message: Callable[[str, int], str] | None,
    *,
    max_probes: int = MAX_GAP_PROBES,
) -> tuple[int, ...] | None:
    """Prove that every message from the cursor up to the first observed newer
    post was deleted at the source.

    Returns the verified-missing ids, or None when proof is incomplete. The
    window must be bounded on the old side (pagination crossed below the
    cursor) and every id in it must be explicitly reported missing by
    Telegram. Any existing, unknown or unprobed id keeps the gap open.
    """
    if probe_message is None or not capture.revision_candidates:
        return None
    cursor = _message_number(cursor_message_id)
    newer = [_message_number(post.message_id) for post in capture.posts]
    upper = min(newer) - 1 if newer else cursor
    window = list(range(cursor, upper + 1))
    if not window or len(window) > max_probes:
        return None
    for message_id in window:
        if probe_message(source, message_id) != "MISSING":
            return None
    return tuple(window)


def _two_state_decision(decision: Decision) -> Decision:
    if decision.decision == "REVIEW":
        return Decision("REJECT", decision.reason_codes, decision.matched)
    if decision.decision not in {"ACCEPT", "REJECT"}:
        raise ValueError(f"unsupported audit decision: {decision.decision}")
    return decision


def run_audit_source_cycle(
    *,
    source: str,
    repository: PublicationRepository,
    fetch_page: Callable[[str, str | None], list[Post]],
    classify: Callable[[Post], Decision],
    cycle_id: str,
    limit: int = 4,
    presentation_enricher: Callable[[Post], Post] | None = None,
    probe_message: Callable[[str, int], str] | None = None,
) -> AuditCycleReport:
    cursor = repository.source_cursor(source)
    if cursor is None:
        raise CursorGapError(f"source cursor is not bootstrapped: {source}")
    capture = collect_unseen_pages(
        source, cursor, fetch_page=fetch_page
    )
    verified_missing: tuple[int, ...] = ()
    if not capture.reached_cursor:
        verified_missing = (
            verify_deleted_cursor_window(source, cursor, capture, probe_message)
            or ()
        )
    if not capture.reached_cursor and not verified_missing:
        # Observations are diagnostic only: sparse public previews cannot prove
        # coverage. Do not capture, advance, classify, or requeue this range.
        raise CursorGapError(
            f"GAP: cursor {cursor} was not reached for {source}",
            details={
                "source": source,
                "cursor_message_id": cursor,
                "pages_fetched": capture.pages_fetched,
                "observed_newer_count": len(capture.posts),
                "observed_newer_min": capture.posts[0].message_id if capture.posts else None,
                "observed_newer_max": capture.posts[-1].message_id if capture.posts else None,
                "observed_older_max": (
                    capture.revision_candidates[-1].message_id
                    if capture.revision_candidates else None
                ),
                "recovery_required": "verified_history_backfill",
            },
        )
    captured = repository.capture_source_posts(
        source, list(capture.posts + capture.revision_candidates)
    )

    enqueued = 0
    for post in repository.pending_source_posts(source, limit=limit):
        decision = _two_state_decision(classify(post))
        if decision.decision == "ACCEPT" and presentation_enricher is not None:
            post = presentation_enricher(post)
        observation = repository.observe(
            post, decision.decision, decision.reason_codes
        )
        event = repository.audit_event(observation.id)
        opportunity_context = repository.audit_opportunity_context(observation.id)
        payload = render_audit_card(
            post,
            event=event,
            decision=decision.decision,
            reason_codes=decision.reason_codes,
            opportunity_status=opportunity_context.status,
            canonical_main_message_id=opportunity_context.canonical_main_message_id,
        )
        repository.enqueue_audit(
            observation.id, payload_text=payload, cycle_id=cycle_id
        )
        enqueued += 1

    pending_after = len(repository.pending_source_posts(source, limit=1_000_000))
    return AuditCycleReport(
        source=source,
        captured=captured,
        enqueued=enqueued,
        pending_after=pending_after,
        pages_fetched=capture.pages_fetched,
        gap_verified_missing=verified_missing,
    )


def deliver_audit_outbox(
    repository: PublicationRepository,
    *,
    worker_id: str,
    publish: Callable[[str], dict],
    limit: int,
    after_publish: Callable | None = None,
) -> list[dict]:
    """after_publish(item) runs once per delivered audit card (the ⚠️ notice
    to the review channel); its failure never undoes the audit delivery."""
    if limit < 1:
        return []
    delivered: list[dict] = []
    while len(delivered) < limit:
        claimed = repository.claim_next_audit(worker_id)
        if claimed is None:
            break
        try:
            receipt = publish(claimed.payload_text)
        except DefinitivePublicationError as exc:
            repository.mark_audit_failed(claimed.id, claimed.claim_token, str(exc))
            raise
        validate_receipt(receipt, claimed.target_chat_id)
        message_id, chat_id = receipt['message_id'], receipt['chat_id']
        published = repository.mark_audit_published(
            claimed.id,
            claimed.claim_token,
            str(chat_id),
            message_id,
        )
        delivered.append(
            {"outbox_id": published.id, "message_id": published.telegram_message_id}
        )
        if after_publish is not None:
            try:
                after_publish(published)
            except Exception:
                pass  # best effort: the filter channel already has the post
    return delivered
