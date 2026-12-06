"""Подготавливает каталог и учётную запись на dev стенде."""

from sqlalchemy import select

from access import accounts, grant
from catalog import engine, prepare_schema, sources, upsert_rows
from fixtures import INITIAL_CARDS, source_name


def main():
    with engine.begin() as db:
        prepare_schema(db)
        has_user = db.scalar(select(accounts.c.username).where(accounts.c.username == "demo")) is not None
        existing_sources = set(db.scalars(select(sources.c.name)))

    if not has_user:
        grant("demo", "snaqs-demo-local")

    for station, cards in INITIAL_CARDS.items():
        source = source_name(station)
        if source not in existing_sources:
            upsert_rows(source, station, cards, schema_ready=True)


if __name__ == "__main__":
    main()
