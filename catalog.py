import ast
import csv
from datetime import datetime, timezone
import json
import os
import re
from typing import Any, Iterable, NamedTuple
from sqlalchemy.engine import Connection
from urllib.parse import urlsplit
from pathlib import Path

from sqlalchemy import (JSON, Boolean, Column, DateTime, Float, ForeignKey, Integer, MetaData, String,
                        Table, create_engine, delete, insert, inspect, select, text, update)

database_url_file = os.environ.get("DATABASE_URL_FILE")
engine = create_engine(Path(database_url_file).read_text(encoding="utf-8").strip() if database_url_file else
                       os.environ.get("DATABASE_URL", "sqlite:///snaqs.db"), pool_pre_ping=True)
STATUSES: tuple[str, ...] = ("Не посещён", "Посещён", "Переговоры", "Подписан", "Перестал", "Отказался", "Не интересен")
metadata = MetaData()
sources = Table("sources", metadata, Column("name", String, primary_key=True),
                Column("metro", String, nullable=False))
bars = Table("venues", metadata,
    Column("id", Integer, primary_key=True),
    Column("created_at", DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)),
    Column("updated_at", DateTime(timezone=True), default=lambda: datetime.now(timezone.utc),
           onupdate=lambda: datetime.now(timezone.utc)),
    Column("identity", String, nullable=False, unique=True),
    Column("name", String, nullable=False), Column("address", String), Column("website", String),
    Column("ypage", String), Column("rating", Float), Column("rating_count", Integer), Column("phone", JSON),
    Column("social", JSON), Column("opening_hours", JSON), Column("search_text", String, nullable=False),
    Column("status", String, nullable=False, server_default=STATUSES[0]),
    Column("note", String, nullable=False, server_default=""),
    Column("is_deleted", Boolean, nullable=False, server_default=text("FALSE")),
    )
categories = Table("venue_categories", metadata,
    Column("bar_id", ForeignKey("venues.id"), primary_key=True),
    Column("category", String, primary_key=True))
entries = Table("venue_source_rows", metadata,
    Column("source", ForeignKey("sources.name"), primary_key=True),
    Column("source_id", String, primary_key=True),
    Column("bar_id", ForeignKey("venues.id"), nullable=False, index=True))
FIELDS = "ID name address website opening_hours ypage rating phone social categories".split()
MAX_RATING_COUNT = 2_147_483_647


def read_rows(path):
    """Последовательно читает строки из JSON или CSV в UTF-8, включая заголовки."""
    if path.suffix.lower() == ".json":
        records = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(records, list):
            raise ValueError("Ожидается JSON-массив карточек")
        columns = [*FIELDS, "rating_count"]
        yield columns
        for record in records:
            if not isinstance(record, dict) or not set(FIELDS).issubset(record):
                raise ValueError("Некорректные поля карточки в JSON")
            yield [record.get(key) for key in columns]
    elif path.suffix.lower() == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as stream:
            sample = stream.read(8192).splitlines()[0]
            stream.seek(0)
            yield from csv.reader(stream, dialect=csv.Sniffer().sniff(sample, delimiters=",;\t"))
    else:
        raise ValueError("Поддерживаются JSON и CSV")


def structured(value, kind):
    """Приводит значение ячейки к списку или словарю для хранения в JSON."""
    if isinstance(value, kind):
        return value
    if not value:
        return kind()
    try:
        parsed = json.loads(value)
    except ValueError:
        try:
            parsed = ast.literal_eval(value)
        except (ValueError, SyntaxError):
            parsed = value
    if isinstance(parsed, kind):
        return parsed
    if kind is list:
        return [str(parsed)]
    raise ValueError(f"Некорректное расписание: {value}")


def yandex_org_id(url):
    """Извлекает ID организации из ссылки Яндекс Карт."""
    link = urlsplit(str(url or ""))
    if link.hostname in ("yandex.ru", "www.yandex.ru", "yandex.com", "www.yandex.com"):
        match = re.search(r"/org/(?:[^/]+/)?([0-9]+)(?=/|$)", link.path)
        if match:
            return match[1]
    return None


def venue_identity(name, address, url, source, source_id):
    """Находит общий ключ заведения независимо от номера строки в выгрузке."""
    org_id = yandex_org_id(url)
    if org_id is not None:
        return "yandex:" + org_id
    if name and address:
        return "address:" + json.dumps([" ".join(v.casefold().split()) for v in (name, address)], ensure_ascii=False)
    return "source:" + json.dumps([source, source_id], ensure_ascii=False)


