"""Печатает plist для еженедельного запуска на Mac с абсолютными путями этого проекта."""
import argparse
import plistlib
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--contract", type=Path, required=True)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--llm", choices=["rules", "live"], default="live")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    command = [sys.executable, str(root / "run.py"), "--input", str(args.input.resolve()),
               "--contract", str(args.contract.resolve()), "--out", str(args.out.resolve()),
               "--last-complete-week", "--llm", args.llm]
    job = {"Label": "local.exchange-bi-briefing.weekly", "ProgramArguments": command,
           "StartCalendarInterval": {"Weekday": 1, "Hour": 9, "Minute": 0},
           "StandardOutPath": str(args.out.resolve() / "weekly.log"),
           "StandardErrorPath": str(args.out.resolve() / "weekly-error.log")}
    sys.stdout.buffer.write(plistlib.dumps(job, sort_keys=False))


if __name__ == "__main__":
    main()
