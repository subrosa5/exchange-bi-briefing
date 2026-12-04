"""Приоритеты, сопоставимые цены и подтверждённые вручную сценарные допущения."""

import csv
import math
from datetime import date, timedelta
from statistics import median
from .finance import TZ, derived, totals
from ..metrics import number
from .alerts import recent_publication
from .sources import BY_ID, timestamp


def market(quotes, asof):
    prices = {}
    for q in quotes:
        age = (asof - timestamp(q["seen"])).total_seconds()
        if not 0 <= age <= 900:
            continue
        if q["pair"] == "USD/RUB":
            # На праздники справочный курс может сохраняться дольше; указываем дату.
            age_days = (
                asof.astimezone(TZ).date() - date.fromisoformat(q["source_time"])
            ).days
            if not 0 <= age_days <= 7:
                continue
        if q["pair"] == "USDT/RUB" and q["source_time"]:
            if not 0 <= (asof - timestamp(q["source_time"])).total_seconds() <= 900:
                continue
        prices[q["source"]] = q
    usd = [q for q in prices.values() if q["pair"] == "USDT/USD"]
    # При равной дате используем курс Банка России. Источник выбранного ориентира входит в отчёт.
    candidates = [q for q in prices.values() if q["pair"] == "USD/RUB"]
    fx = max(
        candidates,
        key=lambda q: (q["source_time"], q["source"] == "cbr_fx"),
        default=None,
    )
    cross = (
        median([(q["bid"] + q["ask"]) / 2 for q in usd]) * fx["bid"]
        if usd and fx
        else None
    )
    return {
        "direct": {s: q for s, q in prices.items() if q["pair"] == "USDT/RUB"},
        "cross": cross,
        "usd_sources": len(usd),
        "fx_source": fx["source"] if fx else None,
        "fx_date": fx["source_time"] if fx else None,
        "fresh": prices,
    }


def priorities(fin, external, asof):
    cards = []
    for row in fin["segments"]:
        old, new = row["baseline"], row["actual"]
        delta = new["margin"] - old["margin"]
        if (
            old["clients"]
            and new["clients"] < 0.85 * old["clients"]
            or old["margin"] > 0
            and delta < -0.15 * old["margin"]
        ):
            cards.append(
                {
                    "rank": 2,
                    "impact": max(0, -delta),
                    "margin_shortfall_rub": max(0, -delta),
                    "area": row["segment"],
                    "title": "Проверить клиентский поток и маржу",
                    "owner": "Руководитель направления",
                    "reason": f"Клиенты {old['clients']:.0f} → {new['clients']:.0f}. Маржа {number(old['margin'], 0)} → {number(new['margin'], 0)} ₽.",
                    "check": "Проверить доступность канала, изменение числа сделок и среднего чека.",
                }
            )
    for e in external["events"]:
        seen = timestamp(e.get("detected", e["seen"]))
        if e["bootstrap"] and not recent_publication(
            e["body"]["published"], asof, BY_ID[e["source"]].region
        ):
            continue
        if asof - seen > timedelta(days=2):
            continue
        cards.append(
            {
                "rank": 0 if e["level"] == "Высокий" else 3,
                "impact": 0,
                "area": e["source"],
                "alert_id": e["id"],
                "title": e["body"]["title"],
                "owner": "Комплаенс",
                "reason": "Поступила публикация или новая версия, требуется оценка применимости.",
                "check": "Открыть первоисточник, проверить затронутые юрлица, дату применения и зафиксировать решение.",
                "url": e["body"]["url"],
            }
        )
    gaps = []
    for h in external["health"]:
        if (
            h["error"]
            or h["gap"]
            or not h["success"]
            or asof - timestamp(h["success"]) > timedelta(minutes=15)
        ):
            gaps.append(h["source"])
    if gaps:
        cards.append(
            {
                "rank": 1,
                "impact": 0,
                "area": "Покрытие источников",
                "title": "Есть пробелы в мониторинге",
                "owner": "Дежурный аналитик",
                "reason": ", ".join(gaps),
                "check": "Проверить время последнего успешного опроса и закрыть пробел сверкой с официальным архивом.",
            }
        )
    return sorted(cards, key=lambda item: (item["rank"], -item["impact"]))


