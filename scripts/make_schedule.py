"""Печатает задание launchd для финансовых выпусков и мониторинга на Mac."""

import argparse
import plistlib
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--mode", choices=["weekly", "daily", "monitor"], default="weekly"
    )
    parser.add_argument("--contract", type=Path, help="Контракт еженедельной сводки")
    parser.add_argument("--input", type=Path)
    parser.add_argument(
        "--db", type=Path, help="Архив публичных источников оперативной сводки"
    )
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--llm", choices=["rules", "live"], default="live")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    command = [sys.executable, str(root / "run.py")]
    out = args.out.resolve()
    if args.mode != "monitor" and not args.input:
        parser.error("Для финансового выпуска укажите --input.")
    if args.mode == "weekly":
        if not args.contract or args.db:
            parser.error(
                "Для weekly укажите --contract. Параметр --db относится к daily."
            )
        command.extend(
            ["--contract", str(args.contract.resolve()), "--last-complete-week"]
        )
        schedule = {"StartCalendarInterval": {"Weekday": 1, "Hour": 9, "Minute": 0}}
    elif args.mode == "daily":
        if args.contract:
            parser.error("Параметр --contract используется в еженедельной сводке.")
        command.append("daily")
        if args.db:
            command.extend(["--db", str(args.db.resolve())])
        schedule = {"RunAtLoad": True, "StartInterval": 900}
    else:
        if args.input or args.contract:
            parser.error(
                "Мониторинг обращается к публичным источникам. Для него достаточно --out и при необходимости --db."
            )
        database = args.db.resolve() if args.db else out / "monitor.sqlite"
        command.extend(
            [
                "monitor",
                "--db",
                str(database),
                "--report",
                str(out / "monitor.html"),
                "--notify-mac",
            ]
        )
        schedule = {"RunAtLoad": True, "StartInterval": 300}
    if args.mode != "monitor":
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
    if args.mode == "monitor":
        # launchd не наследует интерактивный PATH. Обеспечиваем доступ к установленному Poppler.
        import shutil

        pdf = shutil.which("pdftotext")
        path = "/usr/bin:/bin:/usr/sbin:/sbin"
        if pdf:
            path = str(Path(pdf).parent) + ":" + path
        job["EnvironmentVariables"] = {"PATH": path}
        job["Umask"] = 0o077
    sys.stdout.buffer.write(plistlib.dumps(job, sort_keys=False))


if __name__ == "__main__":
    main()
