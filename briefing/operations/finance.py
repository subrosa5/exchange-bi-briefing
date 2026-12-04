"""Почасовой финансовый учёт и прогноз по известным на срезе данным."""

import math
import random
from collections import defaultdict
from datetime import datetime, time, timedelta
from statistics import mean
from zoneinfo import ZoneInfo
from .sources import timestamp

TZ = ZoneInfo("Europe/Moscow")
FIELDS = ("clients", "deals", "turnover", "fees", "spread", "cost")
LABELS = {
    "clients": "Клиентский поток",
    "deals": "Продажи, сделок",
    "turnover": "Оборот",
    "fees": "Торговые комиссии",
    "spread": "Реализованный спред",
    "cost": "Прямые расходы",
    "revenue": "Выручка",
    "margin": "Маржа",
    "margin_pct": "Маржа к выручке",
}
EXAMPLE_ASOF = datetime(2026, 12, 3, 14, 0, tzinfo=TZ)


def totals(parts):
    result = dict.fromkeys(FIELDS, 0.0)
    for part in parts:
        for key in FIELDS:
            result[key] += part[key]
    return result


def derived(base):
    rev = base["fees"] + base["spread"]
    margin = rev - base["cost"]
    return dict(
        base,
        revenue=rev,
        margin=margin,
        margin_pct=100 * margin / rev if rev > 0 else None,
    )


def example(asof=EXAMPLE_ASOF):
    rng = random.Random(21)
    first = asof.astimezone(TZ).date() - timedelta(days=120)
    end = asof.astimezone(TZ).replace(minute=0, second=0, microsecond=0)
    hour = datetime.combine(first, time(), TZ)
    while hour < end:
        for index, segment in enumerate(("Спот", "Онлайн-обмен", "Офисы")):
            active = 1.0 if 8 <= hour.hour < 21 else 0.30
            load = (
                (1 - 0.11 * (hour.weekday() > 4))
                * active
                * (1 + 0.0015 * (hour.date() - first).days)
            )
            clients = round((52 - 9 * index) * load * rng.uniform(0.91, 1.10))
            if (
                hour.date() == end.date()
                and segment == "Онлайн-обмен"
                and hour.hour >= 8
            ):
                clients = round(clients * 0.61)
            deals = round(clients * (0.72 - index * 0.04) * rng.uniform(0.96, 1.03))
            vol = round(deals * (15800 + index * 1100) * rng.uniform(0.95, 1.05), 2)
            fees = round(vol * (0.0011 if index == 0 else 0.00045), 2)
            spread = round(vol * (0 if index == 0 else 0.0082), 2)
            cost = round(vol * (0.00036 if index == 0 else 0.0039), 2)
            yield dict(
                hour_start=hour.isoformat(),
                available_at=(hour + timedelta(hours=1)).isoformat(),
                segment=segment,
                clients=clients,
                deals=deals,
                turnover=vol,
                fees=fees,
                spread=spread,
                cost=cost,
            )
        hour += timedelta(hours=1)


def load_hours(rows, asof):
    cutoff = asof.astimezone(TZ).replace(minute=0, second=0, microsecond=0)
    first_day = cutoff.date() - timedelta(days=120)
    data = defaultdict(dict)
    for i, r in enumerate(rows, 2):
        try:
            hour = timestamp(r["hour_start"]).astimezone(TZ)
            if hour >= cutoff or hour.date() < first_day:
                continue
            available = timestamp(r["available_at"])
            if available > asof:
                continue
            if (
                hour.minute
                or hour.second
                or hour.microsecond
                or available < hour + timedelta(hours=1)
            ):
                raise ValueError("ожидался закрытый час")
            seg = r["segment"].strip()
            if not seg or seg in data[hour]:
                raise ValueError("пустой сегмент или повтор строки")
            values = {k: float(r[k]) for k in FIELDS}
            if not all(math.isfinite(v) for v in values.values()):
                raise ValueError("нечисловая величина")
            for key in ("deals", "clients", "turnover", "cost"):
                if values[key] < 0 or (
                    key in ("deals", "clients") and not values[key].is_integer()
                ):
                    raise ValueError("недопустимое значение " + key)
            data[hour][seg] = (values, available)
        except (ValueError, TypeError, KeyError) as e:
            raise ValueError(f"Финансы, строка {i}: {e}") from e
    segments = sorted({s for row in data.values() for s in row})
    if not segments:
        raise ValueError("Нет финансовых данных на момент среза")
    hour = datetime.combine(first_day, time(), TZ)
    while hour < cutoff:
        missing = set(segments) - data.get(hour, {}).keys()
        if missing:
            raise ValueError(
                f"Неполная выгрузка: {hour.isoformat()}, {', '.join(sorted(missing))}"
            )
        hour += timedelta(hours=1)
    return data, segments, cutoff


def averages(parts):
    rows = list(parts)
    return {k: mean(r[k] for r in rows) for k in FIELDS}


def decomposition(old, new):
    a, b = derived(old), derived(new)
    if not all(x[k] > 0 for x in (a, b) for k in ("deals", "turnover")):
        return None
    size0 = a["turnover"] / a["deals"]
    size1 = b["turnover"] / b["deals"]
    rate0 = a["revenue"] / a["turnover"]
    rate1 = b["revenue"] / b["turnover"]
    return {
        "Число сделок": (b["deals"] - a["deals"]) * size0 * rate0,
        "Средний чек": b["deals"] * (size1 - size0) * rate0,
        "Доход на рубль оборота": b["turnover"] * (rate1 - rate0),
        "Прямые расходы": a["cost"] - b["cost"],
    }