def scenario(fin, path, external, archive_path=None):
    """Отдельная оценка последствий при согласованных предпосылках, с указанием события."""
    asof = timestamp(fin["as_of"])
    day = asof.astimezone(TZ).date()
    known = {
        "legal:" + str(key): timestamp(seen)
        for key, seen in external.get("known_alerts", {}).items()
    }
    for key, quote in market(external["quotes"], asof)["fresh"].items():
        known["market:" + key] = timestamp(quote["seen"])
    by_segment = {r["segment"]: r for r in fin["segments"]}
    assumptions = []
    with path.open(encoding="utf-8-sig", newline="") as file:
        for i, row in enumerate(csv.DictReader(file), 2):
            start, end = date.fromisoformat(row["from"]), date.fromisoformat(row["to"])
            approved = timestamp(row["approved_at"])
            volume, spread = float(row["volume_pct"]), float(row["spread_bps"])
            if approved > asof:
                continue
            evidence = row["evidence"]
            observed = known.get(evidence)
            if evidence.startswith("market:") and archive_path:
                from .monitor import quote_at

                source = evidence.removeprefix("market:")
                quote = quote_at(archive_path, source, approved)
                if quote and source in market([quote], approved)["fresh"]:
                    observed = timestamp(quote["seen"])
                else:
                    observed = None
            if (
                not row["reviewer"].strip()
                or observed is None
                or observed > approved
                or row["segment"] not in by_segment
                or start > end
                or not math.isfinite(volume)
                or volume < -100
                or not math.isfinite(spread)
            ):
                raise ValueError(
                    f"Сценарий, строка {i}: проверьте основание, период, сегмент и параметры"
                )
            assumptions.append(
                (
                    row["segment"],
                    start,
                    end,
                    volume,
                    spread,
                    evidence + " · " + observed.isoformat()
                    if evidence.startswith("market:")
                    else evidence,
                    row["reviewer"],
                    approved.isoformat(),
                )
            )
    if not assumptions:
        return {}
    result = {}
    for horizon, offsets in {
        "today": range(1),
        "tomorrow": [1],
        "week": range(1, 8),
        "month": range(1, 31),
    }.items():
        model = fin["forecast"][horizon]["method"]
        parts = []
        for seg, series in fin["daily"][model].items():
            for n in offsets:
                current = day + timedelta(days=n)
                matches = [
                    a for a in assumptions if a[0] == seg and a[1] <= current <= a[2]
                ]
                if len(matches) > 1:
                    raise ValueError(
                        "Сценарные допущения перекрываются внутри одного сегмента"
                    )
                base = series[n].copy()
                if matches:
                    _, _, _, volume, spread, _, _, _ = matches[0]
                    actual = by_segment[seg]["actual"] if n == 0 else totals([])
                    remaining = {k: v - actual[k] for k, v in base.items()}
                    changed = {k: v * (1 + volume / 100) for k, v in remaining.items()}
                    changed["spread"] += changed["turnover"] * spread / 10_000
                    base = totals([actual, changed])
                parts.append(base)
        result[horizon] = derived(totals(parts))
    return {"values": result, "assumptions": [[str(v) for v in a] for a in assumptions]}


