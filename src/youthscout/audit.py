import html

from .models import Post

MAX_AUDIT_CARD_LENGTH = 3900
AUDIT_TARGET = "audit"

_REASON_TEXT = {
    "MATCHED_MUST_AND_TYPE": "Підтверджено Erasmus+ та допустимий тип програми.",
    "MISSING_ERASMUS_EVIDENCE": "Не підтверджено обов’язкову ознаку Erasmus+.",
    "MISSING_DIRECT_SOURCE": "Не знайдено прямого посилання для перевірки.",
    "SOURCE_EXCLUDE": "Пост містить тип, виключений правилами цього каналу.",
    "PRIMARY_OUT_OF_SCOPE": "Основний тип поста поза межами Youth Exchange / Training Course.",
    "OUT_OF_SCOPE": "Не підтверджено допустимий тип програми.",
    "DEADLINE_EXPIRED": "Дедлайн минув.",
    "PROGRAM_ENDED": "Програма вже завершилась.",
    "PROGRAM_STARTED": "Програма вже розпочалась.",
    "APPLICATION_CLOSED": "Реєстрацію закрито.",
    "APPLICATION_CLOSED_OFFICIAL": "Офіційне джерело підтвердило, що реєстрацію закрито.",
    "CONTRADICTORY_DATES": "Дати суперечливі — потрібна ручна перевірка.",
    "MISSING_VENUE": "Не визначено місце проведення — потрібна ручна перевірка.",
    "FULLY_ONLINE": "Подія повністю онлайн.",
    "VENUE_IN_UKRAINE": "Місце проведення в Україні; пост не відповідає політиці.",
    "VENUE_CONFLICT": "Джерела суперечать одне одному щодо місця проведення.",
    "UNKNOWN_EVIDENCE_AUTHORITY": "Зовнішнє джерело не має підтвердженої authority.",
    "UNBOUND_EXTERNAL_EVIDENCE": "Зовнішні дані не прив’язані до цього exact source post.",
    "STALE_UNDATED_POST": "Пост без актуальних дат застарів.",
    "MIXED_DIGEST": "Це змішаний дайджест, а не одна можливість.",
    "NOT_OPEN_CALL": "Це не відкритий набір.",
    "CROSS_SOURCE_CONFIRMATION_REQUIRED": "Потрібне підтвердження між джерелами.",
    "OFFICIAL_DATE_CONFLICT": "Офіційне джерело суперечить датам у пості.",
}


# Rejected only for reasons a person can settle: shown as ⚠️ in the
# filter channel and sent to the review channel (the operator, 2026-12-06).
MANUAL_REVIEW_REASONS = frozenset({
    'MISSING_VENUE', 'MISSING_ERASMUS_EVIDENCE', 'MISSING_DIRECT_SOURCE',
    'CONTRADICTORY_DATES', 'VENUE_CONFLICT', 'UNKNOWN_EVIDENCE_AUTHORITY',
    'UNBOUND_EXTERNAL_EVIDENCE', 'CROSS_SOURCE_CONFIRMATION_REQUIRED',
    'OFFICIAL_DATE_CONFLICT',
})


def needs_manual_review(decision: str, reason_codes) -> bool:
    return (decision in {'REJECT', 'REVIEW'} and bool(reason_codes)
            and all(code in MANUAL_REVIEW_REASONS for code in reason_codes))


def manual_publication_block(stored_decision: str, stored_reasons, decision: str, reasons) -> str | None:
    """Why an approved ⚠️ post must still not go to Main, or None.

    the operator approves only the ⚠️ reasons he saw. The post is classified again
    right before publishing: any other reason (deadline passed, form closed,
    online only, …) still stops it.
    """
    if not needs_manual_review(stored_decision, stored_reasons):
        return "not a ⚠️ manual-review post"
    if decision == "ACCEPT":
        return None
    # Only the reasons the operator saw are forgiven (post 1231 moved from «no
    # venue» to «contradictory dates»: that is a new question for him).
    new = [code for code in reasons if code not in set(stored_reasons)]
    if new:
        return "new filter reasons: " + ", ".join(new)
    return None


