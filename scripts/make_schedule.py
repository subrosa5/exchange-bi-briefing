"""Печатает задание launchd для финансового выпуска на Mac."""

import argparse
import plistlib
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["weekly", "daily"], default="weekly")
    parser.add_argument("--contract", type=Path, help="Контракт еженедельной сводки")
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument(
        "--db", type=Path, help="Архив публичных источников оперативной сводки"
    )
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--llm", choices=["rules", "live"], default="live")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    command = [sys.executable, str(root / "run.py")]
    if args.mode == "weekly":
        if not args.contract or args.db:
            parser.error(
                "Для weekly укажите --contract. Параметр --db относится к daily."
            )
        command.extend(
            ["--contract", str(args.contract.resolve()), "--last-complete-week"]
        )
        schedule = {"StartCalendarInterval": {"Weekday": 1, "Hour": 9, "Minute": 0}}
    else:
        if args.contract:
            parser.error("Параметр --contract используется в еженедельной сводке.")
        command.append("daily")
        if args.db:
            command.extend(["--db", str(args.db.resolve())])
        schedule = {"RunAtLoad": True, "StartInterval": 900}
    out = args.out.resolve()
    command.extend(
        ["--input", str(args.input.resolve()), "--out", str(out), "--llm", args.llm]
    )
    job = {
        "Label": "local.exchange-bi-briefing." + args.mode,
        "ProgramArguments": command,
        **schedule,
        "StandardOutPath": str(out / (args.mode + ".log")),
        "StandardErrorPath": str(out / (args.mode + "-error.log")),
    }
    sys.stdout.buffer.write(plistlib.dumps(job, sort_keys=False))


if __name__ == "__main__":
    main()
