"""Explicit, destination-scoped Telegram adapter. Importing never sends anything.

Callers must supply credentials and numeric destinations; symbolic outbox targets
are useful for offline workflows but deliberately cannot reach Telegram.
"""
import re
import requests

MAIN_TARGET = 'main'
REVIEW_TARGET = 'review'
MAX_MESSAGE_LENGTH = 3900


class DefinitivePublicationError(RuntimeError):
    """The provider explicitly rejected the request: definitely not sent."""


class UncertainPublicationError(RuntimeError):
    """Acceptance is unknown. Keep the durable claim quarantined, never retry."""


def validate_receipt(receipt, target: str, *, message_id: int | None = None):
    if not isinstance(receipt, dict):
        raise UncertainPublicationError('missing publication receipt')
    received = receipt.get('message_id')
    if (receipt.get('chat_id') != target or not isinstance(received, int)
            or isinstance(received, bool) or received < 1
            or (message_id is not None and received != message_id)):
        raise UncertainPublicationError('publication receipt mismatch')
    return receipt


def publish(text: str, *, reply_to_message_id: int | None = None,
            explicit: bool = False, target: str | None = None,
            token: str | None = None) -> dict:
    if explicit is not True:
        raise RuntimeError('publication requires explicit authorization')
    if not isinstance(target, str) or not re.fullmatch(r'-?[1-9][0-9]*', target):
        raise ValueError('publication requires an exact numeric destination ID')
    if not isinstance(token, str) or not token.strip():
        raise RuntimeError('an explicit bot token is required')
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_MESSAGE_LENGTH:
        raise ValueError('publication payload length is invalid')
    if reply_to_message_id is not None and (not isinstance(reply_to_message_id, int)
            or isinstance(reply_to_message_id, bool) or reply_to_message_id < 1):
        raise ValueError('message ID must be a positive integer')
    payload = {'chat_id': target, 'text': text, 'parse_mode': 'HTML',
               'disable_web_page_preview': True}
    method = 'sendMessage'
    if reply_to_message_id is not None:
        method = 'editMessageText'
        payload['message_id'] = reply_to_message_id
    try:
        response = requests.post(f'https://api.telegram.org/bot{token}/{method}',
                                 json=payload, timeout=20)
    except requests.RequestException:
        raise UncertainPublicationError('publication transport failed; outcome uncertain') from None
    if response.status_code >= 500:
        raise UncertainPublicationError('provider server failed; outcome uncertain')
    try:
        data = response.json()
    except ValueError:
        raise UncertainPublicationError('invalid publication receipt') from None
    # Only an explicit provider rejection establishes that nothing was sent.
    if isinstance(data, dict) and data.get('ok') is False:
        raise DefinitivePublicationError('provider explicitly rejected publication')
    if response.status_code >= 400 or not isinstance(data, dict) or data.get('ok') is not True:
        raise UncertainPublicationError('unrecognized provider response')
    result = data.get('result')
    if not isinstance(result, dict):
        raise UncertainPublicationError('missing provider result')
    chat = result.get('chat')
    chat_id = chat.get('id') if isinstance(chat, dict) else None
    receipt = {'ok': True, 'chat_id': str(chat_id), 'message_id': result.get('message_id')}
    return validate_receipt(receipt, target, message_id=reply_to_message_id)


def publish_review(text: str, *, explicit: bool = False, target: str | None = None,
                   token: str | None = None) -> dict:
    return publish(text, explicit=explicit, target=target, token=token)


def publish_audit(text: str, *, explicit: bool = False, target: str | None = None,
                  token: str | None = None) -> dict:
    return publish(text, explicit=explicit, target=target, token=token)


def short_card_notice(observation_id: int, card: str, hours: int) -> str:
    return (f'⏸ <b>Коротка картка №{observation_id}</b> чекає відповіді {hours} год.\n'
            f'Доповни або явно схвали картку №{observation_id}. '
            f'Без відповіді картка не вийде.\n\n{card}')
