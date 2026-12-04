"""Вывести в stdout воспроизводимый пример входного CSV оперативного обзора."""

import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from briefing.operations.finance import example

if __name__ == "__main__":
    rows = iter(example())
    first = next(rows)
    writer = csv.DictWriter(sys.stdout, fieldnames=first.keys(), lineterminator="\n")
    writer.writeheader()
    writer.writerow(first)
    writer.writerows(rows)
