"""Создать управленческую записку из BI-выгрузок или SQLite на macOS."""
import argparse
import sqlite3
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
from briefing.analytics import analyze
from briefing.inputs import load, load_contract
from briefing.narrative import MODEL, prepare
from briefing.output import publish

ROOT = Path(__file__).resolve().parent


def main():
    if sys.argv[1:2] == ["backfill"]:
        from briefing.operations.backfill import main as backfill
        return backfill(sys.argv[2:])
    if sys.argv[1:2] == ["daily"]:
        from briefing.operations.cli import daily
        return daily(sys.argv[2:])
    if sys.argv[1:2] == ["monitor"]:
        from briefing.operations.monitor import main as monitor
        return monitor(sys.argv[2:])
    parser = argparse.ArgumentParser(description=__doc__, epilog="Дополнительные команды: daily --help, monitor --help, backfill --help.")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--input", type=Path, help="Папка с CSV/XLSX")
    source.add_argument("--database", type=Path, help="SQLite, открывается только на чтение")
    parser.add_argument("--contract", type=Path, default=ROOT / "examples/contract.json")
    period = parser.add_mutually_exclusive_group()
    period.add_argument("--as-of", type=date.fromisoformat, help="Последнее полное воскресенье в формате YYYY-MM-DD")
    period.add_argument("--last-complete-week", action="store_true", help="Предыдущее закончившееся воскресенье")
    parser.add_argument("--llm", choices=["demo", "live", "rules"], default="demo",
                        help="Сохранённый демоответ, новая генерация Ollama или только правила")
    parser.add_argument("--model", default=MODEL)
    parser.add_argument("--port", type=int, default=11434, help="Порт Ollama на 127.0.0.1")
    parser.add_argument("--out", type=Path, default=ROOT / "output")
    args = parser.parse_args()
    demo = args.input is None and args.database is None
    if not demo and not (args.as_of or args.last_complete_week):
        parser.error("Для своей выгрузки укажи --as-of или --last-complete-week.")
    contract = load_contract(args.contract)
    as_of = args.as_of or date(2026, 11, 29)
    if args.last_complete_week:
        today = datetime.now(ZoneInfo(contract["timezone"])).date()
        as_of = today - timedelta(days=today.weekday() + 1)
    days, sources = load(contract, args.input or ROOT / "examples/exports", args.database, as_of)
    report = analyze(days, sources, as_of, contract)
    mode = "rules" if args.llm == "demo" and not demo else args.llm
    note = prepare(report, mode, args.model, args.port, ROOT / "examples/demo-llm.json")
    path = publish(args.out.resolve(), report, days, note, demo)
    print(f"{note['origin']}\n{path}")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, sqlite3.Error) as error:
        sys.exit(f"Выпуск не опубликован. {error}")
