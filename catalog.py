import ast
import csv
from datetime import datetime, timezone
import json
import os
import re
from urllib.parse import urlsplit
from pathlib import Path

from openpyxl import load_workbook
from sqlalchemy import (JSON, Boolean, Column, DateTime, Float, ForeignKey, Integer, MetaData, String,
                        Table, create_engine, delete, insert, inspect, select, text, update)

engine = create_engine(os.environ.get("DATABASE_URL", "sqlite:///snaqs.db"))
STATUSES = ("Не посещён", "Посещён", "Переговоры", "Подписан", "Перестал", "Отказался")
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
    Column("ypage", String), Column("rating", Float), Column("phone", JSON),
    Column("social", JSON), Column("opening_hours", JSON), Column("search_text", String, nullable=False),
    Column("status", String, nullable=False, server_default=STATUSES[0]),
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


def read_rows(path):
    """Последовательно читает строки из JSON, активного листа XLSX или CSV в UTF-8, включая заголовки."""
    if path.suffix.lower() == ".json":
        records = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(records, list):
            raise ValueError("Ожидается JSON-массив карточек")
        yield FIELDS
        for record in records:
            if not isinstance(record, dict) or not set(FIELDS).issubset(record):
                raise ValueError("Некорректные поля карточки в JSON")
            yield [record[key] for key in FIELDS]
    elif path.suffix.lower() == ".xlsx":
        book = load_workbook(path, read_only=True, data_only=True)
        try:
            yield from book.active.values
        finally:
            book.close()
    elif path.suffix.lower() == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as stream:
            sample = stream.read(8192).splitlines()[0]
            stream.seek(0)
            yield from csv.reader(stream, dialect=csv.Sniffer().sniff(sample, delimiters=",;\t"))
    else:
        raise ValueError("Поддерживаются JSON, XLSX и CSV")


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


def venue_identity(name, address, url, source, source_id):
    """Находит общий ключ заведения независимо от номера строки в выгрузке."""
    link = urlsplit(str(url or ""))
    if link.hostname in ("yandex.ru", "www.yandex.ru", "yandex.com", "www.yandex.com"):
        match = re.search(r"/org/(?:[^/]+/)?([0-9]+)/?$", link.path)
        if match:
            return "yandex:" + match[1]
    if address:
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


def prepare_schema(db):
    """Create or upgrade the SQL catalog within the current transaction."""
    if engine.dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(831120)"))
    else:
        db.exec_driver_sql("BEGIN IMMEDIATE")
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
    if migrate:
        migrate_venues(db)
    if "catalog_accounts" in metadata.tables:
        account_columns = inspect(db).get_columns("catalog_accounts")
        if not any(col["name"] == "must_change" for col in account_columns):
            db.exec_driver_sql("ALTER TABLE catalog_accounts ADD COLUMN must_change BOOLEAN NOT NULL DEFAULT FALSE")


def import_file(path, metro, only_new=False):
    """Заменяет связи одного файла за транзакцию, сохраняя карточки и ручные пометки."""
    metro = metro.strip()
    if not metro:
        raise ValueError("Укажите станцию метро")
    with engine.begin() as db:
        prepare_schema(db)
        source = db.scalar(select(sources.c.name).where(sources.c.name == path.name))
        if source and only_new:
            return
        if source:
            db.execute(delete(entries).where(entries.c.source == path.name))
            db.execute(update(sources).where(sources.c.name == path.name).values(metro=metro))
        else:
            db.execute(insert(sources).values(name=path.name, metro=metro))
        skipped = 0
        seen = set()
        rows = read_rows(path)
        headers = [str(v).strip() for v in next(rows, ())]
        missing = set(FIELDS) - set(headers)
        if missing:
            raise ValueError(f"Отсутствуют столбцы: {', '.join(sorted(missing))}")
        for number, values in enumerate(rows, 2):
            if not any(v is not None and v != "" for v in values):
                continue
            row = dict(zip(headers, values))
            name = str(row["name"] or "").strip()
            if not name:
                skipped += 1
                continue
            if row["ID"] in (None, ""):
                raise ValueError(f"Строка {number}: требуется ID и название")
            address = str(row["address"] or "").strip()
            rating = row["rating"]
            entry = dict(name=name, address=address,
                         website=row["website"], ypage=row["ypage"],
                         search_text=f"{name} {address}".casefold(),
                         rating=float(str(rating).replace(",", ".")) if rating not in (None, "") else None,
                         phone=structured(row["phone"], list), social=structured(row["social"], list),
                         opening_hours=structured(row["opening_hours"], dict))
            key = str(row["ID"])
            if key in seen:
                raise ValueError(f"Строка {number}: повторяется ID {key}")
            seen.add(key)
            identity = venue_identity(name, address, row["ypage"], path.name, key)
            bar_id = db.scalar(select(bars.c.id).where(bars.c.identity == identity))
            if bar_id is None:
                bar_id = db.execute(insert(bars).values(**entry, identity=identity)).inserted_primary_key[0]
            else:
                db.execute(update(bars).where(bars.c.id == bar_id).values(**entry))
                db.execute(delete(categories).where(categories.c.bar_id == bar_id))
            db.execute(insert(entries).values(source=path.name, source_id=key, bar_id=bar_id))
            for category in dict.fromkeys(structured(row["categories"], list)):
                db.execute(insert(categories).values(bar_id=bar_id, category=category))

        return len(seen), skipped


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("file", type=Path)
    parser.add_argument("--metro", required=True)
    args = parser.parse_args()
    import_file(args.file, args.metro)

