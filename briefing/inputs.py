"""Загрузка согласованных дневных агрегатов из CSV, Excel или read-only SQLite."""
import csv
import json
import re
import sqlite3
from contextlib import closing, nullcontext
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .metrics import COUNTS, REQUIRED


def load_contract(path):
    contract = json.loads(path.read_text(encoding="utf-8"))
    if not contract.get("scope") or not contract.get("timezone"):
        raise ValueError("Укажи периметр и часовой пояс данных в контракте.")
    fields, ids = set(), set()
    for source in contract["sources"]:
        names = set(source["fields"])
        if source["id"] in ids or fields & names:
            raise ValueError("Источник или показатель объявлен дважды.")
        if len(set(source["fields"].values()) | {source["date"]}) != len(names) + 1:
            raise ValueError("Одна колонка назначена нескольким полям.")
        ids.add(source["id"])
        fields.update(names)
    if fields != REQUIRED:
        raise ValueError(f"Контракт ожидает поля: {', '.join(sorted(REQUIRED))}")
    return contract


def file_rows(source, folder):
    path = folder / source["file"]
    if path.suffix.lower() == ".xlsx":
        try:
            from openpyxl import load_workbook
        except ImportError as error:
            raise ValueError("Для XLSX установи requirements-excel.txt.") from error
        book = load_workbook(path, read_only=True, data_only=True)
        try:
            sheet = book[source["sheet"]] if source.get("sheet") else book.active
            rows = sheet.values
            yield next(rows, ())
            yield from rows
        finally:
            book.close()
    elif path.suffix.lower() == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as file:
            yield from csv.reader(file, delimiter=source.get("delimiter", ","))
    else:
        raise ValueError(f"Неподдерживаемый тип выгрузки: {path.name}")


def sql_rows(source, connection):
    view = source["view"]
    if not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", view):
        raise ValueError(f"Недопустимое имя таблицы или представления: {view}")
    cursor = connection.execute(f'SELECT * FROM "{view}"')
    yield [col[0] for col in cursor.description]
    yield from cursor


def read_value(raw, field):
    try:
        value = Decimal(str(raw).strip().replace("\u00a0", "").replace(" ", "").replace(",", "."))
    except InvalidOperation as error:
        raise ValueError(f"{field}: ожидалось число, получено {raw!r}") from error
    if not value.is_finite() or value < 0:
        raise ValueError(f"{field}: ожидалось конечное неотрицательное число")
    if field in COUNTS and value != value.to_integral_value():
        raise ValueError(f"{field}: счётчик должен быть целым")
    return value


def load(contract, folder, database, as_of):
    if as_of.weekday() != 6:
        raise ValueError("Конец отчётной недели должен приходиться на воскресенье.")
    if database:
        uri = database.resolve().as_uri() + "?mode=ro"
        context = closing(sqlite3.connect(uri, uri=True))
    else:
        context = nullcontext(None)
    by_day, provenance = {}, {}
    window = {as_of - timedelta(days=i) for i in range(91)}
    with context as connection:
        if connection:
            connection.execute("PRAGMA query_only=ON")
            connection.execute("BEGIN")
        for source in contract["sources"]:
            rows = sql_rows(source, connection) if connection else file_rows(source, folder)
            name = source["view"] if database else source["file"]
            with closing(rows):
                headers = list(next(rows, ()))
                required = [source["date"], *source["fields"].values()]
                if any(headers.count(column) != 1 for column in required):
                    raise ValueError(f"{name}: отсутствует или повторяется обязательная колонка")
                seen = set()
                for index, row in enumerate(rows, start=2):
                    if not row or all(cell is None or cell == "" for cell in row):
                        continue
                    if len(row) != len(headers):
                        raise ValueError(f"{name}, строка {index}: неверное число колонок")
                    record = dict(zip(headers, row))
                    try:
                        raw = record[source["date"]]
                        if isinstance(raw, datetime):
                            raw = raw.date()
                        day = date.fromisoformat(str(raw))
                        if day not in window:
                            continue
                        if day in seen:
                            raise ValueError("дата повторяется; нужна одна строка за день")
                        seen.add(day)
                        values = by_day.setdefault(day, {})
                        for field, column in source["fields"].items():
                            values[field] = read_value(record[column], field)
                            provenance[field] = {"source": source["name"], "file": name, "column": column}
                    except ValueError as error:
                        raise ValueError(f"{name}, строка {index}: {error}") from error
            missing = window - seen
            if missing:
                raise ValueError(f"{name}: отсутствуют дни ({len(missing)}), например {min(missing)}")
    for day, values in by_day.items():
        for part, total in [("late", "requests"), ("withdrawal_tickets", "tickets")]:
            if values[part] > values[total]:
                raise ValueError(f"{day}: {part} превышает {total}")
        if not values["volume"] and values["fees"]:
            raise ValueError(f"{day}: комиссии при нулевом обороте, проверь определения")
    return by_day, provenance
