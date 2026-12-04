"""Автономные HTML-отчёты и экспорт нормализованных таблиц для Power BI."""

import html
import os
import tempfile
from datetime import timedelta
from pathlib import Path
from ..metrics import number
from ..render import table
from .finance import LABELS, TZ
from .sources import BY_ID, timestamp

HORIZONS = {
    "today": "Итог сегодня",
    "tomorrow": "Завтра",
    "week": "Следующие 7 дней",
    "month": "Следующие 30 дней",
}


def esc(value):
    return html.escape(str(value), quote=True)


def link(url, text):
    return f'<a href="{esc(url)}" rel="noopener noreferrer">{esc(text)}</a>'


def article(title, body):
    return f"<article><h3>{esc(title)}</h3>{body}</article>"


def public_section(ext, prices, asof):
    if not ext["health"] and not ext["events"] and not ext["quotes"]:
        return "<p>К этому срезу нет собранных внешних данных. Доступность источников и новые акты пока неизвестны.</p>"
    body = "<h3>Состояние источников</h3>"
    rows = []
    for h in ext["health"]:
        fresh = h["success"] and asof - timestamp(h["success"]) <= timedelta(minutes=15)
        status = h["error"] or (
            "Разрыв окна ленты" if h["gap"] else "Свежий опрос" if fresh else "Устарел"
        )
        rows.append(
            [esc(BY_ID[h["source"]].name), esc(h["success"] or "—"), esc(status)]
        )
    body += table(["Источник", "Последний успешный опрос, UTC", "Состояние"], rows)
    if ext.get("coverage"):
        body += "<h3>Полнота индекса нормативных документов</h3>" + table(
            ["Источник", "Версий в архиве", "Текст извлечён", "Ошибок извлечения"],
            [
                [esc(BY_ID[r["source"]].name), r["total"], r["indexed"], r["failed"]]
                for r in ext["coverage"]
            ],
        )
    if ext.get("archive_days"):
        body += "<h3>Сверенные дни официальных каталогов</h3>" + table(
            ["Каталог", "Дата публикации", "Уникальных документов", "Завершено, UTC"],
            [
                [esc(r["region"]), esc(r["day"]), r["items"], esc(r["finished"])]
                for r in ext["archive_days"]
            ],
        )
    body += "<h3>Рыночные ориентиры</h3>"
    rows = []
    for q in ext["quotes"]:
        rows.append(
            [
                esc(BY_ID[q["source"]].name),
                esc(q["pair"]),
                number(q["bid"], 5),
                number(q["ask"], 5),
                number(q.get("sell_vwap"), 4),
                number(q.get("buy_vwap"), 4),
                esc(q["source_time"] or "—"),
                esc(q["seen"]),
                "Свежий" if q["source"] in prices["fresh"] else "Устарел",
            ]
        )
    body += table(
        [
            "Источник",
            "Пара",
            "Bid",
            "Ask",
            "Продажа 1 000 USDT, ₽/USDT",
            "Покупка 1 000 USDT, ₽/USDT",
            "Дата источника",
            "Получено, UTC",
            "Состояние",
        ],
        rows,
    )
    fx_source = (
        BY_ID[prices["fx_source"]].name
        if prices.get("fx_source")
        else "нет свежего значения"
    )
    body += f"<p>Расчётный ориентир USDT/RUB: {number(prices['cross'], 4)}. Бирж USDT/USD: {prices['usd_sources']}. Валютная составляющая: {esc(fx_source)}, дата {esc(prices['fx_date'] or '—')}. Для оценки сделки используется прямой стакан и его глубина.</p>"
    body += f"<h3>Очередь комплаенса · {ext['total']} открытых</h3><p>Первые 50 карточек. В очереди также отмечены находки при первоначальной загрузке архива.</p>"
    rows = []
    for e in ext["events"][:50]:
        doc = e["body"]
        rows.append(
            [
                str(e["id"]),
                esc(BY_ID[e["source"]].region),
                link(doc["url"], doc["title"]),
                esc(doc["stage"]),
                esc(doc["published"] or "не указано"),
                esc(doc["effective"] or "нужна проверка"),
                esc(e.get("detected", e["seen"])),
                esc(e.get("submitted") or "—"),
                esc(e["level"]) + (" · архив" if e["bootstrap"] else ""),
            ]
        )
    body += table(
        [
            "№",
            "Регион",
            "Первоисточник",
            "Стадия",
            "Публикация / метка ленты",
            "Действует с",
            "Обнаружено, UTC",
            "Передано в macOS, UTC",
            "Приоритет",
        ],
        rows,
    )
    current_alerts = [
        e for e in [*ext["events"], *ext.get("reviewed", [])] if not e["bootstrap"]
    ]
    delays = []
    for event in current_alerts:
        try:
            lag = (
                timestamp(event["first_detected"])
                - timestamp(event["body"]["published"])
            ).total_seconds() / 60
        except (ValueError, KeyError):
            continue
        if lag >= 0:
            delays.append(lag)
    if current_alerts:
        within = sum(lag <= 60 for lag in delays)
        body += (
            f"<p>Публикации текущих версий с измеримой задержкой: {len(delays)} из {len(current_alerts)}. "
            f"Обнаружены в пределах часа от временной метки издателя: {within} из {len(delays)}. "
            "В подсчёт входят карточки с точным временем и без отметки первоначальной загрузки.</p>"
        )
    attempts = ext.get("notification_attempts", [])
    if attempts:
        body += "<h3>Последние попытки уведомления</h3>" + table(
            ["Время UTC", "Результат", "Подробности"],
            [
                [
                    esc(a["at"]),
                    "Принято macOS" if a["success"] else "Требует повтора",
                    esc(a["detail"]),
                ]
                for a in attempts
            ],
        )
    if ext.get("reviewed"):
        body += "<h3>Завершённые разборы · последние 20</h3>" + table(
            ["Карточка", "Обнаружено, UTC", "macOS приняла, UTC", "Разобрано, UTC"],
            [
                [
                    r["id"],
                    esc(r["first_detected"]),
                    esc(r.get("submitted") or "—"),
                    esc(r["ack"]),
                ]
                for r in sorted(ext["reviewed"], key=lambda r: r["ack"], reverse=True)[
                    :20
                ]
            ],
        )
    return body


