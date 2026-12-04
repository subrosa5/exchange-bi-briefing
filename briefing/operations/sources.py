"""Публичные интерфейсы источников. Время получения и время источника различаются."""

import json
import math
import re
import shutil
import subprocess
from urllib.error import URLError
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from zoneinfo import ZoneInfo
from urllib.parse import urlparse
from urllib.request import Request, urlopen


@dataclass(frozen=True)
class Source:
    id: str
    region: str
    name: str
    url: str
    kind: str = "rss"


SOURCES = [
    *[
        Source(
            "pravo_" + code,
            "РФ",
            "Официальное опубликование · " + name + " · RSS HTTP",
            f"http://publication.pravo.gov.ru/api/rss?block={code}&pageSize=200",
        )
        for code, name in [
            ("president", "законы и акты президента"),
            ("government", "правительство"),
            ("federal_authorities", "федеральные ведомства"),
            ("assembly", "Федеральное Собрание"),
            ("court", "Конституционный суд"),
            ("subjects", "субъекты РФ"),
            ("international", "международные договоры"),
            ("un_securitycouncil", "Совет Безопасности ООН"),
        ]
    ],
    Source(
        "ru_minjust",
        "РФ",
        "Минюст · документы",
        "https://minjust.gov.ru/ru/subscription/rss/docs/",
    ),
    Source(
        "ru_cbr", "РФ", "Нормативные акты Банка России", "https://www.cbr.ru/rss/navr"
    ),
    Source(
        "eu_l",
        "ЕС",
        "Официальный журнал ЕС · законодательная серия L",
        "https://eur-lex.europa.eu/EN/display-feed.rss?rssId=222",
    ),
    Source(
        "eu_c",
        "ЕС",
        "Официальный журнал ЕС · серия C",
        "https://eur-lex.europa.eu/EN/display-feed.rss?rssId=166",
    ),
    Source(
        "us_law",
        "США",
        "GovInfo · Public and Private Laws",
        "https://www.govinfo.gov/rss/plaw.xml",
    ),
    Source(
        "us_fr",
        "США",
        "Federal Register · правила, проекты и уведомления",
        "https://www.federalregister.gov/api/v1/documents.json?order=newest&per_page=1000",
        "fr",
    ),
    Source(
        "us_inspection",
        "США",
        "Federal Register · предварительное ознакомление",
        "https://www.federalregister.gov/api/v1/public-inspection-documents/current.json",
        "inspection",
    ),
    Source(
        "us_ofac",
        "США",
        "OFAC · официальные сообщения о санкциях",
        "https://ofac.treasury.gov/recent-actions",
        "ofac",
    ),
    Source(
        "nbrb_fx",
        "Рынок",
        "НБРБ · расчёт USD/RUB через BYN",
        "https://api.nbrb.by/exrates/rates?periodicity=0",
        "nbrb",
    ),
    Source(
        "kraken",
        "Рынок",
        "Kraken · USDT/USD",
        "https://api.kraken.com/0/public/Ticker?pair=USDTUSD",
        "kraken",
    ),
    Source(
        "coinbase",
        "Рынок",
        "Coinbase · USDT/USD",
        "https://api.exchange.coinbase.com/products/USDT-USD/ticker",
        "coinbase",
    ),
    Source(
        "cbr_fx",
        "Рынок",
        "Банк России · официальный USD/RUB",
        "https://www.cbr.ru/scripts/XML_daily.asp",
        "fx",
    ),
    Source(
        "yobit",
        "Рынок",
        "YoBit · прямой стакан USDT/RUB",
        "https://yobit.net/api/3/depth/usdt_rur?limit=100",
        "yobit",
    ),
    Source(
        "rub_book",
        "Рынок",
        "TBX · прямой стакан USDT/RUB",
        "https://tbxmarkets.com/api/v2/peatio/public/markets/usdtrub/depth?limit=100",
        "depth",
    ),
]
BY_ID = {s.id: s for s in SOURCES}
# Названия прежних потоков нужны для воспроизведения ранее собранного архива.
for old, new in (
    ("ru_pres", "pravo_president"),
    ("ru_gov", "pravo_government"),
    ("ru_portal", "pravo_federal_authorities"),
):
    BY_ID[old] = Source(old, "РФ", "Прежняя лента · " + old, BY_ID[new].url)

