"""Словарь: название, единица, числитель, знаменатель, масштаб, порог сигнала.
Для сумм порог задан в процентах изменения, для долей — в п.п., для ставки — в б.п.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Metric:
    name: str
    unit: str
    numerator: str
    denominator: str = ""
    scale: int = 1
    threshold: float = 15


METRICS = {
    "volume": Metric("Торговый оборот", "USDT", "volume"),
    "fees": Metric("Комиссии от торгов", "USDT", "fees"),
    "yield_bps": Metric("Комиссии на единицу оборота", "б.п.", "fees", "volume", 10_000, 1),
    "requests": Metric("Заявки на вывод", "шт.", "requests"),
    "late": Metric("Выводы дольше часа", "шт.", "late"),
    "late_share": Metric("Доля выводов дольше часа", "%", "late", "requests", 100, 2),
    "tickets": Metric("Обращения в поддержку", "шт.", "tickets"),
    "withdrawal_tickets": Metric("Обращения о выводах", "шт.", "withdrawal_tickets"),
    "ticket_share": Metric("Доля обращений о выводах", "%", "withdrawal_tickets", "tickets", 100, 5),
}
COUNTS = {"requests", "late", "tickets", "withdrawal_tickets"}
REQUIRED = {metric.numerator for metric in METRICS.values()}


def metric_value(metric, totals):
    numerator = totals[metric.numerator]
    if not metric.denominator:
        return numerator
    denominator = totals[metric.denominator]
    if denominator == 0:
        return None
    return numerator / denominator * metric.scale


def number(value, digits=1):
    if value is None:
        return "н/д"
    return f"{value:,.{digits}f}".replace(",", " ").replace(".", ",").removesuffix(",0")
