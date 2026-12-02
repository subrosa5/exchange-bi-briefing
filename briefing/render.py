"""Автономный HTML. Каждое наблюдение ведёт к формуле и дневным числам."""
from datetime import date, timedelta
from html import escape
from pathlib import Path
from .metrics import METRICS, number

METHODS = {"last": "Значение прошлой недели", "trend": "Линейная регрессия по неделям"}


def esc(value):
    return escape(str(value), quote=True)


def period(day):
    return f"{(day - timedelta(days=6)):%d.%m} – {day:%d.%m.%Y}"


def table(headings, rows):
    head = "".join(f"<th scope='col'>{h}</th>" for h in headings)
    body = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
    return f"<div class='scroll'><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>"


def evidence(key, report, days):
    m = METRICS[key]
    fact = report["metrics"][key]
    fields = [m.numerator]
    if m.denominator:
        fields.append(m.denominator)
    names = [esc(report["sources"][f]["column"]) for f in fields]
    sources = " · ".join(esc(report["sources"][f]["file"]) + " / " + name for f, name in zip(fields, names))
    formula = f"Сумма «{names[0]}» за неделю"
    if m.denominator:
        formula += f" / сумма «{names[1]}» × {m.scale}"
    rows = []
    for day in sorted(days)[-14:]:
        rows.append([day.isoformat(), *[number(days[day][f], 2) for f in fields]])
    return (f"<details id='m-{key}'><summary>{esc(m.name)} · {esc(m.unit)}</summary>"
            f"<p>{formula}. Источник: {sources}.</p><p>Предыдущая неделя: {number(fact['previous'],2)}; "
            f"отчётная: {number(fact['current'],2)}. Медиана предыдущих восьми недель: {number(fact['median'],2)}.</p>"
            + table(["День", *names], rows) + "</details>")


