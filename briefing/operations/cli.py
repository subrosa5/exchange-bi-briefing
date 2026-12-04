"""Одновременный срез бизнес-показателей, доступных внешних событий и проверок."""

import argparse
import csv
import json
import os
import sqlite3
from contextlib import closing
from ..narrative import MODEL
import tempfile
from datetime import datetime
from pathlib import Path
from uuid import uuid4
from ..output import write_csv
from .context import market, priorities, scenario, comparisons, load_own
from .display import render_daily
from .finance import EXAMPLE_ASOF, LABELS, TZ, example, finance
from .monitor import snapshot
from .sources import timestamp


def daily(argv):
    p = argparse.ArgumentParser(description=__doc__)
    source = p.add_mutually_exclusive_group()
    source.add_argument(
        "--database", type=Path, help="SQLite с представлением bi_hourly_operations"
    )
    source.add_argument("--input", type=Path, help="Почасовые агрегаты CSV")
    p.add_argument("--as-of", type=timestamp, help="ISO-дата и время с часовым поясом")
    p.add_argument(
        "--db", type=Path, help="Архив источников, собранный командой monitor"
    )
    p.add_argument("--llm", choices=["rules", "live"], default="rules")
    p.add_argument("--model", default=MODEL)
    p.add_argument("--port", type=int, default=11434)
    p.add_argument(
        "--own-quotes", type=Path, help="Котировки для клиента USDT/RUB за тот же объём"
    )
    p.add_argument(
        "--scenario", type=Path, help="Параметры сценария, согласованные с владельцем"
    )
    p.add_argument("--out", type=Path, default=Path("output/daily"))
    args = p.parse_args(argv)
    asof = args.as_of or (
        datetime.now(TZ) if args.input or args.database else EXAMPLE_ASOF
    )
    if args.input:
        with args.input.open(encoding="utf-8-sig", newline="") as file:
            fin = finance(csv.DictReader(file), asof)
    elif args.database:
        with closing(
            sqlite3.connect(args.database.resolve().as_uri() + "?mode=ro", uri=True)
        ) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            fin = finance(
                db.execute(
                    "SELECT hour_start,available_at,segment,clients,deals,turnover,fees,spread,cost FROM bi_hourly_operations"
                ),
                asof,
            )
    else:
        fin = finance(example(asof), asof)
    synthetic = not args.input and not args.database
    ext = (
        snapshot(args.db, asof)
        if args.db
        else {"health": [], "events": [], "quotes": [], "total": 0}
    )
    prices = market(ext["quotes"], asof)
    signals = priorities(fin, ext, asof)
    fin["comparisons"] = comparisons(
        fin, ext, load_own(args.own_quotes, asof) if args.own_quotes else [], asof
    )
    if args.llm == "live":
        from .ai import explain

        fin["ai"] = explain(fin, signals, args.model, args.port)
    adjusted = scenario(fin, args.scenario, ext) if args.scenario else {}
    output = args.out.resolve()
    runs = output / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=runs) as temp:
        stage = Path(temp) / "release"
        stage.mkdir()
        (stage / "report.html").write_text(
            render_daily(fin, ext, prices, signals, adjusted, synthetic),
            encoding="utf-8",
        )
        exported = {k: v for k, v in fin.items() if k != "daily"}
        exported.update(
            priorities=signals, market=prices, scenario=adjusted, synthetic=synthetic
        )
        (stage / "daily.json").write_text(
            json.dumps(exported, ensure_ascii=False, indent=2, allow_nan=False),
            encoding="utf-8",
        )
        rows = []
        for h, f in fin["forecast"].items():
            for k in LABELS:
                rows.append(
                    [
                        asof.isoformat(),
                        h,
                        k,
                        f["values"][k],
                        f["method"],
                        (f["holdout"] or {}).get(k),
                        adjusted["values"][h][k] if adjusted else None,
                    ]
                )
        write_csv(
            stage / "forecast.csv",
            [
                "as_of",
                "horizon",
                "metric",
                "estimate",
                "method",
                "holdout_absolute_error",
                "scenario",
            ],
            rows,
        )
        write_csv(
            stage / "priorities.csv",
            ["rank", "segment_or_source", "title", "owner", "basis", "next_check"],
            [
                [s[k] for k in ("rank", "area", "title", "owner", "reason", "check")]
                for s in signals
            ],
        )
        import hashlib

        digest = hashlib.sha256()
        for f in sorted(stage.iterdir()):
            digest.update(f.read_bytes())
        release = runs / digest.hexdigest()[:20]
        try:
            stage.rename(release)
        except OSError:
            if not release.is_dir():
                raise
        pointer = output / (".current-" + uuid4().hex)
        try:
            pointer.symlink_to(release.relative_to(output), target_is_directory=True)
            os.replace(pointer, output / "current")
        finally:
            pointer.unlink(missing_ok=True)
    print(output / "current" / "report.html")
