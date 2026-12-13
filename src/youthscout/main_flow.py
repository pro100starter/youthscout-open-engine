from collections.abc import Callable
from dataclasses import dataclass

from .publisher import (
    DefinitivePublicationError,
    UncertainPublicationError,
)
from .storage import PublicationRepository
from .quality_gate import QualityBlocked


@dataclass(frozen=True)
class ShortCardHold:
    """Hold a short card from Main once per project; publish only on the operator's answer.

    is_short: payload -> bool. notify: called once with the claimed item when
    the hold starts (an Audit message); its failure never sends to Main.
    """
    hours: float
    is_short: Callable[[str], bool]
    notify: Callable | None = None


def deliver_main_opportunities(
    repository: PublicationRepository,
    *,
    renderer: Callable,
    publish: Callable,
    worker_id: str,
    enqueue_limit: int,
    send_limit: int,
    max_total_messages: int | None,
    quality_guard: Callable | None = None,
    link_validator: Callable[[str], None] | None = None,
    short_card_hold: ShortCardHold | None = None,
    revalidate: Callable | None = None,
) -> list[dict]:
    if (
        enqueue_limit < 1
        or send_limit < 1
        or (max_total_messages is not None and max_total_messages < 1)
    ):
        raise ValueError("main delivery limits must be positive")

    repository.enqueue_eligible(
        renderer, limit=enqueue_limit, require_audit=True
    )

    deliveries = []
    while len(deliveries) < send_limit:
        claimed = repository.claim_next(
            worker_id,
            max_total_messages=max_total_messages,
            require_audit=True,
        )
        if claimed is None:
            break
        if repository.hold_expired(claimed.observation_id):
            repository.mark_failed(claimed.id, claimed.claim_token, 'short_card_expired')
            continue
        if short_card_hold is not None:
            if repository.card_enrichment(claimed.observation_id):
                # The description was added after enqueue: send the new card.
                payload = renderer(repository.get_observation(claimed.observation_id)).strip()
                if payload != claimed.payload_text:
                    fresh = repository.refresh_claimed_payload(claimed.id, claimed.claim_token, payload)
                    if fresh is None:
                        repository.mark_failed(claimed.id, claimed.claim_token, "SUPERSEDED_ENRICHMENT")
                        continue
                    claimed = fresh
            elif claimed.kind == "initial" and short_card_hold.is_short(claimed.payload_text):
                state = repository.hold_short_card(claimed.observation_id, hours=short_card_hold.hours)
                if state == "expired":
                    # the operator, 2026-12-06: no answer in 24h, the card is not published.
                    repository.mark_failed(claimed.id, claimed.claim_token,
                                           "short_card_expired: no answer in the review channel")
                    continue
                if state != "approved":
                    repository.release_claim(claimed.id, claimed.claim_token)
                    if state == "new" and short_card_hold.notify is not None:
                        try:
                            short_card_hold.notify(claimed)
                            repository.mark_hold_notified(claimed.observation_id)
                        except Exception:
                            pass  # the hold still expires; nothing went to Main
                    continue
        if quality_guard is not None:
            try:
                approved=quality_guard(claimed)
            except QualityBlocked as exc:
                repository.mark_failed(claimed.id,claimed.claim_token,f"quality_hold: {exc}")
                continue
            fresh=repository.refresh_claimed_payload(claimed.id,claimed.claim_token,approved)
            if fresh is None:
                repository.mark_failed(claimed.id,claimed.claim_token,"SUPERSEDED_QUALITY_REVIEW")
                continue
            claimed=fresh
        if link_validator is not None:
            try:
                link_validator(claimed.payload_text)
            except Exception as exc:
                # Validation happens before dispatch: even a timeout is certainly
                # not sent, but says nothing definitive about applications closing.
                repository.mark_failed(claimed.id, claimed.claim_token, f"link_validation: {exc}")
                raise
        with repository.dispatch_lock():
            fresh = repository.refresh_claimed_payload(claimed.id, claimed.claim_token, claimed.payload_text)
            if fresh is None or repository.hold_expired(claimed.observation_id):
                repository.mark_failed(claimed.id, claimed.claim_token, 'SUPERSEDED_BEFORE_DISPATCH')
                continue
            # The caller supplies its current policy/clock; stored ACCEPT is not
            # a perpetual authorization. Classification must be local and pure.
            if revalidate is None:
                repository.mark_failed(claimed.id, claimed.claim_token, 'REVALIDATION_REQUIRED')
                continue
            try:
                decision = revalidate(repository.get_observation(claimed.observation_id))
            except Exception:
                repository.mark_failed(claimed.id, claimed.claim_token, 'REVALIDATION_ERROR')
                raise
            if not (decision is True or getattr(decision, 'decision', None) == 'ACCEPT'):
                repository.mark_failed(claimed.id, claimed.claim_token, 'REVALIDATION_REJECTED')
                continue
            if repository.hold_expired(claimed.observation_id):
                repository.mark_failed(claimed.id, claimed.claim_token, 'short_card_expired')
                continue
            reply_to = repository.reply_message_id(claimed)
            try:
                receipt = publish(claimed.payload_text, reply_to_message_id=reply_to)
            except DefinitivePublicationError as exc:
                repository.mark_failed(claimed.id, claimed.claim_token, str(exc))
                raise
            except UncertainPublicationError:
                raise
            message_id = receipt.get('message_id') if isinstance(receipt, dict) else None
            chat_id = receipt.get('chat_id') if isinstance(receipt, dict) else None
            if (chat_id != claimed.target_chat_id or not isinstance(message_id, int)
                    or isinstance(message_id, bool) or message_id < 1
                    or (reply_to is not None and message_id != reply_to)):
                raise UncertainPublicationError('unexpected publication receipt; outcome is uncertain')
            repository.mark_published(claimed.id, claimed.claim_token, chat_id, message_id)
        deliveries.append({'outbox_id': claimed.id, 'kind': claimed.kind, 'message_id': message_id})
    return deliveries
