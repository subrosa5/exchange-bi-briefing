import csv
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy
from datetime import date
from pathlib import Path
from unittest.mock import patch

from briefing.analytics import analyze, forecast
from briefing.inputs import load, load_contract
from briefing.metrics import METRICS, metric_value
from briefing.narrative import MODEL, prepare, validate
from briefing.output import publish
from briefing.render import render

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "examples"
AS_OF = date(2026, 11, 29)


class PipelineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.contract = load_contract(DEMO / "contract.json")
        self.days, self.sources = load(self.contract, DEMO / "exports", None, AS_OF)
        self.report = analyze(self.days, self.sources, AS_OF, self.contract)
        self.note = prepare(self.report, "demo", MODEL, 11434, DEMO / "demo-llm.json")

    def test_weekly_facts_and_weighted_rates(self):
        self.assertEqual(self.report["metrics"]["volume"]["current"], 4396762)
        self.assertAlmostEqual(self.report["metrics"]["late_share"]["current"], 565 / 6066 * 100)
        self.assertEqual(self.report["metrics"]["tickets"]["current"], 902)
        self.assertIsNone(metric_value(METRICS["late_share"], {"requests": 0, "late": 0}))
        self.assertTrue({"mix", "service"}.issubset({c["id"] for c in self.report["cases"]}))

    def test_final_week_does_not_influence_selection(self):
        weeks = deepcopy(self.report["weeks"])
        weeks[-1]["values"]["tickets"] += 5000
        changed = forecast(weeks)
        original = self.report["forecast"]
        self.assertEqual(changed["method"], original["method"])
        self.assertEqual(changed["mae"], original["mae"])
        self.assertEqual(changed["checks"][-1]["trend"], original["checks"][-1]["trend"])
        self.assertNotEqual(changed["holdout_error"], original["holdout_error"])

    def test_snapshot_is_tied_to_data(self):
        self.assertIn("сохранённый", self.note["origin"])
        self.assertTrue(self.note["summary"])
        changed = deepcopy(self.report)
        changed["metrics"]["volume"]["current"] += 1
        note = prepare(changed, "demo", MODEL, 11434, DEMO / "demo-llm.json")
        self.assertTrue(note["origin"].startswith("Правила"))

    def test_rejects_wrong_llm_reference(self):
        with self.assertRaises(ValueError):
            validate([{"id": "missing", "question": "Что стоит проверить дополнительно?"}], self.report["cases"])

    def test_sqlite_and_files_agree(self):
        db = self.tmp / "bi.sqlite"
        connection = sqlite3.connect(db)
        try:
            for src in self.contract["sources"]:
                with (DEMO / "exports" / src["file"]).open(encoding="utf-8-sig", newline="") as file:
                    reader = csv.reader(file)
                    cols = next(reader)
                    definitions = ", ".join(f'"{c}" TEXT' for c in cols)
                    connection.execute(f"CREATE TABLE {src['view']} ({definitions})")
                    marks = ", ".join("?" for _ in cols)
                    connection.executemany(f"INSERT INTO {src['view']} VALUES ({marks})", reader)
            connection.commit()
        finally:
            connection.close()
        days, sources = load(self.contract, None, db, AS_OF)
        self.assertEqual(days, self.days)
        self.assertEqual(sources["late"]["file"], "bi_payments_daily")

    def test_xlsx_agrees_with_csv(self):
        try:
            from openpyxl import Workbook
        except ImportError:
            self.skipTest("Дополнительный Excel-адаптер требует openpyxl.")
        shutil.copytree(DEMO / "exports", self.tmp / "exports")
        src = self.contract["sources"][0]
        book = Workbook()
        with (DEMO / "exports" / src["file"]).open(encoding="utf-8-sig", newline="") as file:
            for row in csv.reader(file):
                book.active.append(row)
        src["file"] = "trading.xlsx"
        book.save(self.tmp / "exports" / src["file"])
        self.assertEqual(load(self.contract, self.tmp / "exports", None, AS_OF)[0], self.days)

    def test_bad_batch_preserves_published_release(self):
        out = self.tmp / "out"
        before = publish(out, self.report, self.days, self.note, True).resolve()
        self.assertEqual(publish(out, self.report, self.days, self.note, True).resolve(), before)
        exports = self.tmp / "broken"
        shutil.copytree(DEMO / "exports", exports)
        file = exports / "payments.csv"
        header, *rows = file.read_text(encoding="utf-8-sig").splitlines()
        for case, values in [("отсутствуют дни", rows[:-1]), ("дата повторяется", rows + [rows[-1]]),
                             ("превышает", [*rows[:-1], "2026-11-29,10,11"])]:
            file.write_text("\n".join([header, *values]), encoding="utf-8")
            cmd = [sys.executable, str(ROOT / "run.py"), "--input", str(exports),
                   "--as-of", str(AS_OF), "--out", str(out)]
            run = subprocess.run(cmd, capture_output=True, text=True)
            self.assertNotEqual(run.returncode, 0)
            self.assertIn(case, run.stderr)
            self.assertEqual((out / "current" / "report.html").resolve(), before)

    def test_failure_during_export_preserves_release(self):
        out = self.tmp / "out"
        initial = publish(out, self.report, self.days, self.note, True).resolve()
        with patch("briefing.output.export", side_effect=ValueError("test")):
            with self.assertRaises(ValueError):
                publish(out, self.report, self.days, self.note, True)
        self.assertEqual((out / "current" / "report.html").resolve(), initial)

    def test_report_contains_evidence_for_every_metric(self):
        html = render(self.report, self.days, self.note, True)
        for key in METRICS:
            self.assertIn(f"id='m-{key}'", html)
        self.assertIn("Отдельная проверка", html)
        self.assertIn("СИНТЕТИЧЕСКИЕ ДАННЫЕ", html)


if __name__ == "__main__":
    unittest.main()
