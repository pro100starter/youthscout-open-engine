import hashlib
import re
import sqlite3
import unicodedata
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from .models import Post

TRACKING = {"fbclid", "gclid"}
APPLICATION_HOSTS = {
    "forms.gle", "form.jotform.com", "jotform.com", "tally.so",
    "airtable.com", "forms.office.com", "typeform.com",
}
APPLICATION_PATH_MARKERS = (
    "/forms/", "/apply", "/application", "/applications", "/call/",
    "/opportunity/", "/opportunities/", "/training/", "/project/",
)
GENERIC_PROGRAMME_HOSTS = {"erasmus-plus.ec.europa.eu"}


def is_generic_programme_url(url: str) -> bool:
    host = urlsplit(url).netloc.lower().removeprefix("www.")
    return host in GENERIC_PROGRAMME_HOSTS


def canonical_url(url: str) -> str:
    p = urlsplit(url)
    host = p.netloc.lower().removeprefix("www.")
    if host == "docs.google.com":
        form = re.match(r"^/forms/d/(e/)?([^/]+)", p.path, re.I)
        if form:
            prefix = "e/" if form.group(1) else ""
            return f"https://docs.google.com/forms/d/{prefix}{form.group(2)}"
    if host == "drive.google.com" and re.match(
        r"^/(?:drive/folders|file/d)/[^/]+", p.path, re.I
    ):
        return urlunsplit((p.scheme.lower(), host, p.path.rstrip("/"), "", ""))
    q = [(k, v) for k, v in parse_qsl(p.query) if not k.lower().startswith("utm_") and k.lower() not in TRACKING]
    return urlunsplit((p.scheme.lower(), host, p.path.rstrip("/"), urlencode(q), ""))

def dedup_worthy_url(url: str) -> bool:
    p = urlsplit(url)
    host = p.netloc.lower().removeprefix("www.")
    path = p.path.casefold()
    if is_generic_programme_url(url):
        return False
    shared_drive_item = host == "drive.google.com" and bool(
        re.match(r"^/(?:drive/folders|file/d)/[^/]+", p.path, re.I)
    )
    return shared_drive_item or host in APPLICATION_HOSTS or host.endswith(".typeform.com") or any(marker in path for marker in APPLICATION_PATH_MARKERS)

_PROJECT_NAME = re.compile(
    r"(?:молодіжн\w*\s+обмін\w*|тренінгов\w*\s+курс\w*|тренінг\w*|семінар\w*|"
    r"youth\s+exchange|training\s+course|про[єе]кт\w*)"
    r"(?:\s+erasmus\s*\+?)?[^\S\n]*\n?[^\S\n]*[«“\"]([^»”\"\n]{4,120})[»”\"]"
    r"|^[^\S\n]*[«“\"]([^»”\"\n]{4,120})[»”\"][^\S\n]*[-–—][^\S\n]*це\b",
    re.I | re.M,
)
# Country stems as Ukrainian posts write them (#Хорватія, «у Хорватії», …).
_COUNTRIES = (
    "австрі", "албані", "бельгі", "болгарі", "вірмені", "греці", "грузі", "данія", "данії",
    "естоні", "єгипт", "ірланді", "ісланді", "іспані", "італі", "йордані", "кіпр", "латві",
    "литв", "люксембург", "мальт", "марокко", "македоні", "молдов", "нідерланд", "німеччин",
    "норвегі", "польщ", "португалі", "румуні", "словаччин", "словені", "сербі", "туреччин",
    "туніс", "угорщин", "фінлянді", "франці", "хорваті", "чехі", "чорногорі", "швеці",
    "швейцарі", "азербайджан", "босні",
)


def project_key(text: str) -> str | None:
    """The same project told differently: its own name and its country.

    Two organisations recruiting for one project may use different forms and
    wording, and some posts carry no link at all. Only an explicitly named project counts
    («Тренінг «…»», «обмін «…»», «проєкт «…»», «"…" — це»), never the first
    quote (often the organisation), and only with a country.
    """
    normalized = unicodedata.normalize("NFKC", text)
    match = _PROJECT_NAME.search(normalized)
    if not match:
        return None
    name = re.sub(r"[^\w]+", " ", (match.group(1) or match.group(2)).casefold()).strip()
    if len(name.replace(" ", "")) < 8:
        return None
    lowered = normalized.casefold()
    found = [(lowered.find(stem), stem) for stem in _COUNTRIES if stem in lowered]
    if not found:
        return None
    country = min(found)[1]
    return hashlib.sha256(f"{name}|{country}".encode()).hexdigest()


def title_dates_key(text: str) -> str | None:
    first = next((line.strip() for line in text.splitlines() if line.strip()), text.strip())
    n = unicodedata.normalize("NFKC", first).casefold()
    n = re.sub(r"[‐‑‒–—−]", "-", n)
    n = re.sub(r"[^\w]+", " ", n).strip()
    dates = " ".join(re.findall(r"\b(?:\d{1,2}[./-]\d{1,2}(?:[./-]20\d{2})?|20\d{2}|jan\w*|feb\w*|mar\w*|apr\w*|may|jun\w*|jul\w*|aug\w*|sep\w*|oct\w*|nov\w*|dec\w*)\b", n))
    if not n or not dates: return None
    return hashlib.sha256((n + "|" + dates).encode()).hexdigest()

class Deduplicator:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.executescript("""CREATE TABLE IF NOT EXISTS posts(id INTEGER PRIMARY KEY, source TEXT, message_id TEXT, post_url TEXT, text TEXT, decision TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(source,message_id)); CREATE TABLE IF NOT EXISTS dedup_keys(kind TEXT, value TEXT, post_id INTEGER, UNIQUE(kind,value));""")
    def _db(self): return sqlite3.connect(self.path)
    def check_and_store(self, post: Post, decision: str) -> str | None:
        urls = [canonical_url(x) for x in post.links if dedup_worthy_url(x)]
        keys = [("url", x) for x in urls]
        td = title_dates_key(post.text)
        if td: keys.append(("title_dates", td))
        with self._db() as db:
            if db.execute("SELECT 1 FROM posts WHERE source=? AND message_id=?", (post.source, post.message_id)).fetchone(): return "DUPLICATE_SOURCE_MESSAGE"
            for kind, value in keys:
                if db.execute("SELECT 1 FROM dedup_keys WHERE kind=? AND value=?", (kind, value)).fetchone():
                    return "DUPLICATE_CANONICAL_URL" if kind == "url" else "DUPLICATE_TITLE_DATES"
            cur = db.execute("INSERT INTO posts(source,message_id,post_url,text,decision) VALUES(?,?,?,?,?)", (post.source,post.message_id,post.url,post.text,decision))
            db.executemany("INSERT INTO dedup_keys(kind,value,post_id) VALUES(?,?,?)", [(k,v,cur.lastrowid) for k,v in keys])
        return None