BY_ID["pravo_archive"] = Source(
    "pravo_archive",
    "РФ",
    "Архив официального опубликования · каталог HTTP",
    "http://publication.pravo.gov.ru/api/Documents",
    "catalog",
)
TERMS = {
    "организация": ["abcex", "nueva cryptologia", "абцех"],
    "цифровые активы": [
        "криптовалют",
        "цифровых валют",
        "цифровой валют",
        "цифровыми валют",
        "цифровых финансовых актив",
        "цифрового депозитар",
        "crypto",
        "stablecoin",
        "digital asset",
        "virtual currenc",
        "virtual asset",
        "tether",
        "usdt",
        "mica ",
    ],
    "платежи и контроль": [
        "валютн",
        "противодействии легализации",
        "денежных перевод",
        "санкци",
        "money laundering",
        "restrictive measures",
        "sanctions",
        "money transmission",
    ],
}


def utcnow():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def timestamp(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError(f"Время без часового пояса: {value}")
    return dt


def clean(text):
    return " ".join(unescape(re.sub(r"<[^>]*>", " ", text or "")).split())


def web_url(value):
    if (
        urlparse(value or "").scheme not in {"https", "http"}
        or not urlparse(value).hostname
    ):
        raise ValueError("Источник вернул некорректную ссылку")
    return value


def classify(title, description):
    content = (title + " " + description).casefold()
    tags = [
        topic
        for topic, terms in TERMS.items()
        if any(term in content for term in terms)
    ]
    if "цифровые активы" not in tags and re.search(
        r"цифров\w*\s+(валют\w*|рубл\w*|финансов\w*\s+актив\w*)", content
    ):
        tags.append("цифровые активы")
    return tags


def fetch(source):
    url = source.url
    if source.kind == "fx":
        url += "?date_req=" + datetime.now(ZoneInfo("Europe/Moscow")).strftime(
            "%d/%m/%Y"
        )
    try:
        return fetch_url(source, url)
    except (OSError, ValueError):
        if source.kind != "yobit":
            raise
        # Один уровень подтверждает bid/ask; цена для крупного объёма может остаться неопределённой.
        return fetch_url(source, url.replace("limit=100", "limit=1"))


def fetch_url(source, url, timeout=8):
    request = Request(
        url,
        headers={
            "User-Agent": "ExchangeBIBriefing/1.0 public-data monitor",
            "Cache-Control": "no-cache",
        },
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            raw = response.read(12_000_001)
    except (URLError, TimeoutError) as error:
        if getattr(error, "code", None) or not shutil.which("curl"):
            raise
        # Системный транспорт macOS использует ту же публичную ссылку и обычную проверку TLS.
        protocols = "=http,https" if source.id.startswith("pravo_") else "=https"
        proc = subprocess.run(
            [
                "curl",
                "--fail",
                "--silent",
                "--show-error",
                "--location",
                "--proto",
                protocols,
                "--proto-redir",
                protocols,
                "--max-filesize",
                "12000000",
                "--connect-timeout",
                "5",
                "--max-time",
                str(timeout + 4),
                "-H",
                "Cache-Control: no-cache",
                url,
            ],
            capture_output=True,
            timeout=timeout + 7,
        )
        if proc.returncode:
            raise ValueError(proc.stderr.decode(errors="replace").strip()) from error
        raw = proc.stdout
    if len(raw) > 12_000_000:
        raise ValueError("Ответ превысил ограничение объёма")
    return raw


def documents(source, raw):
    result = []
    if source.kind == "ofac":
        # В официальном каталоге каждое сообщение имеет датированную ссылку, в т.ч. с суффиксом.
        links = re.findall(
            r'<a\b[^>]*href="(/recent-actions/(\d{8})(?:[-_][a-zA-Z0-9-]+)?)"[^>]*>(.*?)</a>',
            raw.decode("utf-8"),
            re.I | re.S,
        )
        seen = set()
        for path, stamp, title in links:
            if path in seen:
                continue
            seen.add(path)
            result.append(
                {
                    "key": path,
                    "url": "https://ofac.treasury.gov" + path,
                    "published": datetime.strptime(stamp, "%Y%m%d").date().isoformat(),
                    "title": clean(title),
                    "description": "Сообщение OFAC о санкционной программе",
                    "stage": "Публикация OFAC",
                    "effective": "",
                }
            )
    elif source.kind in {"fr", "inspection"}:
        payload = json.loads(raw)
        if (
            source.kind == "inspection"
            and payload["results"] == []
            and payload.get("count", 0) == 0
        ):
            return []
        for item in payload["results"]:
            result.append(
                {
                    "key": item["document_number"],
                    "title": clean(item["title"]),
                    "description": clean(item.get("abstract")),
                    "url": web_url(item["html_url"]),
                    "published": item.get("filed_at") or item["publication_date"],
                    "stage": (
                        "Предварительное ознакомление"
                        if source.kind == "inspection"
                        else item["type"]
                    ),
                    "full_url": item.get("pdf_url") or item["html_url"],
                    "effective": item.get("effective_on") or "",
                }
            )
    else:
        root = ET.fromstring(raw)
        if root.tag != "rss":
            raise ValueError("Источник вернул ответ другого формата")
        for item in root.findall("./channel/item"):
            link = web_url((item.findtext("link") or "").strip())
            pub = item.findtext("pubDate")
            published = parsedate_to_datetime(pub).isoformat() if pub else ""
            if source.id.startswith("pravo_"):
                parts = urlparse(link)
                if parts.hostname != "publication.pravo.gov.ru" or not re.fullmatch(
                    r"/document/\d{16}/?", parts.path
                ):
                    raise ValueError(
                        "Недопустимая ссылка в ленте официального опубликования"
                    )
                link = parts._replace(scheme="https").geturl()
                published = published[:10]
            result.append(
                {
                    "key": item.findtext("guid") or link,
                    "title": clean(item.findtext("title")),
                    "url": link,
                    "description": clean(item.findtext("description")),
                    "published": published,
                    "stage": "Запись в официальной ленте",
                    "effective": "",
                }
            )
    if not result or any(not item["title"] or not item["key"] for item in result):
        raise ValueError("Источник не вернул идентифицируемых публикаций")
    return result


def vwap(levels, size, reverse):
    remaining = size
    cost = 0.0
    values = [(float(row[0]), float(row[1])) for row in levels]
    if not all(math.isfinite(x) and x > 0 for row in values for x in row):
        raise ValueError("Недопустимый уровень стакана")
    for price, quantity in sorted(values, reverse=reverse):
        take = min(quantity, remaining)
        cost += take * price
        remaining -= take
        if remaining <= 1e-8:
            return cost / size
    return None


def quote(source, raw):
    source_time = ""
    depth = {}
    if source.kind == "nbrb":
        currencies = {}
        for row in json.loads(raw):
            code = row["Cur_Abbreviation"]
            if code not in {"USD", "RUB"}:
                continue
            rate, scale = float(row["Cur_OfficialRate"]), int(row["Cur_Scale"])
            if code in currencies or not math.isfinite(rate) or rate <= 0 or scale <= 0:
                raise ValueError("Некорректный курс или номинал НБРБ")
            currencies[code] = (
                rate / scale,
                datetime.fromisoformat(row["Date"]).date().isoformat(),
            )
        if (
            set(currencies) != {"USD", "RUB"}
            or currencies["USD"][1] != currencies["RUB"][1]
        ):
            raise ValueError("Нужны USD и RUB НБРБ за одну дату")
        bid = ask = currencies["USD"][0] / currencies["RUB"][0]
        source_time = currencies["USD"][1]
        pair = "USD/RUB"
    elif source.kind == "fx":
        root = ET.fromstring(raw)
        usd = next(
            (v for v in root.findall("Valute") if v.findtext("CharCode") == "USD"), None
        )
        if usd is None:
            raise ValueError("Отсутствует официальный USD/RUB")
        bid = ask = float(usd.findtext("Value").replace(",", ".")) / int(
            usd.findtext("Nominal")
        )
        source_time = (
            datetime.strptime(root.attrib["Date"], "%d.%m.%Y").date().isoformat()
        )
        pair = "USD/RUB"
    else:
        data = json.loads(raw)
        if source.kind == "kraken":
            if data["error"]:
                raise ValueError(", ".join(data["error"]))
            row = data["result"]["USDTZUSD"]
            bid, ask = row["b"][0], row["a"][0]
        elif source.kind == "coinbase":
            bid, ask = data["bid"], data["ask"]
        else:
            if source.kind == "yobit":
                data = data["usdt_rur"]
            bids = data["bids"]
            asks = data["asks"]
            if not bids or not asks:
                raise ValueError("В стакане отсутствует сторона")
            bid, ask = bids[0][0], asks[0][0]
            depth = {
                "reference_size": 1000,
                "sell_vwap": vwap(bids, 1000, reverse=True),
                "buy_vwap": vwap(asks, 1000, reverse=False),
            }
            if data.get("timestamp"):
                source_time = datetime.fromtimestamp(
                    float(data["timestamp"]), timezone.utc
                ).isoformat()
        pair = "USDT/RUB" if source.kind in {"depth", "yobit"} else "USDT/USD"
    bid, ask = float(bid), float(ask)
    if not all(math.isfinite(x) and x > 0 for x in (bid, ask)) or bid > ask:
        raise ValueError("Некорректные стороны стакана")
    return {"pair": pair, "bid": bid, "ask": ask, "source_time": source_time, **depth}
