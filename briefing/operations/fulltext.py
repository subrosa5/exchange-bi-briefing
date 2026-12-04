"""Индексация доступного полного текста, в том числе приложений к актам."""

import json
import re
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, urlopen
from .sources import classify, utcnow

HOSTS = (
    "pravo.gov.ru",
    "cbr.ru",
    "minjust.gov.ru",
    "europa.eu",
    "federalregister.gov",
    "govinfo.gov",
    "ofac.treasury.gov",
)


class Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.hidden += 1

    def handle_endtag(self, tag):
        if tag in {"script", "style"} and self.hidden:
            self.hidden -= 1

    def handle_data(self, text):
        if not self.hidden:
            self.parts.append(text)


def content_url(source, doc):
    url = doc.get("full_url") or doc["url"]
    parts = urlsplit(url)
    if source.startswith("eu_"):
        code = parse_qs(parts.query).get("uri", [""])[0]
        if code.startswith("CELEX:"):
            return "https://eur-lex.europa.eu/legal-content/EN/TXT/HTML/?" + urlencode(
                {"uri": code}
            )
    if source == "us_law" and re.fullmatch(r"PLAW-\d+(?:publ|priv)\d+", doc["key"]):
        key = doc["key"]
        return f"https://www.govinfo.gov/content/pkg/{key}/html/{key}.htm"
    if source.startswith("pravo_") or source in {"ru_pres", "ru_gov", "ru_portal"}:
        match = re.search(r"(?<!\d)\d{16}(?!\d)", url)
        if match:
            return "https://publication.pravo.gov.ru/file/pdf?eoNumber=" + match.group()
    return url


def official(url):
    p = urlsplit(url)
    return p.scheme == "https" and any(
        p.hostname == h or (p.hostname or "").endswith("." + h) for h in HOSTS
    )


def download_text(url):
    if not official(url):
        raise ValueError("Нет ссылки HTTPS на официальный документ")
    request = Request(
        url, headers={"User-Agent": "ExchangeBIBriefing/1.0 offline compliance index"}
    )
    with urlopen(request, timeout=10) as response:
        if not official(response.geturl()):
            raise ValueError("Переход за пределы официального источника")
        data = response.read(12_000_001)
        encoding = response.headers.get_content_charset() or "utf-8"
    if len(data) > 12_000_000:
        raise ValueError("Документ превышает размер для автоматической обработки")
    if data.startswith(b"%PDF"):
        if not shutil.which("pdftotext"):
            raise ValueError("Для индексации PDF нужен pdftotext (Poppler)")
        proc = subprocess.run(
            ["pdftotext", "-enc", "UTF-8", "-", "-"],
            input=data,
            capture_output=True,
            timeout=18,
            check=True,
        )
        text = proc.stdout.decode("utf-8")
    else:
        html = data.decode(encoding, errors="replace")
        parser = Text()
        parser.feed(html)
        text = " ".join(parser.parts)
    text = " ".join(text.split())
    if len(text) < 300 or any(
        x in text[:600].lower()
        for x in (
            "captcha",
            "checking your browser",
            "access denied",
            "enable javascript and cookies",
            "robot verification",
            "just a moment",
        )
    ):
        raise ValueError("Нет извлекаемого полного текста; требуется сверка оригинала")
    return text


def enrich(db, budget, reader=download_text):
    from concurrent.futures import ThreadPoolExecutor

    now = utcnow()
    pending = db.execute(
        """SELECT v.* FROM versions v JOIN docs d ON v.source=d.source AND v.key=d.key AND v.digest=d.digest
        LEFT JOIN texts t ON t.version=v.id WHERE (t.version IS NULL OR (t.error IS NOT NULL AND t.retry<=?))
        AND v.id=(SELECT x.id FROM versions x WHERE x.source=v.source AND x.key=v.key ORDER BY x.seen DESC,x.id DESC LIMIT 1)
        ORDER BY v.bootstrap ASC, (v.tags!='[]') DESC, json_extract(v.body,'$.published') DESC, v.id DESC LIMIT ?""",
        (now, budget),
    ).fetchall()

    def read(row):
        try:
            return reader(content_url(row["source"], json.loads(row["body"]))), None
        except Exception as error:
            return "", str(error)[:300]

    if not pending:
        return
    with ThreadPoolExecutor(max_workers=3) as pool:
        for row, (text, error) in zip(pending, pool.map(read, pending)):
            with db:
                stamp = utcnow()
                db.execute(
                    "INSERT OR REPLACE INTO texts VALUES(?,?,?,?,?)",
                    (
                        row["id"],
                        text,
                        error,
                        stamp,
                        (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat(),
                    ),
                )
                if not error:
                    old = json.loads(row["tags"])
                    tags = list(dict.fromkeys(old + classify("", text)))
                    if tags:
                        level = "Высокий" if "организация" in tags else "Проверить"
                        db.execute(
                            """INSERT INTO alerts(version,level,found) VALUES(?,?,?)
                            ON CONFLICT(version) DO UPDATE SET level=excluded.level,
                            ack=CASE WHEN alerts.level!=excluded.level THEN NULL ELSE alerts.ack END,
                            delivered=CASE WHEN alerts.level!=excluded.level THEN NULL ELSE alerts.delivered END,
                            found=CASE WHEN alerts.level!=excluded.level THEN excluded.found ELSE alerts.found END""",
                            (row["id"], level, stamp),
                        )