def migrate_venues(db):
    """Переносит карточки, станции и пользовательские пометки из прежней схемы."""
    legacy = MetaData()
    old = Table("bars", legacy, autoload_with=db)
    tags = Table("bar_categories", legacy, autoload_with=db)
    old_tags = {}
    for bar_id, category in db.execute(select(tags.c.bar_id, tags.c.category)):
        old_tags.setdefault(bar_id, set()).add(category)
    known = {}
    for row in db.execute(select(old).order_by(old.c.id)).mappings():
        key = venue_identity(row["name"], row["address"], row["ypage"], row["source"], row["source_id"])
        if key not in known:
            values = {c.name:row[c.name] for c in bars.c if c.name in row}
            db.execute(insert(bars).values(**values, identity=key))
            known[key] = (row["id"], set())
        bar_id, assigned = known[key]
        if row.get("is_deleted"):
            db.execute(update(bars).where(bars.c.id == bar_id).values(is_deleted=True))
        if row.get("status", STATUSES[0]) != STATUSES[0]:
            db.execute(update(bars).where(bars.c.id == bar_id, bars.c.status == STATUSES[0]).values(status=row["status"]))
        for label in old_tags.get(row["id"], set()) - assigned:
            db.execute(insert(categories).values(bar_id=bar_id, category=label))
            assigned.add(label)
        db.execute(update(sources).where(sources.c.name == row["source"]).values(metro=row["metro"]))
        if row.get("in_source", True):
            db.execute(insert(entries).values(source=row["source"], source_id=row["source_id"], bar_id=bar_id))
    if known and db.dialect.name == "postgresql":
        db.execute(text("SELECT setval(pg_get_serial_sequence('venues','id'), (SELECT max(id) FROM venues))"))


def lock_catalog(db):
    """Сериализует импорт и изменения схемы до завершения транзакции."""
    if db.dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(831120)"))
    else:
        db.exec_driver_sql("BEGIN IMMEDIATE")


def prepare_schema(db):
    """Create or upgrade the SQL catalog within the current transaction."""
    lock_catalog(db)
    schema = inspect(db)
    migrate = schema.has_table("bars") and not schema.has_table("venues")
    if schema.has_table("sources") and "metro" not in {c["name"] for c in schema.get_columns("sources")}:
        db.exec_driver_sql("ALTER TABLE sources ADD COLUMN metro VARCHAR NOT NULL DEFAULT ''")
    metadata.create_all(db)
    venue_columns = {col["name"] for col in inspect(db).get_columns("venues")}
    timestamp_type = "TIMESTAMP WITH TIME ZONE" if db.dialect.name == "postgresql" else "DATETIME"
    for column in ("created_at", "updated_at"):
        if column not in venue_columns:
            db.exec_driver_sql(f"ALTER TABLE venues ADD COLUMN {column} {timestamp_type}")
    if "rating_count" not in venue_columns:
        db.exec_driver_sql("ALTER TABLE venues ADD COLUMN rating_count INTEGER")
    if "note" not in venue_columns:
        db.exec_driver_sql("ALTER TABLE venues ADD COLUMN note VARCHAR NOT NULL DEFAULT ''")
    if migrate:
        migrate_venues(db)
    if "catalog_accounts" in metadata.tables:
        account_columns = inspect(db).get_columns("catalog_accounts")
        if not any(col["name"] == "must_change" for col in account_columns):
            db.exec_driver_sql("ALTER TABLE catalog_accounts ADD COLUMN must_change BOOLEAN NOT NULL DEFAULT FALSE")


def import_file(path, metro, only_new=False):
    """Читает файл и передаёт карточки в общий импорт каталога."""
    def records():
        rows = read_rows(path)
        headers = [str(v).strip() for v in next(rows, ())]
        missing = set(FIELDS) - set(headers)
        if missing:
            raise ValueError(f"Отсутствуют столбцы: {', '.join(sorted(missing))}")
        for number, values in enumerate(rows, 2):
            if any(v is not None and v != "" for v in values):
                yield number, dict(zip(headers, values))

    return import_rows(path.name, metro, records(), only_new)


