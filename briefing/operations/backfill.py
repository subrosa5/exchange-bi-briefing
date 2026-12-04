"""Возобновляемая загрузка диапазона по датам публикации из официальных каталогов."""

import argparse
import json
import re
import time
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode
from zoneinfo import ZoneInfo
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
        data = json.loads(
            fetch_url(source, source.url + "?" + urlencode(params), timeout=40)
        )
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
    raw = fetch_url(source, url, timeout=40)
    data = json.loads(raw)
    items = documents(source, raw) if data["results"] else []
    if any(d["published"] != stamp for d in items):
        raise ValueError("Federal Register вернул другую дату")
    return source, items, int(data["total_pages"]), int(data["count"])


ZONES = {"ru": "Europe/Moscow", "us-fr": "America/New_York"}


def init_archive(db):
    db.executescript("""
      CREATE TABLE IF NOT EXISTS archive_days(region TEXT,day TEXT,items INTEGER,finished TEXT,PRIMARY KEY(region,day));
      CREATE TABLE IF NOT EXISTS archive_progress(region TEXT,day TEXT,next_page INTEGER,total INTEGER,PRIMARY KEY(region,day));
      CREATE TABLE IF NOT EXISTS archive_seen(region TEXT,day TEXT,key TEXT,PRIMARY KEY(region,day,key));
    """)


def page_step(db, region, day):
    key = (region, day.isoformat())
    if db.execute(
        "SELECT 1 FROM archive_days WHERE region=? AND day=?", key
    ).fetchone():
        return True

    def progress():
        row = db.execute(
            "SELECT next_page,total FROM archive_progress WHERE region=? AND day=?", key
        ).fetchone()
        return tuple(row) if row else (1, None)

    page, expected = progress()
    source, entries, pages, total = get_page(region, day, page)
    finished = page >= pages
    problem = None
    with db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute(
            "SELECT 1 FROM archive_days WHERE region=? AND day=?", key
        ).fetchone():
            return True
        if (page, expected) != progress():
            return False
        if expected is not None and total != expected:
            problem = "Каталог изменил число документов"
        try:
            db.executemany(
                "INSERT INTO archive_seen VALUES(?,?,?)",
                [(*key, r["key"]) for r in entries],
            )
        except sqlite3.IntegrityError:
            problem = "Повтор документа между страницами"
        if (
            finished
            and db.execute(
                "SELECT COUNT(*) FROM archive_seen WHERE region=? AND day=?", key
            ).fetchone()[0]
            != total
        ):
            problem = "Число уникальных публикаций расходится с каталогом"
        if not problem:
            save(db, source, entries, utcnow(), True, True)
            if finished:
                db.execute(
                    "INSERT INTO archive_days VALUES(?,?,?,?)", (*key, total, utcnow())
                )
            else:
                db.execute(
                    "INSERT OR REPLACE INTO archive_progress VALUES(?,?,?,?)",
                    (*key, page + 1, total),
                )
        if finished or problem:
            db.execute("DELETE FROM archive_progress WHERE region=? AND day=?", key)
            db.execute("DELETE FROM archive_seen WHERE region=? AND day=?", key)
    if problem:
        raise ValueError(
            f"{region} {day}: {problem}. При повторе день будет сверен с начала."
        )
    if finished:
        print(region, day, total, flush=True)
    return finished


def reconcile(db, lookback):
    init_archive(db)
    failures = 0
    for region, zone in ZONES.items():
        today = datetime.now(ZoneInfo(zone)).date()
        for offset in range(1, lookback + 1):
            day = today - timedelta(days=offset)
            if db.execute(
                "SELECT 1 FROM archive_days WHERE region=? AND day=?",
                (region, day.isoformat()),
            ).fetchone():
                continue
            try:
                page_step(db, region, day)
            except (
                OSError,
                ValueError,
                TypeError,
                KeyError,
                subprocess.SubprocessError,
            ) as error:
                print(
                    f"Сверка архива {region} {day} ожидает повтора · {error}",
                    file=sys.stderr,
                    flush=True,
                )
                failures += 1
            break
    return failures


def main(argv):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--region", choices=["ru", "us-fr"], required=True)
    p.add_argument("--from", type=date.fromisoformat, dest="start", required=True)
    p.add_argument("--to", type=date.fromisoformat, required=True)
    p.add_argument("--db", type=Path, default=Path("private/monitor.sqlite"))
    args = p.parse_args(argv)
    if (
        args.to < args.start
        or args.to >= datetime.now(ZoneInfo(ZONES[args.region])).date()
    ):
        p.error("Укажите закрытый диапазон до сегодняшней даты.")
    with closing(connect(args.db)) as db:
        init_archive(db)
        day = args.start
        while day <= args.to:
            while not page_step(db, args.region, day):
                time.sleep(0.2)
            day += timedelta(days=1)
