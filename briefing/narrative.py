"""LLM расставляет приоритеты, формулирует вопросы по проверяемым сигналам."""
import hashlib
import json
import re
from urllib.request import Request, urlopen

from .analytics import fact_line

PROMPT = (
    "Готовишь планёрку биржи. В summary_ids выбери один-три разных тезиса из раздела тезисы, которые руководитель должен прочитать сначала. Тебе переданы все KPI, численный прогноз и сигналы с проверенными фактами. "
    "Выбери один или два наиболее важных разных сигнала. Отдавай предпочтение связям между показателями. "
    "Предложи к каждому один деловой вопрос по-русски для проверки на следующих данных. "
    "Для комиссий подойдут разрезы по торговым парам или тарифам, для сервиса — час и канал вывода. "
    "Начинай вопрос словами «Как», «В какие», «В каких», «Какие» или «На какие». "
    "Не утверждай причин и не добавляй чисел. В exploration можешь предложить ещё одну совместную "
    "проверку двух показателей из разных отчётов, если есть отдельный содержательный вопрос. "
    "Вопрос должен соответствовать теме именно того id, к которому он записан. Используй поле ориентир для привязки вопроса к теме. Если подходящей пары нет, оставь список пустым. Ответ строго по схеме."
)
MODEL = "qwen2.5-coder:7b"


def statements(report):
    result = {}
    for case in report["cases"]:
        result[case["id"]] = (case["title"] + ".", case["metrics"])
    for key, fact in report["metrics"].items():
        result.setdefault(key, (fact_line(key, fact), [key]))
    pred = report["forecast"]
    result["forecast"] = (
        f"Прогноз поддержки на следующую неделю — {pred['estimate']} обращений. "
        f"На последней отдельной проверке ошибка составила {pred['holdout_error']}.", ["forecast"])
    return result


def payload(report):
    priorities = []
    for case in report["cases"]:
        priorities.append({"id": case["id"], "наблюдение": case["title"], "ориентир": case["check"], "факты": [
            fact_line(key, report["metrics"][key]) for key in case["metrics"]]})
    return {"период_по": report["as_of"], "периметр": report["scope"], "сигналы": priorities,
            "тезисы": {key: pair[0] for key, pair in statements(report).items()},
            "все_показатели": {key: fact_line(key, fact) for key, fact in report["metrics"].items()},
            "прогноз_заявок": report["forecast"]["estimate"],
            "ошибка_на_последней_неделе": report["forecast"]["holdout_error"]}


def fingerprint(report, model):
    # Перепривязка снимка даже при совпадении округлённых чисел или смене периода/источника.
    data = json.dumps([PROMPT, model, report], ensure_ascii=False, sort_keys=True, allow_nan=False)
    return hashlib.sha256(data.encode()).hexdigest()


def review_text(value, question=False):
    if (not isinstance(value, str) or not 8 <= len(value) <= 360
            or re.search(r"[0-9<>\n]", value) or not re.search("[А-Яа-яЁё]", value)
            or (question and not value.endswith("?"))):
        raise ValueError("Ожидался текст на русском без новых чисел; вопрос должен заканчиваться знаком вопроса.")


def validate(items, cases):
    allowed = {case["id"] for case in cases}
    seen = set()
    if not isinstance(items, list) or not (1 if cases else 0) <= len(items) <= min(2, len(allowed)):
        raise ValueError("LLM вернула неверное число пунктов.")
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("Некорректный пункт записки.")
        key = item.get("id")
        q = item.get("question")
        if key not in allowed or key in seen:
            raise ValueError("LLM повторила пункт или сослалась на неизвестный сигнал.")
        review_text(q, question=True)
        topics = {"mix": ("комисс", "оборот", "тариф", "торгов"),
                  "service": ("вывод", "выплат", "задерж", "обращен")}
        if key in topics and not any(word in q.lower() for word in topics[key]):
            raise ValueError(f"Вопрос про {key} должен относиться к теме: {', '.join(topics[key])}.")
        seen.add(key)


