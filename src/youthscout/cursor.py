from collections.abc import Iterable

from .models import Post


def _message_number(message_id: str) -> int:
    if not isinstance(message_id, str) or not message_id.isdecimal() or int(message_id) < 1:
        raise ValueError("Telegram message_id must be a positive decimal string")
    return int(message_id)


def unseen_after_cursor(
    posts: Iterable[Post], *, cursor_message_id: str | None, limit: int
) -> list[Post]:
    """Return the oldest bounded set of unseen source messages after a durable cursor."""
    if limit < 1:
        return []
    cursor = _message_number(cursor_message_id) if cursor_message_id is not None else 0
    by_message_id: dict[int, Post] = {}
    for post in posts:
        message_number = _message_number(post.message_id)
        if message_number > cursor:
            by_message_id.setdefault(message_number, post)
    return [by_message_id[message_id] for message_id in sorted(by_message_id)[:limit]]
