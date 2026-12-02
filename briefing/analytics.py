"""Сводка и прогноз по последовательным полным неделям."""
from collections import Counter
from datetime import timedelta
from statistics import mean, median
from .metrics import METRICS, metric_value, number


def predict(history):
    """Два прогноза следующей недели: последнее значение и МНК по номеру недели."""
    x_mean = (len(history) - 1) / 2
    y_mean = mean(history)
    numerator = sum((x - x_mean) * (y - y_mean) for x, y in enumerate(history))
    denominator = sum((x - x_mean) ** 2 for x in range(len(history)))
    slope = numerator / denominator
    trend = y_mean + slope * (len(history) - x_mean)
    return {"last": history[-1], "trend": max(0, round(trend))}


def forecast(weeks):
    tickets = [int(week["values"]["tickets"]) for week in weeks]
    checks = []
    # Выбираем метод на четырёх неделях. Последняя неделя остаётся для отдельной проверки.
    for i in range(len(weeks) - 5, len(weeks)):
        predictions = predict(tickets[:i])
        checks.append({"week": weeks[i]["week"], "actual": tickets[i], **predictions})
    errors = {}
    for method in ["last", "trend"]:
        errors[method] = mean(abs(row[method] - row["actual"]) for row in checks[:-1])
    selected = min(errors, key=errors.get)
    holdout = checks[-1]
    return {"method": selected, "estimate": predict(tickets)[selected], "mae": errors,
            "checks": checks, "holdout_error": abs(holdout[selected] - holdout["actual"])}


def changes(weeks):
    results = {}
    for key, spec in METRICS.items():
        values = [week["values"][key] for week in weeks]
        previous, current = values[-2:]
        history = [value for value in values[-9:-1] if value is not None]
        reference = median(history) if history else None
        delta = relative = deviation = None
        new = False
        if current is not None and previous is not None:
            delta = current - previous
            if previous:
                relative = delta / previous * 100
            new = previous == 0 and current > 0 and not spec.denominator
        if current is not None and reference is not None:
            if spec.denominator:
                deviation = current - reference
            elif reference:
                deviation = (current - reference) / reference * 100
        step = delta if spec.denominator else relative
        exceeded = step is not None and abs(step) >= spec.threshold
        unusual = deviation is not None and abs(deviation) >= spec.threshold
        results[key] = {"previous": previous, "current": current, "delta": delta,
                        "relative": relative, "median": reference, "deviation": deviation,
                        "flag": bool(exceeded or unusual or new), "threshold": spec.threshold}
    return results


def find_cases(metrics):
    cases = []
    def add(key, title, evidence, check):
        cases.append({"id": key, "title": title, "metrics": evidence, "check": check})

    volume, fees, rate = (metrics[k] for k in ("volume", "fees", "yield_bps"))
    if (volume["delta"] or 0) > 0 and (fees["delta"] or 0) < 0 and rate["flag"]:
        add("mix", "Оборот вырос, а торговые комиссии снизились",
            ["volume", "fees", "yield_bps"],
            "Как изменились доли оборота по тарифам и торговым парам?")
    late, contacts = metrics["late_share"], metrics["ticket_share"]
    if (late["delta"] or 0) >= late["threshold"] and (contacts["delta"] or 0) >= contacts["threshold"]:
        add("service", "Одновременно выросли доли долгих выводов и обращений о выводах",
            ["late_share", "ticket_share"],
            "Совпадают ли даты задержек и обращений по отдельным каналам вывода?")
    covered = {key for case in cases for key in case["metrics"]}
    for key, result in metrics.items():
        if result["flag"] and key not in covered:
            add(key, METRICS[key].name + " за пределами порога", [key],
                "В каких днях и сегментах сосредоточено отклонение?")
    return cases


def analyze(days, sources, as_of, contract):
    weeks = []
    monday = as_of - timedelta(days=90)
    for n in range(13):
        start = monday + timedelta(weeks=n)
        totals = Counter()
        for i in range(7):
            totals.update(days[start + timedelta(days=i)])
        values = {}
        for key, spec in METRICS.items():
            value = metric_value(spec, totals)
            values[key] = float(value) if value is not None else None
        weeks.append({"week": start.isoformat(), "values": values})
    metrics = changes(weeks)
    return {"as_of": as_of.isoformat(), "scope": contract["scope"], "timezone": contract["timezone"],
            "sources": sources, "weeks": weeks, "metrics": metrics,
            "cases": find_cases(metrics), "forecast": forecast(weeks)}


def fact_line(key, fact):
    spec = METRICS[key]
    return (f"{spec.name}: {number(fact['previous'], 2)} → {number(fact['current'], 2)} "
            f"{spec.unit} (предыдущая → отчётная неделя).")
