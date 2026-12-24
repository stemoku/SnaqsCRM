"""Загружает Excel-файлы из локального каталога через API Snaqs."""

import argparse
import ast
from dataclasses import dataclass
from getpass import getpass
import json
import os
from pathlib import Path
import re
import sys
from typing import Any
from urllib.parse import urlsplit

import requests
from openpyxl import load_workbook

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from catalog import venue_identity
from models import BarImport

Row = dict[str, Any]


@dataclass
class Batch:
    source: str
    metro: str
    rows: list[Row]


IMPORT_PATH = "/api/bars/import"
LIST_FIELDS = {"phone", "social", "categories"}
COLUMNS = {"ID", "name", "address", "website", "ypage", "rating", "rating_count", "opening_hours"} | LIST_FIELDS


def station_name(path: Path) -> str | None:
    """Извлекает станцию из имени файла с необязательным суффиксом «Бар»."""
    match = re.fullmatch(r"Москва\s+Метро\s+(.+?)(?:\s+Бар)?", path.stem.strip(), re.I)
    return match[1].strip() if match else None


def structured_cell(value: str, kind: type[list] | type[dict]) -> list | dict:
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


def api_value(field: str, value: Any) -> Any:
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


def read_bars(path: Path) -> list[Row]:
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


def prepare_files(files: list[Path], fallback_metro: str, update: bool) -> list[Batch]:
    batches: list[Batch] = []
    named: dict[str, Row] = {}
    pending: list[tuple[Batch, str, Row]] = []
    for path in files:
        metro = station_name(path) or fallback_metro
        if not metro:
            raise ValueError(f"{path.name}: укажите станцию в имени файла или через --metro")
        batch = Batch(path.name, metro, [])
        batches.append(batch)
        ids: set[str] = set()
        try:
            for raw in read_bars(path):
                row = BarImport.model_validate(raw).model_dump(by_alias=True, exclude_unset=True, exclude_none=True)
                key = str(row["ID"])
                if key in ids:
                    raise ValueError(f"Повторяется ID {key}")
                ids.add(key)
                identity = venue_identity(row.get("name"), row.get("address"), row.get("ypage"), path.name, key)
                if row.get("name"):
                    named.setdefault(identity, row)
                pending.append((batch, identity, row))
        except Exception as exc:
            raise ValueError(f"{path.name}: {exc}") from exc

    stations: dict[str, set[str]] = {}
    skipped = restored = duplicates = 0
    for batch, identity, row in pending:
        if not update and not row.get("name"):
            if identity not in named:
                skipped += 1
                continue
            # Берём полную карточку, сохраняя ID строки исходной станции.
            row = {**named[identity], "ID": row["ID"]}
            restored += 1
        metros = stations.setdefault(identity, set())
        if not update and batch.metro in metros:
            duplicates += 1
            continue
        metros.add(batch.metro)
        batch.rows.append(row)
    print(f"Файлов: {len(files)}, строк: {len(pending)}, уникальных баров: {len(stations)}, "
          f"баров у нескольких станций: {sum(len(s) > 1 for s in stations.values())}")
    print(f"Восстановлено по ID: {restored}, пропущено без названия: {skipped}, "
          f"повторов на той же станции: {duplicates}, к отправке: {sum(len(b.rows) for b in batches)}")
    return [batch for batch in batches if batch.rows]


def request_json(session: requests.Session, method: str, url: str, **kwargs: Any) -> Row:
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


def upload_files(session: requests.Session, url: str, batches: list[Batch], update: bool) -> int:
    errors = imported = skipped = stations = 0
    endpoint = IMPORT_PATH if update else IMPORT_PATH + "/new"
    for batch in batches:
        try:
            params = {"source": batch.source, "metro": batch.metro}
            if update:
                params["update_existing"] = "true"
            response = request_json(session, "POST", url + endpoint, json=batch.rows, params=params)
            count = response.get("imported")
            added = 0 if update else response.get("added_stations")
            if type(count) is not int or type(added) is not int or min(count, added) < 0 or count + added > len(batch.rows):
                raise ValueError("Некорректный ответ сервера о количестве записей")
            ignored = len(batch.rows) - count - added
            imported += count
            stations += added
            skipped += ignored
            print(f"{batch.source}: обработано {count}, дополнительных станций {added}, пропущено {ignored}")
        except ValueError as exc:
            errors += 1
            print(f"{batch.source}: ошибка: {exc}")
    print(f"Файлов: {len(batches)}, ошибок: {errors}, обработано: {imported}, "
          f"дополнительных станций: {stations}, пропущено: {skipped}")
    return int(bool(errors))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="папка с файлами .xlsx")
    parser.add_argument("--url", help="адрес сервера Snaqs, например https://snaqs.example.org")
    parser.add_argument("--username", help="логин Snaqs")
    parser.add_argument("--dry-run", action="store_true", help="проверить файлы локально без отправки")
    parser.add_argument("--metro", help="станция для файлов без станции в имени")
    parser.add_argument("--update", action="store_true", help="обновлять существующие бары и добавлять новые")
    args = parser.parse_args()

    if not args.directory.is_dir():
        parser.error(f"Каталог не найден: {args.directory}")
    files = sorted(path for path in args.directory.iterdir()
                   if path.is_file() and path.suffix.lower() == ".xlsx" and not path.name.startswith("~$"))
    if not files:
        parser.error("В каталоге нет файлов .xlsx")

    try:
        batches = prepare_files(files, (args.metro or "").strip(), args.update)
    except ValueError as exc:
        parser.error(str(exc))
    if args.dry_run or not batches:
        return 0
    if not args.url or not args.username:
        parser.error("Для загрузки укажите --url и --username")
    url = args.url.rstrip("/")
    origin = urlsplit(url)
    local = origin.hostname in ("localhost", "127.0.0.1", "::1")
    if not origin.hostname or origin.username is not None or origin.path or origin.query or origin.fragment or (
        origin.scheme != "https" and not (local and origin.scheme == "http")
    ):
        parser.error("Укажите HTTPS-адрес сервера. HTTP допустим только для локального стенда")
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
                schema = request_json(session, "GET", url + "/openapi.json")
                if "post" not in schema.get("paths", {}).get(IMPORT_PATH + "/new", {}):
                    raise ValueError("Сначала обновите Snaqs на сервере для безопасного добавления станций")
            return upload_files(session, url, batches, args.update)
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