def render(report, days, note, demo):
    as_of = date.fromisoformat(report["as_of"])
    f = report["forecast"]
    case_map = {case["id"]: case for case in report["cases"]}
    cards = []
    for key in ["volume", "late_share", "tickets"]:
        spec, fact = METRICS[key], report["metrics"][key]
        cards.append(f"<div class='card'><div>{spec.name}</div><div class='big'>{number(fact['current'])} {spec.unit}</div>"
                     f"<div class='small'>Неделей ранее: {number(fact['previous'])}</div></div>")
    notes = []
    if note["summary"]:
        links = []
        for key in dict.fromkeys(note["refs"]):
            if key == "forecast":
                links.append('<a href="#forecast">Прогноз</a>')
            else:
                links.append(f"<a href='#m-{key}'>{METRICS[key].name}</a>")
        notes.append(f"<article><h3>Резюме модели</h3><p>{esc(note['summary'])}</p>"
                     f"<div class='small'>Сверить: {' · '.join(links)}</div></article>")
    for item in note["items"]:
        case = case_map[item["id"]]
        facts = []
        for key in case["metrics"]:
            spec, fact = METRICS[key], report["metrics"][key]
            facts.append(f"<div class='line'><a href='#m-{key}'>{spec.name}</a> &nbsp; "
                         f"{number(fact['previous'],2)} → <b>{number(fact['current'],2)} {spec.unit}</b></div>")
        meaning = ""
        if item.get("implication"):
            meaning = "<p><b>Для бизнеса.</b> " + esc(item["implication"]) + "</p>"
        notes.append(f"<article><h3>{esc(case['title'])}</h3>{''.join(facts)}{meaning}"
                     f"<p class='ask'><span class='tag'>Вопрос на планёрку</span> &nbsp;{esc(item['question'])}</p></article>")
    for item in note["exploration"]:
        refs = " и ".join(f"<a href='#m-{k}'>{METRICS[k].name}</a>" for k in item["metrics"])
        notes.append(f"<article><h3>Дополнительная проверка по двум отчётам</h3>"
                     f"<p>{refs}</p><p>{esc(item['question'])}</p></article>")
    metrics = []
    for key, spec in METRICS.items():
        fact = report["metrics"][key]
        alert = "<span class='alert'>Отклонение</span>" if fact["flag"] else "<span class='ok'>В пределах порога</span>"
        if fact["current"] is None or fact["previous"] is None:
            alert = "Часть сравнения недоступна"
        metrics.append([f"<a href='#m-{key}'>{spec.name}</a>", spec.unit, number(fact["previous"],2),
                        number(fact["current"],2), number(fact["median"],2), alert])
    checks = [[r["week"], r["actual"], r["last"], r["trend"],
               "Отдельная проверка" if r is f["checks"][-1] else "Выбор метода"] for r in f["checks"]]
    all_evidence = "".join(evidence(key, report, days) for key in METRICS)
    style = Path(__file__).with_name("report.css").read_text()
    origin = esc(note["origin"])
    if "LLM" in note["origin"] and "без вызова" not in note["origin"]:
        origin += " · " + esc(note["model"])
    max_tickets = max(1, max(w["values"]["tickets"] for w in report["weeks"]))
    bars = "".join(f'<span style="height:{w["values"]["tickets"]/max_tickets*100:.2f}%" title="{w["week"]} · {int(w["values"]["tickets"])}"></span>' for w in report["weeks"])
    source_count = len({v["source"] for v in report["sources"].values()})
    return f"""<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Обзор работы биржи · {as_of}</title><style>{style}</style>
<header><div class="shell"><div class="meta">{'СИНТЕТИЧЕСКИЕ ДАННЫЕ' if demo else 'ДАННЫЕ ПО КОНТРАКТУ'} &nbsp; / &nbsp; {esc(report['scope'])}</div>
<h1>Еженедельный обзор биржи</h1><div class="meta">{period(as_of)} · {esc(report['timezone'])} &nbsp; | &nbsp; {source_count} источника · {len(metrics)} показателей</div></div></header>
<main class="shell"><nav><a href="#brief">Что обсудить</a><a href="#all">Все показатели</a><a href="#forecast">Прогноз нагрузки</a><a href="#sources">Исходные цифры</a></nav>
<section><div class="cards">{''.join(cards)}</div></section><section id="brief"><div class="kicker">Записка руководителю</div><h2>Что обсудить на планёрке</h2>
<p class="sub">{origin}. Цифры сопоставляют две полные недели.</p>{''.join(notes) or '<p>По заданным правилам отклонений не обнаружено.</p>'}</section>
<section id="all"><h2>Все показатели</h2><p class="sub">Сигнал возникает при выходе за порог относительно прошлой недели или медианы восьми предыдущих недель.</p>
{table(["Показатель","Единица","Было","Стало","Медиана","Сигнал"],metrics)}</section>
<section id="forecast"><div class="kicker">Планирование поддержки</div><h2>{f['estimate']} обращений на неделю {period(as_of+timedelta(days=7))}</h2>
<p>{METHODS[f['method']]}. История обращений по полным неделям:</p><div class="chart" role="img" aria-label="Обращения за тринадцать полных недель">{bars}</div><div class="ends"><span>{report['weeks'][0]['week']}</span><span>{report['weeks'][-1]['week']}</span></div>
<p>Средняя абсолютная ошибка на четырёх неделях выбора: прошлое значение — {number(f['mae']['last'])}, регрессия — {number(f['mae']['trend'])} обращения. На отдельной последней неделе выбранный метод ошибся на <b>{f['holdout_error']}</b>.</p>
{table(["Начало недели","Факт","Прошлая неделя","Регрессия","Назначение"],checks)}</section>
<section id="sources"><h2>Откуда взялись цифры</h2><p class="sub">Полный период проверки — 91 день. Для сверки каждого сравнения доступны оба набора из семи дневных значений.</p>{all_evidence}</section>
<footer>Отчёт по агрегированным управленческим данным · дата среза {as_of} · текущие пороги и определения заданы в словаре проекта.</footer></main>
<script>function reveal(){{const el=document.getElementById(location.hash.slice(1));if(el && el.tagName==='DETAILS'){{el.open=true;el.scrollIntoView();}}}}window.addEventListener('hashchange',reveal);window.addEventListener('DOMContentLoaded',reveal);document.addEventListener('click',e=>{{const a=e.target.closest('a');if(a && a.hash && a.hash===location.hash)reveal();}});</script></html>"""
