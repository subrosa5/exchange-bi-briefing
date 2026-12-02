"""Публикация целого выпуска и CSV-витрин для BI."""
import csv
import hashlib
import json
import os
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from .metrics import METRICS
from .render import render


def write_csv(path, columns, rows):
    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.writer(file)
        writer.writerow(columns)
        writer.writerows(rows)


def export(folder, report, days, note, demo):
    cutoff = report["as_of"]
    (folder / "report.html").write_text(render(report, days, note, demo), encoding="utf-8")
    (folder / "analysis.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    (folder / "briefing.json").write_text(json.dumps(note, ensure_ascii=False, indent=2), encoding="utf-8")
    observations = []
    for day, values in sorted(days.items()):
        for field, value in sorted(values.items()):
            origin = report["sources"][field]
            observations.append([day, field, value, origin["source"], origin["file"], origin["column"]])
    write_csv(folder / "observations.csv", ["day", "field", "value", "source", "object", "column"], observations)
    weekly = []
    for week in report["weeks"]:
        for key, value in week["values"].items():
            weekly.append([week["week"], key, METRICS[key].name, METRICS[key].unit, value])
    write_csv(folder / "weekly_kpis.csv", ["week_start", "metric", "name", "unit", "value"], weekly)
    write_csv(folder / "signals.csv", ["as_of", "metric", "previous", "current", "median8", "flag"],
              [[cutoff, key, item["previous"], item["current"], item["median"], int(item["flag"])]
               for key, item in report["metrics"].items()])
    f = report["forecast"]
    write_csv(folder / "forecast.csv", ["as_of", "week_start", "metric", "estimate", "method", "selection_mae", "holdout_abs_error"],
              [[cutoff, date.fromisoformat(cutoff) + timedelta(days=1), "tickets", f["estimate"],
                f["method"], f["mae"][f["method"]], f["holdout_error"]]])
    cases = {case["id"]: case for case in report["cases"]}
    lines = []
    if note["summary"]:
        lines.append([cutoff, note["origin"], "Резюме модели", note["summary"], "", "|".join(note["refs"])])
    for item in note["items"]:
        case = cases[item["id"]]
        lines.append([cutoff, note["origin"], case["title"], item["implication"], item["question"], "|".join(case["metrics"])])
    for item in note["exploration"]:
        lines.append([cutoff, note["origin"], "Дополнительная проверка", "", item["question"], "|".join(item["metrics"])])
    write_csv(folder / "briefing.csv", ["as_of", "origin", "observation", "implication", "question", "metric_ids"], lines)


def publish(output, report, days, note, demo):
    runs = output / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=runs, prefix=".build-") as tmp:
        staged = Path(tmp) / "release"
        staged.mkdir()
        export(staged, report, days, note, demo)
        digest = hashlib.sha256()
        for file in sorted(staged.iterdir()):
            digest.update(file.name.encode())
            digest.update(file.read_bytes())
        version = runs / digest.hexdigest()[:20]
        try:
            staged.rename(version)
        except OSError:
            if not version.is_dir():
                raise
        # Ссылка заменяется одним вызовом. Незавершённый выпуск не становится текущим.
        link = output / (".current-" + uuid4().hex)
        try:
            link.symlink_to(version.relative_to(output), target_is_directory=True)
            os.replace(link, output / "current")
        finally:
            link.unlink(missing_ok=True)
    return output / "current" / "report.html"
