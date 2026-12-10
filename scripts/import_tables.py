"""Загружает Excel-файлы из локального каталога через API Snaqs."""

import argparse
import ast
from getpass import getpass
import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit

import requests
from openpyxl import load_workbook


IMPORT_PATH = "/api/bars/import"
LIST_FIELDS = {"phone", "social", "categories"}
COLUMNS = {"ID", "name", "address", "website", "ypage", "rating", "rating_count", "opening_hours"} | LIST_FIELDS


def station_name(path):
    """Извлекает станцию из имени файла с необязательным суффиксом «Бар»."""
    match = re.fullmatch(r"Москва\s+Метро\s+(.+?)(?:\s+Бар)?", path.stem.strip(), re.I)
    return match[1].strip() if match else None


def structured_cell(value, kind):
    """Читает списки и расписание из JSON или строк прежних выгрузок."""
    try:
        parsed = json.loads(value)
    except ValueError:
        try:
            parsed = ast.literal_eval(value)
        except (ValueError, SyntaxError):
            parsed = value
    if parsed is None:
        return kind()
    if isinstance(parsed, kind):
        return parsed
    if kind is list:
        return [value]
    raise ValueError("opening_hours должен содержать словарь с часами работы")


def api_value(field, value):
    """Приводит непустую ячейку к типу, который ожидает API."""
    if field in ("ID", "rating_count"):
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        if field == "rating_count" and isinstance(value, str) and value.isdecimal():
            value = int(value)
        if type(value) is int or (field == "ID" and isinstance(value, str)):
            return value
        raise ValueError(f"Некорректное значение в столбце {field}")
    if field == "opening_hours":
        return structured_cell(str(value), dict)
    if field in LIST_FIELDS:
        return [str(item) for item in structured_cell(str(value), list) if item is not None]
    return str(value)


def read_bars(path):
    """Читает карточки с первого листа и сохраняет непустые поля."""
    book = load_workbook(path, read_only=True, data_only=True)
    try:
        values = book.worksheets[0].values
        columns = [str(value).strip() for value in next(values, ())]
        if "ID" not in columns:
            raise ValueError("В первой строке требуется столбец ID")
        fields = [column for column in columns if column in COLUMNS]
        if len(fields) != len(set(fields)):
            raise ValueError("В первой строке есть повторяющиеся столбцы карточки")
        bars = []
        for number, cells in enumerate(values, 2):
            row = {field: cell.strip() if isinstance(cell, str) else cell
                   for field, cell in zip(columns, cells) if field in COLUMNS}
            row = {field: value for field, value in row.items() if value not in (None, "")}
            if not row:
                continue
            if "ID" not in row:
                raise ValueError(f"Строка {number}: требуется ID")
            try:
                bars.append({field: api_value(field, value) for field, value in row.items()})
            except (TypeError, ValueError) as exc:
                raise ValueError(f"Строка {number}: {exc}") from exc
        return bars
    finally:
        book.close()


def request_json(session, method, url, **kwargs):
    response = session.request(method, url, timeout=(10, 90), allow_redirects=False, **kwargs)
    try:
        data = response.json()
    except ValueError:
        data = {}
    if response.status_code != 200:
        detail = f" — {data['detail']}" if isinstance(data, dict) and data.get("detail") else ""
        raise ValueError(f"HTTP {response.status_code}{detail[:500]}")
    if not isinstance(data, dict) or not data:
        raise ValueError("Сервер вернул неожиданный ответ")
    return data


def upload_files(session, url, files, fallback_metro, update):
    errors = imported = skipped = 0
    for path in files:
        try:
            metro = station_name(path) or fallback_metro
            if not metro:
                raise ValueError("Укажите станцию в имени файла или через --metro")
            rows = read_bars(path)
            if not rows:
                print(f"{path.name}: нет карточек")
                continue
            response = request_json(session, "POST", url + IMPORT_PATH, json=rows, params={
                "source": path.name, "metro": metro, "update_existing": str(update).lower(),
            })
            count = response.get("imported")
            if type(count) is not int or not 0 <= count <= len(rows):
                raise ValueError("Сервер не вернул число обработанных карточек")
            ignored = len(rows) - count
            imported += count
            skipped += ignored
            print(f"{path.name}: обработано {count}, пропущено существующих {ignored}")
        except Exception as exc:
            errors += 1
            print(f"{path.name}: ошибка: {exc}")
    print(f"Файлов: {len(files)}, ошибок: {errors}, обработано: {imported}, пропущено существующих: {skipped}")
    return int(bool(errors))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="папка с файлами .xlsx")
    parser.add_argument("--url", required=True, help="адрес сервера Snaqs, например https://snaqs.example.org")
    parser.add_argument("--username", required=True, help="логин Snaqs")
    parser.add_argument("--metro", help="станция для файлов без станции в имени")
    parser.add_argument("--update", action="store_true", help="обновлять существующие бары и добавлять новые")
    args = parser.parse_args()

    url = args.url.rstrip("/")
    origin = urlsplit(url)
    if origin.scheme not in ("http", "https") or not origin.hostname or origin.username is not None or (
        origin.path or origin.query or origin.fragment
    ):
        parser.error("--url должен содержать адрес сервера со схемой http:// или https://")
    if not args.directory.is_dir():
        parser.error(f"Каталог не найден: {args.directory}")
    files = sorted(path for path in args.directory.iterdir()
                   if path.is_file() and path.suffix.lower() == ".xlsx" and not path.name.startswith("~$"))
    if not files:
        parser.error("В каталоге нет файлов .xlsx")

    password = os.environ.get("SNAQS_PASSWORD") or getpass("Пароль Snaqs: ")
    with requests.Session() as session:
        try:
            login = request_json(session, "POST", url + "/login", headers={"X-Snaqs-Action": "login"},
                                 json={"username": args.username, "password": password})
            if login.get("location") == "/account/password":
                raise ValueError("Сначала задайте личный пароль через сайт Snaqs")
            if login.get("location") != "/":
                raise ValueError("Сервер не подтвердил вход в Snaqs")
            if not args.update:
                # Старый сервер проигнорирует параметр и может обновить существующие карточки.
                schema = request_json(session, "GET", url + "/openapi.json")
                endpoint = schema.get("paths", {}).get(IMPORT_PATH, {}).get("post", {})
                if not any(p.get("in") == "query" and p.get("name") == "update_existing"
                           for p in endpoint.get("parameters", [])):
                    raise ValueError("Сначала обновите Snaqs на сервере для импорта только новых баров")
            return upload_files(session, url, files, (args.metro or "").strip(), args.update)
        except (ValueError, requests.RequestException) as exc:
            parser.exit(1, f"Ошибка: {exc}\n")
        finally:
            if session.cookies:
                try:
                    session.post(url + "/logout", headers={"X-Snaqs-Action": "logout"},
                                 timeout=5, allow_redirects=False)
                except requests.RequestException:
                    pass


if __name__ == "__main__":
    raise SystemExit(main())
