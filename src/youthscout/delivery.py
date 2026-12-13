"""Reusable operator-approved delivery, independent of CLI or AI services."""
from .publisher import DefinitivePublicationError, validate_receipt
from .review import needs_review


def approve_review(reviews, repository, *, review_id: int, renderer, publish,
                   approved_by: str, explicit: bool = False, revalidate=None,
                   link_validator=None, review_hours: float = 24) -> dict:
    """Resolve a review number and deliver one explicitly approved current card.

    Revalidation runs with the caller's current date/policy, and may approve only
    ACCEPT or a still-manually-reviewable rejection. The review must have been
    shown for this exact observation inside ``review_hours``. Network/link/render
    callbacks run outside SQLite writes. Ambiguous sends remain publishing until
    operator recovery, never auto-retry.
    """
    if explicit is not True or not approved_by.strip():
        raise ValueError('explicit operator approval is required')
    if revalidate is None:
        raise ValueError('current policy revalidation is required')
    if reviews.path.resolve() != repository.path.resolve():
        raise ValueError('review and publication repositories must share a database')
    observation_id = reviews.observation_id(review_id)
    observation = repository.get_observation(observation_id)
    if not repository.manual_review_open(observation_id, hours=review_hours):
        raise ValueError('manual review approval window has expired')
    payload = renderer(observation).strip()
    if link_validator is not None:
        link_validator(payload)
    with repository.dispatch_lock():
        current = repository.get_observation(observation_id)
        decision = revalidate(current)
        if not (decision is True or getattr(decision, 'decision', None) == 'ACCEPT'
                or needs_review(getattr(decision, 'decision', None),
                                getattr(decision, 'reason_codes', ()), current.text)
                   and set(getattr(decision, 'reason_codes', ())) <= set(current.reason_codes)):
            raise ValueError('current policy does not permit manual publication')
        outbox_id, token = repository.reserve_manual_publication(
            observation_id, payload, approved_by=approved_by, explicit=True)
        if repository.hold_expired(observation_id):
            repository.mark_failed(outbox_id, token, 'short_card_expired')
            raise ValueError('short card hold expired')
        try:
            receipt = publish(payload, reply_to_message_id=None)
        except DefinitivePublicationError as exc:
            repository.mark_failed(outbox_id, token, str(exc))
            raise
        validate_receipt(receipt, repository.main_target)
        repository.mark_published(outbox_id, token, receipt['chat_id'], receipt['message_id'])
    return {'review_id': review_id, 'observation_id': observation_id,
            'outbox_id': outbox_id, 'message_id': receipt['message_id']}