def page(title, stamp, sections, reload=False):
    style = Path(__file__).parents[1].joinpath("report.css").read_text()
    refresh = '<meta http-equiv="refresh" content="60">' if reload else ""
    return (
        f"""<!doctype html><html lang="ru"><meta charset="utf-8">{refresh}<meta name="viewport" content="width=device-width,initial-scale=1"><title>{esc(title)}</title><style>{style} h3{{margin-top:16px}} .scroll{{margin-bottom:20px}} td,th{{white-space:normal}} .scroll table{{min-width:540px}} .small{{overflow-wrap:anywhere}}</style><header><div class="shell"><div class="meta">{esc(stamp)}</div><h1>{esc(title)}</h1></div></header><main class="shell">"""
        + "".join(
            f"<section><h2>{esc(head)}</h2>{part}</section>" for head, part in sections
        )
        + "</main></html>"
    )


def atomic(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, delete=False
    ) as file:
        file.write(text)
    os.replace(file.name, path)


def render_daily(fin, ext, prices, signals, adjusted, synthetic):
    asof = timestamp(fin["as_of"])
    cards = []
    for s in signals[:6]:
        url = link(s["url"], "Официальный источник") if s.get("url") else ""
        cards.append(
            article(
                s["title"],
                f"<b>{esc(s['area'])} · {esc(s['owner'])}</b><p>{esc(s['reason'])}</p><p>{esc(s['check'])} {url}</p>",
            )
        )
    if not cards:
        cards.append("<p>В подключённых данных пороги не превышены.</p>")
    sections = [("Что требует внимания", "".join(cards))]
    if fin.get("ai"):
        ai = fin["ai"]
        sections.append(
            (
                "Вопросы локальной модели",
                "<p>"
                + esc(ai["model"])
                + "</p>"
                + table(
                    ["Основание", "Что проверить"],
                    [[esc(i["basis"]), esc(i["question"])] for i in ai["items"]],
                ),
            )
        )
    order = ["tomorrow", "today", "week", "month"]
    heads = ["Показатель"] + [HORIZONS[h] for h in order]
    rows = []
    for k, title in LABELS.items():
        unit = "%" if k == "margin_pct" else "шт." if k in ("clients", "deals") else "₽"
        rows.append(
            [esc(title) + " · " + unit]
            + [number(fin["forecast"][h]["values"][k], 1) for h in order]
        )
    sections.append(
        (
            "Прогноз продаж и маржи",
            table(heads, rows)
            + "<p>Сегодня включает факт по закрытым часам и оценку остатка дня. Остальные горизонты начинаются завтра. Маржа в процентах рассчитана от выручки за весь период.</p>",
        )
    )
    today = fin["forecast"]["today"]["values"]
    tomorrow = fin["forecast"]["tomorrow"]["values"]
    changes = []
    for key in ("revenue", "margin"):
        delta = tomorrow[key] - today[key]
        percent = 100 * delta / today[key] if today[key] > 0 else None
        changes.append([LABELS[key], number(delta, 0), number(percent, 1)])
    sections.append(
        (
            "Завтра относительно ожидаемого итога сегодня",
            table(["Показатель", "Изменение, ₽", "Изменение, %"], changes),
        )
    )
    rows = []
    for h in order:
        f = fin["forecast"][h]
        err = f["holdout"] or {}
        rows.append(
            [
                HORIZONS[h],
                "С поправкой на сегодня"
                if f["method"] == "adjusted"
                else "Профиль дня недели",
                str(f["n"]),
                number(f["selection_mae"]["seasonal"]),
                number(f["selection_mae"]["adjusted"]),
                number(err.get("revenue")),
                number(err.get("margin")),
            ]
        )
    sections.append(
        (
            "Насколько прогноз ошибался",
            table(
                [
                    "Горизонт",
                    "Метод",
                    "Точек выбора",
                    "MAE профиля, ₽",
                    "MAE с поправкой, ₽",
                    "Ошибка выручки на отложенной точке, ₽",
                    "Ошибка маржи, ₽",
                ],
                rows,
            ),
        )
    )
    detail = []
    for row in fin["segments"]:
        old, new = row["baseline"], row["actual"]
        vals = [
            [
                label,
                number(old[k]),
                number(new[k]),
                number(new[k] - old[k]) if None not in (new[k], old[k]) else "—",
            ]
            for k, label in LABELS.items()
        ]
        drivers = row["drivers"]
        bridge = (
            table(
                ["Вклад в изменение маржи", "₽"],
                [[esc(k), number(v)] for k, v in drivers.items()],
            )
            if drivers
            else "Недостаточно оборота для разложения"
        )
        detail.append(
            article(
                row["segment"],
                table(["Показатель", "Норма к этому часу", "Факт", "Изменение"], vals)
                + bridge,
            )
        )
    sections.append(
        (
            "Отклонения внутри дня",
            "<p>Норма — среднее тех же завершённых часов за четыре предыдущих одноимённых дня недели. Вклады показывают арифметику изменения маржи.</p>"
            + "".join(detail),
        )
    )
    if fin.get("comparisons"):
        sections.append(
            (
                "Почему могло возникнуть отклонение",
                "".join(
                    article(
                        r["area"] + " · " + r["kind"],
                        "<p>"
                        + esc(r["detail"])
                        + "</p>"
                        + (link(r["url"], "Первоисточник") if r.get("url") else ""),
                    )
                    for r in fin["comparisons"]
                ),
            )
        )
    if adjusted:
        rows = [
            [
                HORIZONS[h],
                number(adjusted["values"][h]["revenue"]),
                number(adjusted["values"][h]["margin"]),
                number(adjusted["values"][h]["margin_pct"]),
            ]
            for h in order
        ]
        sections.append(
            (
                "Условный сценарий",
                table(["Горизонт", "Выручка, ₽", "Маржа, ₽", "Маржа, %"], rows)
                + table(
                    [
                        "Сегмент",
                        "С",
                        "По",
                        "Изменение объёма, %",
                        "Спред, б.п.",
                        "Основание",
                        "Ответственный",
                        "Согласовано",
                    ],
                    [[esc(x) for x in a] for a in adjusted["assumptions"]],
                ),
            )
        )
    sections.append(("Рынок и регулирование", public_section(ext, prices, asof)))
    stamp = (
        ("Синтетические внутренние данные" if synthetic else "Внутренние агрегаты")
        + " · срез "
        + asof.astimezone(TZ).strftime("%d.%m.%Y %H:%M МСК")
    )
    return page("Оперативный обзор биржи", stamp, sections)
