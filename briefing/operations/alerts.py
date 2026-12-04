"""Локальная доставка публикаций и изменений доступности источников."""

import json
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from .sources import BY_ID, timestamp, utcnow

SCHEMA = """
CREATE TABLE IF NOT EXISTS notification_attempts(
    id INTEGER PRIMARY KEY, at TEXT NOT NULL, success INTEGER NOT NULL, detail TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS notification_items(
    attempt INTEGER, alert INTEGER, PRIMARY KEY(attempt,alert)
);
CREATE INDEX IF NOT EXISTS ix_notification_items_alert ON notification_items(alert,attempt);
CREATE TABLE IF NOT EXISTS source_incidents(
    id INTEGER PRIMARY KEY, source TEXT NOT NULL, opened TEXT NOT NULL, closed TEXT,
    opened_sent TEXT, closed_sent TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ix_source_outage ON source_incidents(source) WHERE closed IS NULL;
"""


def recent_publication(value, now, region):
    if not value:
        return False
    try:
        if len(value) == 10:
            zones = {
                "РФ": "Europe/Moscow",
                "США": "America/New_York",
                "ЕС": "Europe/Brussels",
            }
            return (
                date.fromisoformat(value)
                == now.astimezone(ZoneInfo(zones[region])).date()
            )
        return timedelta(0) <= now - timestamp(value) <= timedelta(hours=24)
    except (ValueError, KeyError):
        return False


def record_health(db, source, at, failed):
    if failed:
        db.execute(
            "INSERT OR IGNORE INTO source_incidents(source,opened) VALUES(?,?)",
            (source, at),
        )
    else:
        db.execute(
            "UPDATE source_incidents SET closed=? WHERE source=? AND closed IS NULL",
            (at, source),
        )


def send_mac(message):
    script = 'on run argv\ndisplay notification (item 1 of argv) with title "Мониторинг биржи"\nend run'
    subprocess.run(
        ["/usr/bin/osascript", "-e", script, message],
        check=True,
        timeout=8,
        capture_output=True,
    )


def notify_mac(db, send=send_mac):
    # Транзакция не даёт одновременно запущенным сборщикам забрать одну очередь.
    # Если процесс прервётся после приёма в macOS, при повторе возможен ещё один баннер.
    with db:
        db.execute("BEGIN IMMEDIATE")
        rows = db.execute("""SELECT a.id,a.level,v.source,v.body,v.bootstrap FROM alerts a
            JOIN versions v ON v.id=a.version WHERE a.delivered IS NULL AND a.ack IS NULL
            AND v.id=(SELECT x.id FROM versions x WHERE x.source=v.source AND x.key=v.key ORDER BY x.seen DESC,x.id DESC LIMIT 1)
            ORDER BY (a.level='Высокий') DESC, a.found DESC,a.id DESC""")
        now = datetime.now(timezone.utc)
        pending = []
        for row in rows:
            doc = json.loads(row["body"])
            if not row["bootstrap"] or recent_publication(
                doc["published"], now, BY_ID[row["source"]].region
            ):
                pending.append((row["id"], doc["title"]))
        incidents = db.execute("""SELECT * FROM source_incidents WHERE (closed IS NULL AND opened_sent IS NULL)
                OR (closed IS NOT NULL AND closed_sent IS NULL) ORDER BY opened""").fetchall()
        parts = []
        if pending:
            ident, title = pending[0]
            parts.append(f"Комплаенс · {len(pending)}. №{ident} {title[:120]}")
        for outage, label in ((True, "Нет связи"), (False, "Связь восстановлена")):
            names = [
                row["source"] for row in incidents if (row["closed"] is None) == outage
            ]
            if names:
                parts.append(label + " · " + ", ".join(names))
        if not parts:
            return True
        message = "\n".join(parts)
        try:
            send(message)
            error = ""
        except (OSError, subprocess.SubprocessError) as exc:
            error = str(exc)[:300] or type(exc).__name__
        at = utcnow()
        attempt = db.execute(
            "INSERT INTO notification_attempts(at,success,detail) VALUES(?,?,?)",
            (at, int(not error), error or message),
        ).lastrowid
        db.executemany(
            "INSERT INTO notification_items VALUES(?,?)",
            [(attempt, ident) for ident, _ in pending],
        )
        if error:
            print(
                "Уведомление macOS ожидает повтора · " + error,
                file=sys.stderr,
                flush=True,
            )
            return False
        db.executemany(
            "UPDATE alerts SET delivered=? WHERE id=?",
            [(at, ident) for ident, _ in pending],
        )
        for row in incidents:
            if row["closed"] is None:
                db.execute(
                    "UPDATE source_incidents SET opened_sent=? WHERE id=?",
                    (at, row["id"]),
                )
            else:
                db.execute(
                    "UPDATE source_incidents SET closed_sent=? WHERE id=?",
                    (at, row["id"]),
                )
    return True


def delivery_history(db, point):
    # read-only отчёт умеет читать архивы, созданные до появления журнала отправок.
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='notification_attempts'"
    ).fetchone():
        return {}, []
    times = {}
    for r in db.execute(
        """SELECT i.alert,n.at FROM notification_items i JOIN notification_attempts n ON n.id=i.attempt
            WHERE n.success=1 AND n.at<=? ORDER BY n.at,n.id""",
        (point,),
    ):
        times.setdefault(r["alert"], []).append(r["at"])
    attempts = [
        dict(r)
        for r in db.execute(
            "SELECT at,success,detail FROM notification_attempts WHERE at<=? ORDER BY id DESC LIMIT 5",
            (point,),
        )
    ]
    return times, attempts