def import_rows(source, metro, rows, only_new=False):
    """Заменяет связи одного источника за транзакцию, сохраняя карточки и ручные пометки."""
    metro = metro.strip()
    if not metro:
        raise ValueError("Укажите станцию метро")
    with engine.begin() as db:
        prepare_schema(db)
        if not save_source(db, source, metro, only_new):
            return
        source_entries = entries.c.source == source
        previous_bars = set(db.scalars(select(entries.c.bar_id).where(source_entries)))
        db.execute(delete(entries).where(source_entries))
        skipped = 0
        seen = set()
        station_only_bars = set()
        for number, row in rows:
            name = str(row["name"] or "").strip()
            if not name:
                skipped += 1
                continue
            if row["ID"] in (None, ""):
                raise ValueError(f"Строка {number}: требуется ID и название")
            key = str(row["ID"])
            if key in seen:
                raise ValueError(f"Строка {number}: повторяется ID {key}")
            seen.add(key)
            address = str(row["address"] or "").strip()
            identity = venue_identity(name, address, row["ypage"], source, key)
            bar_id = db.scalar(select(bars.c.id).where(bars.c.identity == identity))
            if bar_id is not None and (
                bar_id in station_only_bars
                or (bar_id not in previous_bars and is_new_station(db, bar_id, metro))
            ):
                station_only_bars.add(bar_id)
                db.execute(insert(entries).values(source=source, source_id=key, bar_id=bar_id))
                continue
            rating = row["rating"]
            entry = dict(name=name, address=address,
                         website=row["website"], ypage=row["ypage"],
                         search_text=f"{name} {address}".casefold(),
                         rating=float(str(rating).replace(",", ".")) if rating not in (None, "") else None,
                         phone=structured(row["phone"], list), social=structured(row["social"], list),
                         opening_hours=structured(row["opening_hours"], dict))
            rating_count = row.get("rating_count")
            if rating_count is not None and str(rating_count).strip():
                count = int(str(rating_count))
                if not 0 <= count <= MAX_RATING_COUNT:
                    raise ValueError(f"Строка {number}: некорректное количество оценок")
                entry["rating_count"] = count
            if bar_id is None:
                bar_id = db.execute(insert(bars).values(**entry, identity=identity)).inserted_primary_key[0]
            else:
                db.execute(update(bars).where(bars.c.id == bar_id).values(**entry))
            db.execute(insert(entries).values(source=source, source_id=key, bar_id=bar_id))
            replace_categories(db, bar_id, structured(row["categories"], list))

        return len(seen), skipped


def save_source(db, source, metro, only_new=False, *, allow_metro_change=True):
    """Создаёт источник или обновляет его станцию."""
    old_metro = db.scalar(select(sources.c.metro).where(sources.c.name == source))
    if old_metro is None:
        db.execute(insert(sources).values(name=source, metro=metro))
    elif only_new:
        return False
    elif old_metro != metro:
        if not allow_metro_change:
            raise ValueError(f"Источник уже привязан к станции «{old_metro}». Укажите другой source для «{metro}».")
        db.execute(update(sources).where(sources.c.name == source).values(metro=metro))
    return True


def is_new_station(db, bar_id, metro):
    """Проверяет, что у бара уже есть станции и добавляется ещё одна."""
    stations = db.scalars(select(sources.c.metro).select_from(entries.join(sources))
                         .where(entries.c.bar_id == bar_id, sources.c.metro != "").distinct()).all()
    return bool(stations) and metro not in stations


def replace_categories(db, bar_id, labels):
    """Сохраняет список категорий без повторов."""
    db.execute(delete(categories).where(categories.c.bar_id == bar_id))
    for label in dict.fromkeys(labels):
        db.execute(insert(categories).values(bar_id=bar_id, category=label))


def nonempty_bar_fields(row):
    return {field: value for field, value in row.items()
            if field != "ID" and value not in (None, "", [], {})}


def update_bar_fields(db, bar, values):
    """Обновляет поля карточки, поиск и категории в одной транзакции."""
    labels = values.pop("categories", None)
    if "name" in values or "address" in values:
        name = values.get("name", bar["name"])
        address = values.get("address", bar["address"]) or ""
        values["search_text"] = f"{name} {address}".casefold()
    if values or labels:
        db.execute(update(bars).where(bars.c.id == bar["id"]).values(**values))
    if labels:
        replace_categories(db, bar["id"], labels)


def refresh_verified_bar(db, bar_id, verified_url, card):
    """Обновляет существующий бар, пока он привязан к проверенной организации."""
    lock_catalog(db)
    bar = db.execute(select(bars).where(bars.c.id == bar_id, ~bars.c.is_deleted)
                     .with_for_update()).mappings().one_or_none()
    org_id = yandex_org_id(verified_url)
    if bar is None or org_id is None or yandex_org_id(bar["ypage"]) != org_id:
        return False
    values = {field: value for field, value in nonempty_bar_fields(card).items()
              if field != "ypage" and (field in FIELDS or field == "rating_count")}
    update_bar_fields(db, bar, values)
    return True


