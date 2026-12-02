"""Создать три воспроизводимые вымышленные выгрузки. Скачок задан сценарием."""
import csv
import random
from datetime import date, timedelta
from pathlib import Path

TARGET = Path(__file__).resolve().parents[1] / "examples" / "exports"


def main():
    rng = random.Random(21)
    first = date(2026, 8, 31)
    trading, payments, support = [], [], []
    for day in range(91):
        current = first + timedelta(days=day)
        week = day // 7
        last_week = week == 12
        weekday = current.weekday()
        volume = 490_000 + week * 4_000 + rng.randint(-18_000, 18_000)
        if weekday >= 5:
            volume -= 65_000
        if last_week:
            volume += 110_000
        rate = 0.0007 if last_week else 0.0010
        fees = round(volume * rate, 2)
        requests = 790 + week * 6 + rng.randint(-40, 40)
        late = round(requests * (0.093 if last_week else 0.029) + rng.randint(-3, 3))
        tickets = 80 + week * 2 + rng.randint(-6, 6)
        withdrawal = 14 + rng.randint(-3, 3)
        if last_week:
            tickets += 26
            withdrawal += 26
        trading.append([current, volume, fees])
        payments.append([current, requests, late])
        support.append([current, tickets, withdrawal])
    TARGET.mkdir(parents=True, exist_ok=True)
    for name, headers, rows in [
        ("trading", ["День", "Оборот USDT", "Комиссии USDT"], trading),
        ("payments", ["date", "requested", "over_60m"], payments),
        ("support", ["Дата UTC", "Все обращения", "Вопрос о выводе"], support),
    ]:
        with (TARGET / f"{name}.csv").open("w", encoding="utf-8-sig", newline="") as file:
            writer = csv.writer(file, lineterminator="\n")
            writer.writerow(headers)
            writer.writerows(rows)


if __name__ == "__main__":
    main()