def comparisons(fin, ext, own_prices, asof):
    """Проверяемые внешние версии, привязанные к первому устойчивому отклонению и направлению."""
    output = []
    quotes = market(ext["quotes"], asof)["direct"]
    for row in fin["segments"]:
        if not row.get("onset"):
            continue
        onset = timestamp(row["onset"])
        seg = row["segment"]
        peers = [
            r["segment"]
            for r in fin["segments"]
            if r["segment"] != seg and not r.get("onset")
        ]
        output.append(
            {
                "area": seg,
                "kind": "Внутреннее сравнение",
                "detail": "Начало серии из двух слабых часов: "
                + onset.strftime("%d.%m %H:%M МСК")
                + ". Сегменты без такой серии: "
                + (", ".join(peers) or "нет")
                + ". Проверить доступность канала, конверсию и состав клиентов.",
            }
        )
        for price in own_prices:
            if price["segment"] != seg:
                continue
            for source, q in quotes.items():
                t = timestamp(price["at"])
                if abs((t - timestamp(q["seen"])).total_seconds()) > 300:
                    continue
                side = price["side"]
                if not q.get("reference_size") or price["size"] != q["reference_size"]:
                    continue
                ref = q["buy_vwap" if side == "buy" else "sell_vwap"]
                if ref is None:
                    continue
                delta = (price["price"] / ref - 1) * 100
                output.append(
                    {
                        "area": seg,
                        "kind": "Цена для сопоставимого объёма",
                        "detail": f"{source}, {side}, {price['size']:g} USDT: отклонение собственной котировки {delta:+.2f}%. "
                        "Проверить комиссии, доступность канала и связь с конверсией. Котировки относятся к моменту замера.",
                    }
                )
        candidates = []
        for e in [*ext["events"], *ext.get("reviewed", [])]:
            d = e["body"]
            assessment = e.get("assessments", {}).get(seg)
            if assessment and not assessment["applicable"]:
                continue
            if not assessment:
                if e.get("ack") or e.get("assessments"):
                    continue
                if e.get("level") != "Высокий" and "цифровые активы" not in e.get(
                    "tags", []
                ):
                    continue
            relevant_dates = [
                d["published"],
                (assessment or {}).get("effective") or d.get("effective"),
            ]
            for value in relevant_dates:
                if not value:
                    continue
                offset = (onset.date() - date.fromisoformat(value[:10])).days
                if -1 <= offset <= 3:
                    candidates.append((e, assessment))
                    break
        candidates.sort(key=lambda pair: pair[1] is None)
        for e, assessment in candidates[:3]:
            d = e["body"]
            when = "Точное время публикации неизвестно."
            try:
                when = (
                    "Публикация появилась до начала отклонения."
                    if timestamp(d["published"]) <= onset
                    else "Публикация появилась после начала отклонения."
                )
            except ValueError:
                pass
            effective = (assessment or {}).get("effective") or d.get("effective")
            if assessment:
                when += f" Проверка применимости к сегменту: {assessment['note']} (ответственный: {assessment['reviewer']})."
            if effective:
                when += " Дата действия: " + effective[:10] + "."
            if effective and effective[:10] > onset.date().isoformat():
                when += " Указанная дата действия наступает позже."
            output.append(
                {
                    "area": seg,
                    "kind": "Событие для проверки комплаенсом",
                    "url": d["url"],
                    "detail": d["title"]
                    + ". "
                    + when
                    + " Применимость и причинная связь требуют отдельной проверки.",
                }
            )
    return output


def load_own(path, asof):
    latest = {}
    with path.open(encoding="utf-8-sig", newline="") as file:
        for r in csv.DictReader(file):
            at = timestamp(r["at"])
            if not 0 <= (asof - at).total_seconds() <= 900:
                continue
            price = float(r["price"])
            size = float(r["size"])
            if not all(math.isfinite(x) and x > 0 for x in (price, size)) or r[
                "side"
            ] not in {"buy", "sell"}:
                raise ValueError("Некорректная собственная котировка")
            key = (r["segment"], r["side"], size)
            if key not in latest or timestamp(latest[key]["at"]) < at:
                latest[key] = dict(r, price=price, size=size)
    return list(latest.values())
