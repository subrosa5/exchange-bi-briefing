import csv
import json
import plistlib
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from unittest.mock import patch
from briefing.operations import alerts, backfill, monitor
from briefing.operations.sources import BY_ID, documents, quote, timestamp
from briefing.operations.context import market, comparisons, scenario
from briefing.operations.finance import EXAMPLE_ASOF, example, finance

ROOT = Path(__file__).resolve().parents[1]
SEEN = "2026-12-03T08:00:00+00:00"
DECISION = "2026-12-03T09:00:00+00:00"
LATER = "2026-12-03T10:00:00+00:00"


def message(title):
    return f"<rss><channel><item><guid>doc1</guid><title>{title}</title><link>https://www.cbr.ru/item</link><pubDate>Mon, 02 Nov 2026 08:00:00 GMT</pubDate></item></channel></rss>".encode()


class MonitoringTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "monitor.sqlite"
        self.db = monitor.connect(self.path)
        self.addCleanup(self.db.close)

    def ingest(self, title, at):
        with self.db:
            monitor.ingest(self.db, BY_ID["ru_cbr"], message(title), at)

    def test_outage_and_recovery_with_failed_notification(self):
        with self.db:
            alerts.record_health(self.db, "cbr_fx", SEEN, True)
            alerts.record_health(self.db, "cbr_fx", DECISION, True)

        def unavailable(_):
            raise OSError("mac offline")

        with redirect_stderr(StringIO()):
            self.assertFalse(alerts.notify_mac(self.db, unavailable))
        sent = []
        for _ in range(2):
            self.assertTrue(alerts.notify_mac(self.db, sent.append))
        self.assertEqual(len(sent), 1)
        self.assertIn("Нет связи", sent[0])
        with self.db:
            alerts.record_health(self.db, "cbr_fx", LATER, False)
        for _ in range(2):
            alerts.notify_mac(self.db, sent.append)
        self.assertEqual(len(sent), 2)
        self.assertIn("восстановлена", sent[1])
        self.assertEqual(
            self.db.execute("select count(*) from notification_attempts").fetchone()[0],
            3,
        )

    def test_delivery_is_versioned_and_time_bounded(self):
        self.ingest("Другая тема", SEEN)
        self.ingest("Криптовалюта первая редакция", DECISION)
        self.ingest("Криптовалюта новая редакция", LATER)
        sent = []
        with patch.object(alerts, "utcnow", return_value=LATER):
            alerts.notify_mac(self.db, sent.append)
        self.assertEqual(len(sent), 1)
        self.assertNotIn("первая", sent[0])
        self.assertIn("новая", sent[0])
        self.assertIsNone(
            monitor.snapshot(self.path, timestamp(DECISION))["events"][0]["submitted"]
        )
        self.assertEqual(
            monitor.snapshot(self.path, timestamp(LATER))["events"][0]["submitted"],
            LATER,
        )

    def test_date_only_uses_publisher_calendar(self):
        self.assertTrue(
            alerts.recent_publication(
                "2026-12-04", timestamp("2026-12-03T22:00:00+00:00"), "РФ"
            )
        )
        self.assertFalse(
            alerts.recent_publication(
                "2026-12-04", timestamp("2026-12-03T22:00:00+00:00"), "США"
            )
        )

    def test_review_affects_only_named_segment_after_decision(self):
        self.ingest("Цифровые валюты", SEEN)
        command = [
            "--db",
            str(self.path),
            "--assess",
            "1",
            "--segment",
            "Онлайн-обмен",
            "--reviewer",
            "tester",
            "--note",
            "Контроль канала",
            "--applicability",
            "applies",
            "--effective-on",
            "2026-12-03",
        ]
        with patch.object(monitor, "utcnow", return_value=DECISION):
            monitor.main(command)
            monitor.main(["--db", str(self.path), "--ack", "1", "--reviewer", "tester"])
        self.assertEqual(
            monitor.snapshot(self.path, timestamp(SEEN))["events"][0]["assessments"], {}
        )
        fin = finance(example(), EXAMPLE_ASOF)
        current = monitor.snapshot(self.path, EXAMPLE_ASOF)
        self.assertEqual(current["total"], 0)
        self.assertTrue(
            any(
                "Контроль канала" in r["detail"]
                for r in comparisons(fin, current, [], EXAMPLE_ASOF)
            )
        )
        command[command.index("applies")] = "unrelated"
        with patch.object(monitor, "utcnow", return_value=LATER):
            monitor.main(command)
        self.assertFalse(
            any(
                "Контроль канала" in r["detail"]
                for r in comparisons(
                    fin, monitor.snapshot(self.path, EXAMPLE_ASOF), [], EXAMPLE_ASOF
                )
            )
        )

    def test_market_assumption_survives_later_quote(self):
        fin = finance(example(), EXAMPLE_ASOF)
        for at, ask in [(SEEN, 1.02), (LATER, 1.04)]:
            with self.db:
                monitor.ingest(
                    self.db,
                    BY_ID["coinbase"],
                    json.dumps({"bid": 1, "ask": ask}).encode(),
                    at,
                )
        assumptions = Path(self.temp.name) / "scenario.csv"
        assumptions.write_text(
            "segment,from,to,volume_pct,spread_bps,evidence,reviewer,approved_at\nОнлайн-обмен,2026-12-04,2026-12-04,-10,0,market:coinbase,analyst,"
            + SEEN
            + "\n"
        )
        result = scenario(
            fin, assumptions, monitor.snapshot(self.path, EXAMPLE_ASOF), self.path
        )
        self.assertIn(SEEN, result["assumptions"][0][5])
        self.assertLess(
            result["values"]["tomorrow"]["revenue"],
            fin["forecast"]["tomorrow"]["values"]["revenue"],
        )

    def test_new_sources_and_fx_precedence(self):
        raw = b'<a href="/recent-actions/20261203_2">Update &amp; Review</a><a href="/recent-actions/20261203_2">Link</a>'
        docs = documents(BY_ID["us_ofac"], raw)
        self.assertEqual(
            [(r["published"], r["title"]) for r in docs],
            [("2026-12-03", "Update & Review")],
        )
        rows = [
            {
                "Cur_Abbreviation": "RUB",
                "Cur_OfficialRate": 3.5,
                "Cur_Scale": 100,
                "Date": "2026-12-03T00:00:00",
            },
            {
                "Cur_Abbreviation": "USD",
                "Cur_OfficialRate": 3.15,
                "Cur_Scale": 1,
                "Date": "2026-12-03T00:00:00",
            },
        ]
        q = dict(quote(BY_ID["nbrb_fx"], json.dumps(rows)), source="nbrb_fx", seen=SEEN)
        usd = dict(
            pair="USDT/USD", bid=1, ask=1, source="kraken", seen=SEEN, source_time=""
        )
        self.assertAlmostEqual(market([usd, q], timestamp(SEEN))["cross"], 90)
        self.assertEqual(
            market([usd, q, dict(q, source="cbr_fx")], timestamp(SEEN))["fx_source"],
            "cbr_fx",
        )
        rows[1]["Date"] = "2026-12-02T00:00:00"
        with self.assertRaises(ValueError):
            quote(BY_ID["nbrb_fx"], json.dumps(rows))

    def test_archive_resumes_and_restarts_if_catalog_changes(self):
        day = EXAMPLE_ASOF.date()
        base = {
            "key": "a",
            "title": "Act",
            "url": "https://publication.pravo.gov.ru/document/0001202612030001",
            "description": "",
            "published": day.isoformat(),
            "stage": "catalog",
            "effective": "",
        }
        source = BY_ID["pravo_archive"]
        backfill.init_archive(self.db)
        with patch.object(backfill, "get_page", return_value=(source, [base], 2, 2)):
            self.assertFalse(backfill.page_step(self.db, "ru", day))
        with patch.object(backfill, "get_page", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                backfill.page_step(self.db, "ru", day)
        with patch.object(
            backfill, "get_page", return_value=(source, [base], 2, 2)
        ) as fetch:
            with self.assertRaises(ValueError):
                backfill.page_step(self.db, "ru", day)
            fetch.assert_called_once_with("ru", day, 2)
        self.assertEqual(
            self.db.execute("select count(*) from archive_days").fetchone()[0], 0
        )
        with patch.object(
            backfill,
            "get_page",
            side_effect=[(source, [base], 2, 2), (source, [dict(base, key="b")], 2, 2)],
        ) as fetch:
            self.assertFalse(backfill.page_step(self.db, "ru", day))
            self.assertTrue(backfill.page_step(self.db, "ru", day))
            self.assertTrue(backfill.page_step(self.db, "ru", day))
            self.assertEqual(fetch.call_count, 2)
        self.assertEqual(
            self.db.execute("select items from archive_days").fetchone()[0], 2
        )
        self.assertEqual(
            self.db.execute("select count(*) from versions").fetchone()[0], 2
        )

    def test_empty_public_inspection_is_a_successful_poll(self):
        source = BY_ID["us_inspection"]
        record = {
            "results": [
                {
                    "document_number": "A",
                    "title": "Example",
                    "html_url": "https://www.federalregister.gov/example",
                    "filed_at": SEEN,
                }
            ]
        }
        with self.db:
            for at, payload in [
                (SEEN, record),
                (DECISION, {"results": [], "count": 0}),
                (LATER, record),
            ]:
                monitor.ingest(self.db, source, json.dumps(payload).encode(), at)
        for at in (SEEN, DECISION, LATER):
            h = monitor.snapshot(self.path, timestamp(at))["health"][0]
            self.assertEqual(h["gap"], 0)
            self.assertIsNone(h["error"])

    def test_daily_exports_link_business_signal_and_regulatory_record(self):
        self.ingest("Другая тема", SEEN)
        self.ingest("Криптовалюта ABCEX", DECISION)
        output = Path(self.temp.name) / "out"
        subprocess.run(
            [
                sys.executable,
                str(ROOT / "run.py"),
                "daily",
                "--as-of",
                EXAMPLE_ASOF.isoformat(),
                "--db",
                str(self.path),
                "--out",
                str(output),
            ],
            check=True,
            capture_output=True,
        )

        def read(name):
            with (output / "current" / name).open(
                encoding="utf-8-sig", newline=""
            ) as stream:
                return list(csv.DictReader(stream))

        self.assertEqual(len(read("forecast.csv")), 36)
        self.assertEqual(len(read("source_health.csv")), 1)
        self.assertEqual(read("market.csv"), [])
        alert = read("regulatory.csv")[0]
        signals = read("priorities.csv")
        regulation = next(row for row in signals if row["alert_id"])
        self.assertEqual(regulation["source_url"], alert["url"])
        self.assertEqual(regulation["alert_id"], alert["alert_id"])
        self.assertGreater(
            float(
                next(
                    row["margin_shortfall_rub"]
                    for row in signals
                    if row["segment_or_source"] == "Онлайн-обмен"
                )
            ),
            0,
        )

    def test_launch_agent_uses_absolute_paths_and_fixed_schedule(self):
        args = [
            sys.executable,
            str(ROOT / "scripts/make_schedule.py"),
            "--mode",
            "monitor",
            "--out",
            self.temp.name,
        ]
        job = plistlib.loads(subprocess.check_output(args))
        self.assertEqual(job["StartInterval"], 300)
        self.assertTrue(job["RunAtLoad"])
        self.assertIn(str(self.path.resolve()), job["ProgramArguments"])
        self.assertIn("--notify-mac", job["ProgramArguments"])
