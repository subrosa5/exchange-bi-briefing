"""Журнал публикаций, версий, котировок и локальная очередь проверки."""

import argparse
import hashlib
import json
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from .sources import (
    BY_ID,
    SOURCES,
    classify,
    documents,
    fetch,
    quote,
    timestamp,
    utcnow,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS health(source TEXT PRIMARY KEY, attempt TEXT, success TEXT, error TEXT, count INTEGER, gap INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS docs(source TEXT, key TEXT, digest TEXT, seen TEXT, PRIMARY KEY(source,key));
CREATE TABLE IF NOT EXISTS versions(id INTEGER PRIMARY KEY, source TEXT, key TEXT, digest TEXT, seen TEXT, body TEXT, tags TEXT, bootstrap INTEGER);
CREATE TABLE IF NOT EXISTS alerts(id INTEGER PRIMARY KEY, version INTEGER UNIQUE, level TEXT, ack TEXT, reviewer TEXT, found TEXT, delivered TEXT);
CREATE TABLE IF NOT EXISTS texts(version INTEGER PRIMARY KEY, body TEXT, error TEXT, checked TEXT, retry TEXT);
CREATE TABLE IF NOT EXISTS gap_reviews(source TEXT,at TEXT,reviewer TEXT,note TEXT);
CREATE TABLE IF NOT EXISTS quotes(source TEXT, seen TEXT, body TEXT, PRIMARY KEY(source,seen));
CREATE INDEX IF NOT EXISTS ix_versions_seen ON versions(seen);
CREATE INDEX IF NOT EXISTS ix_versions_key_seen ON versions(source,key,seen);
CREATE INDEX IF NOT EXISTS ix_quotes_seen ON quotes(seen);
"""


def connect(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=25)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(SCHEMA)
    columns = {r["name"] for r in db.execute("PRAGMA table_info(alerts)")}
    for name in ("found", "delivered"):
        if name not in columns:
            db.execute(f"ALTER TABLE alerts ADD COLUMN {name} TEXT")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS alert_history(seq INTEGER PRIMARY KEY, alert INTEGER, at TEXT, level TEXT, ack TEXT);
        CREATE INDEX IF NOT EXISTS ix_alert_history ON alert_history(alert,at);
        CREATE TRIGGER IF NOT EXISTS alert_open AFTER INSERT ON alerts BEGIN
          INSERT INTO alert_history(alert,at,level,ack) VALUES(new.id,new.found,new.level,new.ack);
        END;
        CREATE TRIGGER IF NOT EXISTS alert_change AFTER UPDATE OF level,ack ON alerts
        WHEN old.level!=new.level OR old.ack IS NOT new.ack BEGIN
          INSERT INTO alert_history(alert,at,level,ack) VALUES(new.id,COALESCE(new.ack,new.found),new.level,new.ack);
        END;
        INSERT INTO alert_history(alert,at,level,ack) SELECT a.id,COALESCE(a.ack,a.found,v.seen),a.level,a.ack
          FROM alerts a JOIN versions v ON v.id=a.version WHERE NOT EXISTS(SELECT 1 FROM alert_history h WHERE h.alert=a.id);
        CREATE TABLE IF NOT EXISTS health_log(seq INTEGER PRIMARY KEY,source TEXT,attempt TEXT,success TEXT,error TEXT,count INTEGER,gap INTEGER);
        CREATE INDEX IF NOT EXISTS ix_health_log ON health_log(source,attempt);
        CREATE TRIGGER IF NOT EXISTS health_insert AFTER INSERT ON health BEGIN
          INSERT INTO health_log(source,attempt,success,error,count,gap) VALUES(new.source,new.attempt,new.success,new.error,new.count,new.gap);
        END;
        CREATE TRIGGER IF NOT EXISTS health_update AFTER UPDATE ON health BEGIN
          INSERT INTO health_log(source,attempt,success,error,count,gap) VALUES(new.source,new.attempt,new.success,new.error,new.count,new.gap);
        END;
        INSERT INTO health_log(source,attempt,success,error,count,gap) SELECT h.* FROM health h
          WHERE NOT EXISTS(SELECT 1 FROM health_log x WHERE x.source=h.source);
    """)
    return db


def ingest(db, source, raw, seen, archive=False):
    legal = source.kind in {"rss", "fr", "inspection"}
    entries = documents(source, raw) if legal else [quote(source, raw)]
    return save(db, source, entries, seen, legal, archive)


def save(db, source, entries, seen, legal, archive):
    previous = db.execute(
        "SELECT success FROM health WHERE source=?", (source.id,)
    ).fetchone()
    bootstrap = archive or not previous or not previous["success"]
    overlap, notices = 0, []
    if legal:
        for record in entries:
            digest = hashlib.sha256(
                json.dumps(record, sort_keys=True, ensure_ascii=False).encode()
            ).hexdigest()
            key = record["key"]
            old = db.execute(
                "SELECT digest FROM docs WHERE source=? AND key=?", (source.id, key)
            ).fetchone()
            if old:
                overlap += 1
                if archive or old["digest"] == digest:
                    continue
            tags = classify(record["title"], record["description"])
            version = db.execute(
                "INSERT INTO versions(source,key,digest,seen,body,tags,bootstrap) VALUES(?,?,?,?,?,?,?)",
                (
                    source.id,
                    key,
                    digest,
                    seen,
                    json.dumps(record, ensure_ascii=False),
                    json.dumps(tags, ensure_ascii=False),
                    bootstrap,
                ),
            )
            db.execute(
                "INSERT OR REPLACE INTO docs VALUES(?,?,?,?)",
                (source.id, key, digest, seen),
            )
            if tags:
                level = "Высокий" if "организация" in tags else "Проверить"
                alert = db.execute(
                    "INSERT INTO alerts(version,level,found) VALUES(?,?,?)",
                    (version.lastrowid, level, seen),
                )
                if not bootstrap:
                    notices.append((alert.lastrowid, record["title"]))
    else:
        db.execute(
            "INSERT OR REPLACE INTO quotes VALUES(?,?,?)",
            (source.id, seen, json.dumps(entries[0])),
        )
    if archive:
        return notices
    gap = legal and not bootstrap and overlap == 0
    db.execute(
        """INSERT INTO health VALUES(?,?,?,?,?,?)
        ON CONFLICT(source) DO UPDATE SET attempt=excluded.attempt, success=excluded.success,
        error=NULL,count=excluded.count,gap=MAX(health.gap,excluded.gap)""",
        (source.id, seen, seen, None, len(entries), bool(gap)),
    )
    return notices


def poll(path, sources=SOURCES):
    failures = 0
    with closing(connect(path)) as db, ThreadPoolExecutor(max_workers=8) as pool:
        jobs = {pool.submit(fetch, s): s for s in sources}
        for job in as_completed(jobs):
            source = jobs[job]
            seen = utcnow()
            try:
                raw = job.result()
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    notices = ingest(db, source, raw, seen)
                print(f"{source.id}: обновлено", flush=True)
                for ident, title in notices:
                    print(
                        f"Уведомление #{ident} · {source.region} · {title}", flush=True
                    )
            except Exception as error:
                failures += 1
                with db:
                    db.execute(
                        """INSERT INTO health(source,attempt,error) VALUES(?,?,?) ON CONFLICT(source)
                        DO UPDATE SET attempt=excluded.attempt,error=excluded.error""",
                        (source.id, seen, str(error)[:350]),
                    )
                print(f"{source.id}: сбой · {error}", flush=True)
    return failures


def snapshot(path, as_of):
    if not path.exists():
        return {"health": [], "events": [], "quotes": [], "total": 0}
    point = as_of.astimezone(timezone.utc).isoformat(timespec="seconds")
    # Историческая точка видит только версии и котировки, уже полученные к этому времени.
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute(
            """SELECT a.id,h.level,h.ack,v.source,v.seen,v.body,v.tags,v.bootstrap,h.at AS detected,
            (SELECT min(first.at) FROM alert_history first WHERE first.alert=a.id) AS first_detected
            FROM alerts a JOIN versions v ON v.id=a.version JOIN alert_history h ON h.alert=a.id
            WHERE h.seq=(SELECT x.seq FROM alert_history x WHERE x.alert=a.id AND x.at<=? ORDER BY x.at DESC,x.seq DESC LIMIT 1)
            AND v.id=(SELECT x.id FROM versions x WHERE x.source=v.source AND x.key=v.key AND x.seen<=?
                      ORDER BY x.seen DESC,x.id DESC LIMIT 1)
            ORDER BY (h.level='Высокий') DESC,h.at DESC,json_extract(v.body,'$.published') DESC""",
            (point, point),
        )
        known = [
            {**dict(r), "body": json.loads(r["body"]), "tags": json.loads(r["tags"])}
            for r in rows
        ]
        events = [r for r in known if r["ack"] is None]
        quotes = [
            dict(json.loads(r["body"]), source=r["source"], seen=r["seen"])
            for r in db.execute(
                """SELECT q.* FROM quotes q WHERE seen=(SELECT max(x.seen) FROM quotes x
               WHERE x.source=q.source AND x.seen<=?)""",
                (point,),
            )
        ]
        health = [
            dict(r)
            for r in db.execute(
                """SELECT * FROM health_log h WHERE seq=(SELECT seq FROM health_log x WHERE x.source=h.source AND x.attempt<=? ORDER BY x.attempt DESC,x.seq DESC LIMIT 1) ORDER BY source""",
                (point,),
            )
        ]
        coverage = [
            dict(r)
            for r in db.execute(
                """SELECT v.source,COUNT(*) AS total,
            SUM(CASE WHEN t.version IS NOT NULL AND t.error IS NULL AND t.checked<=? THEN 1 ELSE 0 END) AS indexed,
            SUM(CASE WHEN t.error IS NOT NULL AND t.checked<=? THEN 1 ELSE 0 END) AS failed
            FROM versions v LEFT JOIN texts t ON t.version=v.id WHERE v.seen<=? GROUP BY v.source""",
                (point, point, point),
            )
        ]
    active = {s.id for s in SOURCES}
    health = [r for r in health if r["source"] in active]
    return {
        "health": health,
        "events": events,
        "quotes": quotes,
        "total": len(events),
        "coverage": coverage,
        "known_alerts": {r["id"]: r["first_detected"] for r in known},
    }


def notify_mac(db):
    import subprocess

    # В первый запуск старые публикации попадают в архив; свежие маркируются по дате издателя.
    rows = db.execute("""SELECT a.id,v.body,v.bootstrap FROM alerts a JOIN versions v ON v.id=a.version
        WHERE a.delivered IS NULL AND a.ack IS NULL ORDER BY a.id""").fetchall()
    pending = []
    for row in rows:
        doc = json.loads(row["body"])
        pub = doc["published"]
        if row["bootstrap"]:
            try:
                recent = (
                    timedelta(0)
                    <= datetime.now(timezone.utc) - timestamp(pub)
                    <= timedelta(hours=24)
                )
            except ValueError:
                recent = False
            if not recent:
                continue
        pending.append(row["id"])
    if not pending:
        return
    script = 'on run argv\ndisplay notification (item 1 of argv) with title "Мониторинг регулирования"\nend run'
    message = f"Новых публикаций для проверки: {len(pending)}. Откройте локальную очередь комплаенса."
    subprocess.run(["osascript", "-e", script, message], check=True, timeout=10)
    with db:
        db.executemany(
            "UPDATE alerts SET delivered=? WHERE id=?", [(utcnow(), i) for i in pending]
        )


def main(argv):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--fulltext-budget",
        type=int,
        default=10,
        help="Число документов для фоновой индексации за цикл",
    )
    p.add_argument(
        "--notify-mac",
        action="store_true",
        help="Локальные уведомления macOS о новых сигналах",
    )
    p.add_argument(
        "--search",
        help="Найти документы по названию, аннотации и проиндексированному тексту",
    )
    p.add_argument(
        "--import-feed",
        type=Path,
        help="Импорт сохранённого официального RSS или JSON в локальный архив",
    )
    p.add_argument("--source", choices=list(BY_ID), help="Источник архивной выгрузки")
    p.add_argument(
        "--queue", action="store_true", help="Вся открытая очередь, постранично"
    )
    p.add_argument("--offset", type=int, default=0)
    p.add_argument("--limit", type=int, default=50)
    p.add_argument(
        "--resolve-gap", choices=list(BY_ID), help="Зафиксировать ручную сверку разрыва"
    )
    p.add_argument("--note", help="Основание подтверждения сверки")
    p.add_argument("--db", type=Path, default=Path("private/monitor.sqlite"))
    p.add_argument("--report", type=Path, default=Path("private/monitor.html"))
    p.add_argument(
        "--watch", action="store_true", help="Опрос источников до остановки процесса"
    )
    p.add_argument("--interval", type=int, default=300)
    p.add_argument("--ack", type=int, help="Подтвердить разбор конкретного уведомления")
    p.add_argument("--reviewer", help="Имя ответственного")
    args = p.parse_args(argv)
    if args.resolve_gap:
        if not args.reviewer or not args.note:
            p.error("Для сверки нужны --reviewer и --note.")
        with closing(connect(args.db)) as db, db:
            db.execute(
                "INSERT INTO gap_reviews VALUES(?,?,?,?)",
                (args.resolve_gap, utcnow(), args.reviewer, args.note),
            )
            db.execute(
                "UPDATE health SET gap=0,attempt=? WHERE source=?",
                (utcnow(), args.resolve_gap),
            )
        return
    if args.queue:
        if args.limit < 1 or args.offset < 0:
            p.error("Ожидаются положительный limit и неотрицательный offset.")
        with closing(connect(args.db)):
            pass
        current = snapshot(args.db, datetime.now(timezone.utc))
        for e in current["events"][args.offset : args.offset + args.limit]:
            print(
                e["id"], e["level"], e["source"], e["body"]["title"], e["body"]["url"]
            )
        return
    if args.search:
        with closing(connect(args.db)) as db:
            query = args.search.casefold()
            for row in db.execute(
                "SELECT v.body,t.body AS fulltext FROM versions v LEFT JOIN texts t ON t.version=v.id ORDER BY v.id DESC"
            ):
                doc = json.loads(row["body"])
                if (
                    query
                    in (
                        doc["title"]
                        + " "
                        + doc["description"]
                        + " "
                        + (row["fulltext"] or "")
                    ).casefold()
                ):
                    print(doc["published"], doc["title"], doc["url"])
        return
    if args.import_feed:
        if not args.source or BY_ID[args.source].kind not in {
            "rss",
            "fr",
            "inspection",
        }:
            p.error("Укажите нормативный источник --source.")
        with closing(connect(args.db)) as db, db:
            ingest(
                db,
                BY_ID[args.source],
                args.import_feed.read_bytes(),
                utcnow(),
                archive=True,
            )
        return
    if not 0 <= args.fulltext_budget <= 200:
        p.error("Бюджет полных текстов должен быть в диапазоне от 0 до 200.")
    if args.ack is not None:
        if not args.reviewer or not args.reviewer.strip():
            p.error("Для подтверждения укажите --reviewer.")
        with closing(connect(args.db)) as db, db:
            cursor = db.execute(
                "UPDATE alerts SET ack=?,reviewer=? WHERE id=? AND ack IS NULL",
                (utcnow(), args.reviewer.strip(), args.ack),
            )
            if not cursor.rowcount:
                p.error("Открытое уведомление с этим номером не найдено.")
        return
    if args.interval < 60:
        p.error("Минимальный интервал опроса — 60 секунд.")
    while True:
        started = time.monotonic()
        failures = poll(args.db)
        from .fulltext import enrich

        with closing(connect(args.db)) as db:
            if args.notify_mac:
                notify_mac(db)
            enrich(db, args.fulltext_budget)
            if args.notify_mac:
                notify_mac(db)
        from .context import market
        from .display import atomic, page, public_section

        point = datetime.now(timezone.utc)
        current = snapshot(args.db, point)
        html = public_section(current, market(current["quotes"], point), point)
        atomic(
            args.report,
            page(
                "Открытые источники",
                point.isoformat(timespec="seconds"),
                [("Покрытие и публикации", html)],
                reload=True,
            ),
        )
        print(args.report.resolve(), flush=True)
        if not args.watch:
            if failures:
                raise SystemExit(2)
            return
        time.sleep(max(1, args.interval - (time.monotonic() - started)))