def manual_review_notice(observation_id: int, post: Post, reason_codes, card: str | None = None) -> str:
    """Review-channel message for a ⚠️ post: reasons, then the card (or the post text)."""
    lines = [
        f"⚠️ <b>Потребує ручної перевірки №{observation_id}</b> · "
        f"@{html.escape(post.source)} #{html.escape(post.message_id)}",
        "Причини:",
        *[f"• {html.escape(_REASON_TEXT.get(code, code))}" for code in reason_codes],
        f"Явно схвали картку №{observation_id} протягом 24 год. Без відповіді пост не вийде.",
        "",
    ]
    prefix = "\n".join(lines) + "\n"
    if card and len(prefix) + len(card) <= MAX_AUDIT_CARD_LENGTH:
        return prefix + card
    return prefix + _bounded_html_text(post.text, MAX_AUDIT_CARD_LENGTH - len(prefix))


def _bounded_html_text(text: str, budget: int) -> str:
    if budget <= 0:
        return ""
    escaped: list[str] = []
    used = 0
    stripped = text.strip()
    truncated = False
    for character in stripped:
        encoded = html.escape(character)
        if used + len(encoded) > budget:
            truncated = True
            break
        escaped.append(encoded)
        used += len(encoded)
    if truncated and budget > 0:
        while escaped and used + 1 > budget:
            used -= len(escaped.pop())
        if used + 1 <= budget:
            escaped.append("…")
    return "".join(escaped).rstrip()


def render_audit_card(
    post: Post,
    *,
    event: str,
    decision: str,
    reason_codes: tuple[str, ...],
    opportunity_status: str | None = None,
    canonical_main_message_id: int | None = None,
) -> str:
    if event not in {"NEW", "UPDATE"}:
        raise ValueError("unsupported audit event")
    if decision not in {"ACCEPT", "REJECT"}:
        raise ValueError("unsupported audit decision")
    if opportunity_status not in {None, "NEW", "UPDATE", "DUPLICATE"}:
        raise ValueError("unsupported opportunity status")
    decision_text = {
        "ACCEPT": "пройшов",
        "REJECT": "не пройшов",
    }[decision]
    identity_icon = {
        None: "",
        "NEW": "🆕",
        "UPDATE": "✏️",
        "DUPLICATE": "🔁",
    }[opportunity_status]
    manual_review = decision == 'REJECT' and needs_manual_review(decision, reason_codes)
    decision_icon = '⚠️' if manual_review else {"ACCEPT": "✅", "REJECT": "❌"}[decision]
    visual_status = " ".join(icon for icon in (identity_icon, decision_icon) if icon)
    header = (
        f"<b>{visual_status} {html.escape(decision)} · @{html.escape(post.source)} · "
        f"#{html.escape(post.message_id)}</b>"
    )
    lines = [
        header,
        f"Event: {event}",
        "",
        f"Рішення фільтра: {decision_text}",
        "Причини фільтра:",
    ]
    for code in reason_codes:
        explanation = _REASON_TEXT.get(
            code, "Невідомий код політики; потрібна ручна перевірка."
        )
        lines.append(f"• [{html.escape(code)}] {html.escape(explanation)}")
    if opportunity_status == "DUPLICATE":
        status = "Статус у Main: 🔁 ДУБЛЬ"
        if canonical_main_message_id is not None:
            status += f' — можливість уже представлена: картка #{canonical_main_message_id}'
        lines.extend(("", status))
    elif opportunity_status == "UPDATE":
        lines.extend(("", "Статус у Main: ✏️ ОНОВЛЕННЯ наявної можливості"))
    elif opportunity_status == "NEW":
        lines.extend(("", "Статус у Main: 🆕 НОВА МОЖЛИВІСТЬ"))
    lines.extend(("", "Дані джерела:"))
    prefix = "\n".join(lines) + "\n"
    if len(prefix) > MAX_AUDIT_CARD_LENGTH:
        raise ValueError("audit metadata exceeds Telegram payload limit")
    source_text = _bounded_html_text(
        post.text, MAX_AUDIT_CARD_LENGTH - len(prefix)
    )
    return prefix + source_text