def live(report, model, port):
    cases = report["cases"]
    ids = [case["id"] for case in cases]
    primary = {"type": "object", "required": ["id", "question"], "properties": {
        "id": {"type": "string", "enum": ids or ["none"]},
        "question": {"type": "string"}}}
    pair = {"type": "object", "required": ["metrics", "question"], "properties": {
        "metrics": {"type": "array", "minItems": 2, "maxItems": 2,
                    "items": {"type": "string", "enum": list(report["metrics"])}},
        "question": {"type": "string"}}}
    schema = {"type": "object", "required": ["summary_ids", "items", "exploration"], "properties": {
        "summary_ids": {"type": "array", "minItems": 1, "maxItems": 3,
                        "items": {"type": "string", "enum": list(statements(report))}},
        "items": {"type": "array", "minItems": min(1,len(ids)), "maxItems": min(2,len(ids)), "items": primary},
        "exploration": {"type": "array", "maxItems": 1, "items": pair}}}
    messages = [{"role": "system", "content": PROMPT},
                {"role": "user", "content": json.dumps(payload(report), ensure_ascii=False)}]
    for attempt in range(2):
        body = {"model": model, "messages": messages, "stream": False, "format": schema,
                "options": {"seed": 21, "temperature": 0, "num_predict": 650}}
        req = Request(f"http://127.0.0.1:{port}/api/chat", data=json.dumps(body).encode(),
                      headers={"Content-Type": "application/json"})
        with urlopen(req, timeout=180) as response:
            result = json.load(response)["message"]["content"]
        try:
            answer = json.loads(result)
            items = answer["items"]
            validate(items, cases)
            validate_exploration(answer["exploration"], report)
            compose_summary(answer["summary_ids"], report)
            return items, answer["exploration"], answer["summary_ids"]
        except (ValueError, KeyError) as error:
            if attempt:
                raise ValueError(f"Ответ модели отклонён: {error}") from error
            messages.append({"role": "assistant", "content": result})
            messages.append({"role": "user", "content": f"Исправь ответ: {error}"})


def compose_summary(keys, report):
    choices = statements(report)
    if (not isinstance(keys, list) or not 1 <= len(keys) <= 3 or len(set(keys)) != len(keys)
            or any(key not in choices for key in keys)):
        raise ValueError("Для резюме выбери от одного до трёх разных известных тезисов.")
    text = " ".join(choices[k][0] for k in keys)
    refs = []
    for key in keys:
        for ref in choices[key][1]:
            if ref not in refs:
                refs.append(ref)
    return text, refs


def validate_exploration(items, report):
    from .metrics import METRICS
    if not isinstance(items, list) or len(items) > 1:
        raise ValueError("Допустима одна дополнительная проверка.")
    for item in items:
        keys = item["metrics"]
        if len(keys) != 2 or any(key not in METRICS for key in keys):
            raise ValueError("Нужны два известных показателя.")
        origins = {report["sources"][METRICS[key].numerator]["source"] for key in keys}
        if len(origins) != 2:
            raise ValueError("Выбери показатели из двух разных отчётов или оставь exploration пустым.")
        review_text(item["question"], question=True)


def prepare(report, mode, model, port, cache):
    digest = fingerprint(report, model)
    cases = report["cases"]
    items, exploration, summary_ids = [], [], []
    origin = "Правила · шаблонные вопросы без вызова LLM"
    if mode == "live":
        items, exploration, summary_ids = live(report, model, port)
        origin = "Локальная LLM · новый расчёт"
    elif mode == "demo" and cache.exists():
        stored = json.loads(cache.read_text(encoding="utf-8"))
        if stored["fingerprint"] == digest:
            items, exploration = stored["items"], stored["exploration"]
            validate(items, cases)
            summary_ids = stored["summary_ids"]
            compose_summary(summary_ids, report)
            validate_exploration(exploration, report)
            origin = "Локальная LLM · сохранённый результат для этих данных"
    if origin.startswith("Правила"):
        items = [{"id": c["id"], "question": c["check"]} for c in cases[:2]]
    summary, refs = compose_summary(summary_ids, report) if summary_ids else ("", [])
    for item in items:
        item["implication"] = {
            "mix": "Рост оборота сам по себе завышает впечатление о динамике комиссионных поступлений.",
            "service": "Руководителям выплат и поддержки стоит проверить одни и те же каналы и периоды.",
        }.get(item["id"], "Стоит проверить дни, на которые пришлось основное изменение.")
    return {"model": model, "fingerprint": digest, "origin": origin, "items": items,
            "exploration": exploration, "summary": summary, "refs": refs, "summary_ids": summary_ids}
