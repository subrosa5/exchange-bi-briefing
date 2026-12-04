import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from briefing.operations.context import market, scenario, comparisons
from briefing.operations.finance import EXAMPLE_ASOF, example, finance
from briefing.operations.fulltext import enrich
from briefing.operations.monitor import connect, ingest, snapshot
from briefing.operations.sources import BY_ID, documents, quote

T0 = "2026-12-03T09:00:00+00:00"
T1 = "2026-12-03T10:00:00+00:00"


def rss(title):
    return f"<rss><channel><item><guid>doc1</guid><title>{title}</title><link>https://www.cbr.ru/item</link><pubDate>Thu, 03 Dec 2026 08:00:00 GMT</pubDate></item></channel></rss>".encode()


class FinanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = list(example())
        cls.fin = finance(cls.rows, EXAMPLE_ASOF)

    def test_profit_identity_and_segment_attribution(self):
        for row in self.fin["segments"]:
            actual, base = row["actual"], row["baseline"]
            self.assertAlmostEqual(actual["revenue"], actual["fees"] + actual["spread"])
            self.assertAlmostEqual(actual["margin"], actual["revenue"] - actual["cost"])
            self.assertAlmostEqual(
                sum(row["drivers"].values()), actual["margin"] - base["margin"]
            )
        f = self.fin["forecast"]["month"]["values"]
        self.assertAlmostEqual(f["margin_pct"], 100 * f["margin"] / f["revenue"])
        self.assertTrue(
            all(v["n"] == 4 and v["holdout"] for v in self.fin["forecast"].values())
        )

    def test_future_and_unavailable_records(self):
        future = dict(
            self.rows[-1],
            hour_start=EXAMPLE_ASOF.isoformat(),
            available_at=(EXAMPLE_ASOF + timedelta(hours=1)).isoformat(),
            cost=1e10,
        )
        self.assertEqual(
            self.fin["forecast"],
            finance([future] + self.rows, EXAMPLE_ASOF)["forecast"],
        )
        delayed = dict(
            self.rows[-1], available_at=(EXAMPLE_ASOF + timedelta(hours=3)).isoformat()
        )
        with self.assertRaisesRegex(ValueError, "Неполная"):
            finance([*self.rows[:-1], delayed], EXAMPLE_ASOF)
        with self.assertRaisesRegex(ValueError, "повтор"):
            finance([*self.rows, self.rows[-1]], EXAMPLE_ASOF)

    def test_holdout_has_no_influence_on_model_selection(self):
        origin = (EXAMPLE_ASOF - timedelta(days=31)).date()
        altered = [
            dict(row, fees=float(row["fees"]) + 99999)
            if datetime.fromisoformat(row["hour_start"]).date() > origin
            else row
            for row in self.rows
        ]
        other = finance(altered, EXAMPLE_ASOF)["forecast"]
        for h, entry in other.items():
            self.assertEqual(
                self.fin["forecast"][h]["selection_mae"], entry["selection_mae"]
            )
        self.assertNotEqual(
            self.fin["forecast"]["tomorrow"]["holdout"], other["tomorrow"]["holdout"]
        )

    def test_scenario_only_changes_approved_period(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "whatif.csv"
            day = (EXAMPLE_ASOF + timedelta(days=1)).date().isoformat()
            path.write_text(
                "segment,from,to,volume_pct,spread_bps,evidence,reviewer,approved_at\n"
                + f"Онлайн-обмен,{day},{day},-10,0,legal:1,owner,{EXAMPLE_ASOF.isoformat()}\n"
            )
            out = scenario(
                self.fin,
                path,
                {
                    "events": [],
                    "quotes": [],
                    "known_alerts": {1: EXAMPLE_ASOF.isoformat()},
                },
            )["values"]
            self.assertLess(
                out["tomorrow"]["revenue"],
                self.fin["forecast"]["tomorrow"]["values"]["revenue"],
            )
            self.assertAlmostEqual(
                out["today"]["revenue"],
                self.fin["forecast"]["today"]["values"]["revenue"],
            )
            with self.assertRaises(ValueError):
                scenario(self.fin, path, {"events": [], "quotes": []})
            earlier = EXAMPLE_ASOF - timedelta(hours=1)
            path.write_text(
                path.read_text().replace(EXAMPLE_ASOF.isoformat(), earlier.isoformat())
            )
            with self.assertRaises(ValueError):
                scenario(
                    self.fin,
                    path,
                    {"quotes": [], "known_alerts": {1: EXAMPLE_ASOF.isoformat()}},
                )

    def test_time_order_in_explanation(self):
        e = {
            "id": 1,
            "level": "Высокий",
            "source": "ru_cbr",
            "seen": EXAMPLE_ASOF.isoformat(),
            "bootstrap": 0,
            "body": {
                "title": "Публикация",
                "url": "https://www.cbr.ru/",
                "published": EXAMPLE_ASOF.isoformat(),
                "effective": "",
            },
        }
        out = comparisons(self.fin, {"events": [e], "quotes": []}, [], EXAMPLE_ASOF)
        self.assertTrue(any("после начала" in x["detail"] for x in out))

    def test_night_zero_revenue(self):
        night = EXAMPLE_ASOF.replace(hour=0)
        f = finance(self.rows, night)
        self.assertTrue(
            all(
                r["actual"]["revenue"] == 0 and r["actual"]["margin_pct"] is None
                for r in f["segments"]
            )
        )
        self.assertGreater(f["forecast"]["today"]["values"]["revenue"], 0)


class MonitorTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "monitor.sqlite"
        self.db = connect(self.path)
        self.addCleanup(self.db.close)
        self.src = BY_ID["ru_cbr"]

    def add(self, title, at):
        with self.db:
            ingest(self.db, self.src, rss(title), at)

    def test_idempotence_revisions_ack_and_point_in_time(self):
        self.add("Цифровые валюты", T0)
        self.add("Цифровые валюты", T0)
        self.add("Криптовалюты ABCEX", T1)
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM versions").fetchone()[0], 2
        )
        before = snapshot(self.path, datetime.fromisoformat(T0))
        self.assertEqual(before["total"], 1)
        self.assertNotEqual(before["events"][0]["level"], "Высокий")
        after = snapshot(self.path, datetime.fromisoformat(T1))
        self.assertEqual(after["events"][0]["level"], "Высокий")
        with self.db:
            self.db.execute(
                "UPDATE alerts SET ack=?,reviewer='test' WHERE id=?",
                ("2026-12-03T11:00:00+00:00", after["events"][0]["id"]),
            )
        self.assertEqual(snapshot(self.path, datetime.fromisoformat(T1))["total"], 1)
        self.assertEqual(
            snapshot(self.path, datetime.fromisoformat("2026-12-03T12:00:00+00:00"))[
                "total"
            ],
            0,
        )
        self.assertEqual(before["health"][0]["attempt"], T0)

    def test_generic_title_and_full_text(self):
        self.add("Изменения в приложении", T0)
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM alerts").fetchone()[0], 0
        )
        with patch("briefing.operations.fulltext.utcnow", return_value=T1):
            enrich(self.db, 2, reader=lambda _: "В приложении упомянута ABCEX.")
        self.assertEqual(snapshot(self.path, datetime.fromisoformat(T0))["total"], 0)
        self.assertEqual(
            snapshot(self.path, datetime.fromisoformat(T1))["events"][0]["level"],
            "Высокий",
        )

    def test_archive_cannot_overwrite_current(self):
        self.add("Цифровые валюты", T0)
        with self.db:
            ingest(self.db, self.src, rss("Старая версия"), T1, archive=True)
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM versions").fetchone()[0], 1
        )
        self.assertEqual(
            self.db.execute("SELECT success FROM health").fetchone()[0], T0
        )

    def test_order_book_depth_and_stale_reference(self):
        q = quote(
            BY_ID["yobit"], b'{"usdt_rur":{"bids":[[92,1],[90,999]],"asks":[[95,1]]}}'
        )
        self.assertAlmostEqual(q["sell_vwap"], 90.002)
        self.assertIsNone(q["buy_vwap"])
        m = market([dict(q, source="yobit", seen=T0)], datetime.fromisoformat(T1))
        self.assertEqual(m["direct"], {})
        with self.assertRaises(ValueError):
            quote(BY_ID["coinbase"], b'{"bid":3,"ask":1}')

    def test_ru_discovery_date_and_canonical_link(self):
        raw = rss("Закон").replace(
            b"https://www.cbr.ru/item",
            b"http://publication.pravo.gov.ru/document/0001202612030021",
        )
        item = documents(BY_ID["pravo_president"], raw)[0]
        self.assertEqual(item["published"], "2026-12-03")
        self.assertTrue(item["url"].startswith("https://publication.pravo.gov.ru/"))