def save_imported_bar(db, bar, values, identity, source, key, number):
    """Сохраняет карточку и пересчитывает поиск и ключ при правке её названия, адреса или ссылки."""
    if bar is None:
        if "name" not in values:
            raise ValueError(f"Строка {number}: для нового бара требуется название")
        labels = values.pop("categories", None)
        defaults = {"address": "", "phone": [], "social": [], "opening_hours": {}}
        values = {**defaults, **values}
        search_text = f"{values['name']} {values['address']}".casefold()
        bar_id = db.execute(insert(bars).values(**values, identity=identity,
                                                search_text=search_text)).inserted_primary_key[0]
        if labels:
            replace_categories(db, bar_id, labels)
        return bar_id

    if {"name", "address", "ypage"}.intersection(values):
        name = values.get("name", bar["name"])
        address = values.get("address", bar["address"]) or ""
        ypage = values.get("ypage", bar["ypage"])
        new_identity = venue_identity(name, address, ypage, source, key)
        if new_identity != bar["identity"]:
            duplicate = db.scalar(select(bars.c.id).where(bars.c.identity == new_identity))
            if duplicate is not None:
                raise ValueError(f"Строка {number}: название, адрес или ссылка соответствуют другой карточке")
            values["identity"] = new_identity
    update_bar_fields(db, bar, values)
    return bar["id"]


def upsert_rows(source, metro, rows, *, schema_ready=False, update_existing=True):
    """Добавляет новые карточки и при необходимости обновляет существующие."""
    with engine.begin() as db:
        if schema_ready:
            lock_catalog(db)
        else:
            prepare_schema(db)
        return apply_import_rows(db, source, metro, rows, update_existing=update_existing).imported


class ImportCounts(NamedTuple):
    imported: int
    added_stations: int


def apply_import_rows(db: Connection, source: str, metro: str, rows: Iterable[dict[str, Any]], *,
                      update_existing: bool = True, add_stations: bool = False) -> ImportCounts:
    """Записывает карточки в транзакции с уже захваченной блокировкой каталога."""
    if update_existing:
        save_source(db, source, metro, allow_metro_change=False)
    seen = set()
    station_only_bars = set()
    imported = 0
    added_stations = 0
    for number, row in enumerate(rows, 1):
        key = str(row["ID"])
        if key in seen:
            raise ValueError(f"Строка {number}: повторяется ID {key}")
        seen.add(key)
        values = nonempty_bar_fields(row)
        identity = venue_identity(values.get("name"), values.get("address"), values.get("ypage"), source, key)
        link = (entries.c.source == source, entries.c.source_id == key)
        linked = db.execute(select(bars).join(entries).where(*link)).mappings().one_or_none()
        bar = linked
        if linked is None or (identity.startswith("yandex:") and identity != linked["identity"]):
            # Карточка Яндекс Карт имеет приоритет перед номером строки в выгрузке.
            bar = db.execute(select(bars).where(bars.c.identity == identity)).mappings().one_or_none()
            if bar is None and linked is not None and not linked["identity"].startswith("yandex:"):
                bar = linked
        if not update_existing:
            if add_stations and linked is not None and linked["identity"] != identity:
                raise ValueError(f"Строка {number}: ID {key} уже связан с другой карточкой")
            if bar is not None:
                if add_stations and linked is None and not bar["is_deleted"]:
                    existing = select(entries.c.bar_id).join(sources).where(
                        entries.c.bar_id == bar["id"], sources.c.metro == metro)
                    if db.scalar(existing.limit(1)) is None:
                        save_source(db, source, metro, allow_metro_change=False)
                        db.execute(insert(entries).values(source=source, source_id=key, bar_id=bar["id"]))
                        added_stations += 1
                continue
            if linked is not None:
                raise ValueError(f"Строка {number}: ID {key} уже связан с другой карточкой")
            if not imported:
                save_source(db, source, metro, allow_metro_change=False)
        if bar is not None and (bar["id"] in station_only_bars or is_new_station(db, bar["id"], metro)):
            bar_id = bar["id"]
            station_only_bars.add(bar_id)
        else:
            bar_id = save_imported_bar(db, bar, values, identity, source, key, number)
        if linked is None:
            db.execute(insert(entries).values(source=source, source_id=key, bar_id=bar_id))
        elif linked["id"] != bar_id:
            db.execute(update(entries).where(*link).values(bar_id=bar_id))
        imported += 1
    return ImportCounts(imported, added_stations)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("file", type=Path)
    parser.add_argument("--metro", required=True)
    args = parser.parse_args()
    import_file(args.file, args.metro)