def forecast_at(days, day, segment, method):
    """Профиль четырёх одинаковых дней недели и проверяемая поправка по текущему дню."""
    now = days[day][segment][0]
    baseline = averages(
        days[day - timedelta(days=i * 7)][segment][0] for i in range(1, 5)
    )
    result = []
    for offset in range(31):
        target = day + timedelta(days=offset)
        refs = []
        prior = target - timedelta(days=7)
        while prior >= day:
            prior -= timedelta(days=7)
        for i in range(4):
            refs.append(days[prior - timedelta(days=7 * i)][segment])
        part = averages(r[1] if offset == 0 else totals(r[:2]) for r in refs)
        for k in FIELDS:
            if method == "adjusted" and baseline[k] > 0:
                ratio = max(-0.45, min(0.45, (now[k] - baseline[k]) / baseline[k]))
                part[k] *= 1 + ratio * (0.5 ** (offset / 4))
        result.append(totals([now, part]) if offset == 0 else part)
    return result


def windows(series):
    return {
        "today": derived(series[0]),
        "tomorrow": derived(series[1]),
        "week": derived(totals(series[1:8])),
        "month": derived(totals(series[1:31])),
    }


def finance(rows, asof):
    data, segments, cut = load_hours(rows, asof)
    days = defaultdict(dict)
    for hour, items in sorted(data.items()):
        for seg, (v, available) in items.items():
            bucket = days[hour.date()].setdefault(
                seg,
                [
                    dict.fromkeys(FIELDS, 0.0),
                    dict.fromkeys(FIELDS, 0.0),
                    available,
                    available,
                ],
            )
            before = hour.hour < cut.hour
            bucket[int(not before)] = totals([bucket[int(not before)], v])
            bucket[2] = max(bucket[2], available)
            if before:
                bucket[3] = max(bucket[3], available)
    day = cut.date()
    if not cut.hour:
        for seg in segments:
            days[day][seg] = [totals([]), totals([]), cut, cut]
    facts = []
    for seg in segments:
        old = averages(days[day - timedelta(days=i * 7)][seg][0] for i in range(1, 5))
        new = days[day][seg][0]
        onset = None
        weak_count = 0
        for hour_index in range(cut.hour):
            hour = datetime.combine(day, time(hour_index), TZ)
            typical = mean(
                data[hour - timedelta(weeks=n)][seg][0]["clients"] for n in range(1, 5)
            )
            if typical >= 5 and data[hour][seg][0]["clients"] < 0.85 * typical:
                weak_count += 1
                if weak_count == 2:
                    onset = (hour - timedelta(hours=1)).isoformat()
                    break
            else:
                weak_count = 0
        facts.append(
            {
                "segment": seg,
                "baseline": derived(old),
                "actual": derived(new),
                "drivers": decomposition(old, new),
                "onset": onset,
            }
        )

    # Backtests only when all training buckets used were available at that historical cut.
    def eligible(origin):
        point = datetime.combine(origin, cut.time(), TZ)
        for n in range(1, 29):
            if any(row[2] > point for row in days[origin - timedelta(days=n)].values()):
                return False
        if cut.hour and any(row[3] > point for row in days[origin].values()):
            return False
        return True

    def project(origin, method):
        groups = {s: forecast_at(days, origin, s, method) for s in segments}
        return groups, windows(
            [totals(group[i] for group in groups.values()) for i in range(31)]
        )

    # Non-overlapping next-30-day outcome between method selection and independent holdout.
    methods = ("seasonal", "adjusted")
    errors = {
        h: {m: [] for m in methods} for h in ("today", "tomorrow", "week", "month")
    }
    holdouts = {}
    for lag in (86, 79, 72, 65, 31):
        origin = day - timedelta(days=lag)
        if not eligible(origin):
            continue
        actual = windows(
            [
                totals(totals(v[:2]) for v in days[origin + timedelta(days=i)].values())
                for i in range(31)
            ]
        )
        for method in methods:
            _, pred = project(origin, method)
            for horizon in errors:
                diff = {
                    k: abs(pred[horizon][k] - actual[horizon][k])
                    if pred[horizon][k] is not None and actual[horizon][k] is not None
                    else None
                    for k in LABELS
                }
                if lag == 31:
                    holdouts[horizon, method] = diff
                else:
                    errors[horizon][method].append(diff["revenue"])
    predictions = {m: project(day, m) for m in methods}
    forecasts = {}
    for horizon, stat in errors.items():
        chosen = (
            min(methods, key=lambda m: mean(stat[m]))
            if stat["seasonal"]
            else "seasonal"
        )
        forecasts[horizon] = {
            "values": predictions[chosen][1][horizon],
            "method": chosen,
            "selection_mae": {m: mean(stat[m]) if stat[m] else None for m in methods},
            "n": len(stat[chosen]),
            "holdout": holdouts.get((horizon, chosen)),
        }
    return {
        "as_of": asof.isoformat(),
        "through": cut.isoformat(),
        "segments": facts,
        "forecast": forecasts,
        "daily": {m: predictions[m][0] for m in methods},
    }
