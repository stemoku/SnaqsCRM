"""Однократный перенос содержимого прежнего каталога jobs в базу."""

import argparse
import json
from pathlib import Path
import re
import sys

from sqlalchemy import select

from catalog import engine, prepare_schema
from parser_jobs import jobs, worker_cutoff, workers
from parser_storage import LOG_TAIL_BYTES, cards, failures, links, logs, positions, screenshots


STATION_FILENAME = re.compile(r"Москва Метро (.+) Бар\.json")
ARTIFACTS = (links, cards, positions, failures, logs, screenshots)


def regular_file(path):
    return path.resolve() == path and path.is_file()


def station_files(directory):
    for path in sorted(directory.glob("*.json")):
        match = STATION_FILENAME.fullmatch(path.name)
        if match and regular_file(path):
            yield match[1], json.loads(path.read_text(encoding="utf-8"))


def migrate_links(db, job_id, directory):
    for station, data in station_files(directory / "links" / "bar"):
        urls = data["1"]
        if not isinstance(urls, list) or any(not isinstance(url, str) or not url.strip() for url in urls):
            raise ValueError(f"Некорректные ссылки станции {station}")
        db.execute(links.insert().values(job_id=job_id, station=station, urls=urls))


def migrate_cards(db, job_id, directory):
    for station, records in station_files(directory):
        if not isinstance(records, list) or any(
            not isinstance(record, dict) or not {"ID", "ypage"}.issubset(record) for record in records
        ):
            raise ValueError(f"Некорректные карточки станции {station}")
        if records:
            db.execute(cards.insert(), [dict(job_id=job_id, station=station, card=record) for record in records])
    for station, state in station_files(directory / ".progress"):
        position, link = state["position"], state["link"]
        if type(position) is not int or position < 1 or not isinstance(link, str):
            raise ValueError(f"Некорректная позиция станции {station}")
        db.execute(positions.insert().values(job_id=job_id, station=station, position=position, link=link))

    skipped = directory / "unprocessed.json"
    if regular_file(skipped):
        records = json.loads(skipped.read_text(encoding="utf-8"))["unprocessed"]
        if not isinstance(records, list):
            raise ValueError("Некорректный список проблемных ссылок")
        unique = {(row["station"], row["link"]): row for row in records}
        for (station, link), row in unique.items():
            db.execute(failures.insert().values(job_id=job_id, station=station, link=link, attempts=row["attempts"],
                                               last_error=row.get("last_error"), updated_at=row.get("updated_at")))


def migrate_job(db, job_id, directory):
    kind = db.scalar(select(jobs.c.kind).where(jobs.c.id == job_id).with_for_update())
    if kind is None:
        return "задача отсутствует в базе"
    if any(db.scalar(select(select(table.c.job_id).where(table.c.job_id == job_id).exists()))
           for table in ARTIFACTS):
        return "данные уже есть в базе"
    if kind == "link":
        migrate_links(db, job_id, directory)
    if kind == "info":
        migrate_cards(db, job_id, directory / "result_output")
    log = directory / "parser.log"
    if regular_file(log):
        with log.open("rb") as source:
            while chunk := source.read(LOG_TAIL_BYTES):
                db.execute(logs.insert().values(job_id=job_id, content=chunk))
    for path in sorted((directory / "result_output" / "errors").glob("*.png")):
        if regular_file(path):
            db.execute(screenshots.insert().values(job_id=job_id, filename=path.name, content=path.read_bytes()))
    return "перенесено"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="папка jobs с каталогами задач")
    root = parser.parse_args().directory.resolve()
    if not root.is_dir():
        parser.error(f"Каталог недоступен: {root}")
    with engine.begin() as db:
        prepare_schema(db)
        if db.scalar(select(workers.c.id).where(workers.c.heartbeat > worker_cutoff(db)).limit(1)):
            parser.error("Остановите воркеры и дождитесь завершения их регистрации")
    errors = 0
    for directory in sorted(root.iterdir()):
        if not re.fullmatch(r"[1-9][0-9]*", directory.name) or directory.is_symlink() or not directory.is_dir():
            continue
        job_id = int(directory.name)
        try:
            with engine.begin() as db:
                result = migrate_job(db, job_id, directory)
            print(f"№{job_id} | {result}")
        except (OSError, ValueError, TypeError, KeyError) as exc:
            errors += 1
            print(f"№{job_id} | ошибка: {exc}", file=sys.stderr)
    return int(bool(errors))


if __name__ == "__main__":
    sys.exit(main())
