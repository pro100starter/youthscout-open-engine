from datetime import datetime
import re
import requests
from bs4 import BeautifulSoup
from .models import Post

USER_AGENT = "YouthScoutEngine/0.1.0 (public Telegram preview; read-only)"
MAX_PREVIEW_BYTES = 2_000_000


def _validate_username(username):
    if not isinstance(username, str) or not re.fullmatch(r'[A-Za-z0-9_]{1,64}', username):
        raise ValueError('invalid Telegram username')

def parse_channel_html(username: str, html: str) -> list[Post]:
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for node in soup.select(".tgme_widget_message[data-post]"):
        # Telegram service events (for example, “channel pinned …”) quote a
        # message fragment but are not opportunity posts themselves. Classifying
        # them creates false rejects and duplicate audit cards.
        if "service_message" in (node.get("class") or []):
            continue
        data_post = node.get("data-post", "")
        if "/" not in data_post:
            continue
        source, mid = data_post.rsplit("/", 1)
        if source.casefold() != username.casefold() or not mid.isdecimal() or int(mid) < 1:
            continue
        text_node = node.select_one(".tgme_widget_message_text")
        text = text_node.get_text("\n", strip=True) if text_node else ""
        links = []
        for a in node.select("a[href]"):
            href = a.get("href")
            if href and href.startswith(("http://", "https://")) and href not in links:
                host = requests.utils.urlparse(href).netloc.casefold().removeprefix("www.")
                if host not in {"t.me", "telegram.me"}:
                    links.append(href)
        time_node = node.select_one("time[datetime]")
        posted_at = None
        if time_node:
            try: posted_at = datetime.fromisoformat(time_node["datetime"].replace("Z", "+00:00"))
            except ValueError: pass
        out.append(Post(source, mid, f"https://t.me/{source}/{mid}", text, tuple(links), posted_at))
    return out

MESSAGE_MISSING = "MISSING"
MESSAGE_EXISTS = "EXISTS"
MESSAGE_UNKNOWN = "UNKNOWN"


def classify_embed_html(html: str) -> str:
    """Classify Telegram's single-post embed page.

    Only Telegram's explicit error widget counts as proof that a message is
    gone; anything ambiguous stays UNKNOWN so the caller remains fail-closed.
    """
    soup = BeautifulSoup(html, "html.parser")
    if soup.select_one(".tgme_widget_message_error"):
        return MESSAGE_MISSING
    if soup.select_one(".tgme_widget_message[data-post]"):
        return MESSAGE_EXISTS
    return MESSAGE_UNKNOWN


def probe_message(username: str, message_id: int, timeout: int = 20) -> str:
    url = f"https://t.me/{username}/{int(message_id)}"
    try:
        response = requests.get(
            url,
            params={"embed": "1", "mode": "tme"},
            timeout=timeout,
            headers={"User-Agent": USER_AGENT},
        )
        response.raise_for_status()
    except requests.RequestException:
        return MESSAGE_UNKNOWN
    return classify_embed_html(response.text)


def scrape_channel(
    username: str, timeout: int = 20, *, before_message_id: str | None = None
) -> list[Post]:
    _validate_username(username)
    if before_message_id is not None and (not before_message_id.isdecimal() or int(before_message_id) < 1):
        raise ValueError('invalid before message identifier')
    url = f"https://t.me/s/{username}"
    params = {"before": before_message_id} if before_message_id is not None else None
    response = requests.get(url, params=params, timeout=min(max(timeout, 1), 30),
                            headers={"User-Agent": USER_AGENT}, stream=True, allow_redirects=False)
    try:
        response.raise_for_status()
        if response.status_code != 200:
            raise ValueError('public Telegram preview was redirected or unavailable')
        body = bytearray()
        for chunk in response.iter_content(chunk_size=65536):
            body.extend(chunk)
            if len(body) > MAX_PREVIEW_BYTES:
                raise ValueError('Telegram preview size limit exceeded')
        return parse_channel_html(username, bytes(body).decode('utf-8', errors='replace'))
    finally:
        response.close()
