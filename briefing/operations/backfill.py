"""Возобновляемая загрузка диапазона по датам публикации из официальных каталогов."""

import argparse
import json
import re
import time
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlencode
from .monitor import connect, save
from .sources import BY_ID, clean, documents, fetch_url, utcnow


def get_page(region, day, page):
    stamp = day.isoformat()
    if region == "ru":
        source = BY_ID["pravo_archive"]
        params = {
            "PeriodType": "day",
            "Date": day.strftime("%d.%m.%Y"),
            "PageSize": 100,
            "Index": page,
        }
        data = json.loads(fetch_url(source, source.url + "?" + urlencode(params)))
        if data["items"] and int(data["currentPage"]) != page:
            raise ValueError("Каталог вернул другую страницу")
        items = []
        for r in data["items"]:
            ident = r["eoNumber"]
            if (
                not re.fullmatch(r"\d{16}", ident)
                or r["publishDateShort"][:10] != stamp
            ):
                raise ValueError("Каталог вернул иную дату или номер")
            url = "https://publication.pravo.gov.ru/document/" + ident
            items.append(
                {
                    "key": url,
                    "title": clean(r["complexName"]),
                    "description": "",
                    "published": stamp,
                    "stage": "Каталог официального опубликования",
                    "effective": "",
                    "document_date": (r.get("documentDate") or "")[:10],
                    "url": url,
                }
            )
        return source, items, int(data["pagesTotalCount"]), int(data["itemsTotalCount"])
    source = BY_ID["us_fr"]
    params = {
        "conditions[publication_date][is]": stamp,
        "page": page,
        "per_page": 100,
        "order": "oldest",
    }
    url = source.url.split("?")[0] + "?" + urlencode(params)
    raw = fetch_url(source, url)
    data = json.loads(raw)
    items = documents(source, raw) if data["results"] else []
    if any(d["published"] != stamp for d in items):
        raise ValueError("Federal Register вернул другую дату")
    return source, items, int(data["total_pages"]), int(data["count"])


def main(argv):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--region", choices=["ru", "us-fr"], required=True)
    p.add_argument("--from", type=date.fromisoformat, dest="start", required=True)
    p.add_argument("--to", type=date.fromisoformat, required=True)
    p.add_argument("--db", type=Path, default=Path("private/monitor.sqlite"))
    args = p.parse_args(argv)
    if args.to < args.start or args.to >= date.today():
        p.error("Укажите закрытый диапазон до сегодняшней даты.")
    with closing(connect(args.db)) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS archive_days(region TEXT,day TEXT,items INTEGER,finished TEXT,PRIMARY KEY(region,day))"
        )
        day = args.start
        while day <= args.to:
            if not db.execute(
                "SELECT 1 FROM archive_days WHERE region=? AND day=?",
                (args.region, day.isoformat()),
            ).fetchone():
                page, seen = 1, set()
                while True:
                    source, entries, pages, total = get_page(args.region, day, page)
                    for item in entries:
                        if item["key"] in seen:
                            raise ValueError("Повтор записи между архивными страницами")
                        seen.add(item["key"])
                    with db:
                        save(db, source, entries, utcnow(), True, True)
                    if page >= pages:
                        break
                    page += 1
                    time.sleep(0.2)
                if len(seen) != total:
                    raise ValueError("Размер полученного архива расходится с каталогом")
                with db:
                    db.execute(
                        "INSERT OR REPLACE INTO archive_days VALUES(?,?,?,?)",
                        (args.region, day.isoformat(), total, utcnow()),
                    )
                print(day, total, flush=True)
            day += timedelta(days=1)
