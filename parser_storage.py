"""Данные задач парсинга в общей базе приложения и воркеров."""

from contextlib import contextmanager
import os

from sqlalchemy import JSON, Column, ForeignKey, Index, Integer, LargeBinary, String, Table, Text, func, select

import catalog
from parser_jobs import claims, jobs


def job_key(*, primary_key=False):
    return Column("job_id", ForeignKey("parser_jobs.id"), nullable=False, primary_key=primary_key)


links = Table("parser_station_links", catalog.metadata, job_key(primary_key=True),
              Column("station", Text, primary_key=True), Column("urls", JSON, nullable=False))
positions = Table("parser_station_positions", catalog.metadata, job_key(primary_key=True),
                  Column("station", Text, primary_key=True), Column("position", Integer, nullable=False),
                  Column("link", Text, nullable=False))
cards = Table("parser_cards", catalog.metadata, Column("id", Integer, primary_key=True), job_key(),
              Column("station", Text, nullable=False), Column("card", JSON, nullable=False),
              Index("ix_parser_cards_job_station", "job_id", "station", "id"))
failures = Table("parser_link_failures", catalog.metadata, Column("id", Integer, primary_key=True), job_key(),
                 Column("station", Text, nullable=False), Column("link", Text, nullable=False),
                 Column("attempts", Integer, nullable=False), Column("last_error", Text),
                 Column("updated_at", String), Index("ix_parser_link_failures_job_station", "job_id", "station"))
logs = Table("parser_log_chunks", catalog.metadata, Column("id", Integer, primary_key=True), job_key(),
             Column("content", LargeBinary, nullable=False), Index("ix_parser_log_chunks_job", "job_id", "id"))
screenshots = Table("parser_screenshots", catalog.metadata, job_key(primary_key=True),
                    Column("filename", Text, primary_key=True), Column("content", LargeBinary, nullable=False))

LOG_TAIL_BYTES = 65536


class LostJobClaim(RuntimeError):
    """Назначение завершилось, поэтому запись от прежнего воркера отклонена."""


def lock_claim(db, job_id, worker_id, *, cancelling=False):
    state = db.scalar(select(jobs.c.status).where(jobs.c.id == job_id).with_for_update())
    owner = db.scalar(select(claims.c.worker_id).where(claims.c.job_id == job_id))
    valid_states = ("running", "cancelling") if cancelling else ("running",)
    if state not in valid_states or owner != worker_id:
        raise LostJobClaim(f"Задача №{job_id} больше не назначена воркеру")
    return state


def log_query(job_id):
    return select(logs.c.content).where(logs.c.job_id == job_id)


def log_tail(db, job_id):
    parts = []
    size = 0
    truncated = False
    with db.execute(log_query(job_id).order_by(logs.c.id.desc()).execution_options(yield_per=4)) as result:
        for chunk in result.scalars():
            space = LOG_TAIL_BYTES - size
            if len(chunk) > space:
                if space:
                    parts.append(chunk[-space:])
                truncated = True
                break
            parts.append(chunk)
            size += len(chunk)
    return b"".join(reversed(parts)).decode("utf-8", errors="replace"), truncated


def screenshot_names(db, job_id):
    return db.scalars(select(screenshots.c.filename).where(screenshots.c.job_id == job_id)
                      .order_by(screenshots.c.filename.desc())).all()


def failure_count(db, job_id, station=None):
    query = select(func.count()).select_from(failures).where(failures.c.job_id == job_id)
    if station is not None:
        query = query.where(failures.c.station == station)
    return db.scalar(query)


class JobStorage:
    def __init__(self, job_id, worker_id):
        self.job_id = job_id
        self.worker_id = worker_id

    @classmethod
    def from_environment(cls):
        return cls(int(os.environ["SNAQS_JOB_ID"]), os.environ["SNAQS_JOB_WORKER_ID"])

    @contextmanager
    def write(self, *, update_catalog=False):
        with catalog.engine.begin() as db:
            if update_catalog:
                catalog.lock_catalog(db)
            lock_claim(db, self.job_id, self.worker_id)
            yield db

    def linked_stations(self):
        with catalog.engine.connect() as db:
            return set(db.scalars(select(links.c.station).where(links.c.job_id == self.job_id)))

    def save_links(self, station, urls):
        with self.write() as db:
            db.execute(links.insert().values(job_id=self.job_id, station=station, urls=urls))

    def input_links(self, *, retry=False):
        with catalog.engine.connect() as db:
            if retry:
                grouped = {}
                query = select(failures.c.station, failures.c.link).where(failures.c.job_id == self.job_id)
                for station, link in db.execute(query.order_by(failures.c.id)):
                    grouped.setdefault(station, []).append(link)
                return grouped
            source_id = db.scalar(select(jobs.c.link_job_id).where(jobs.c.id == self.job_id))
            query = select(links.c.station, links.c.urls).where(links.c.job_id == source_id)
            return dict(db.execute(query.order_by(links.c.station)).all())

    def station_state(self, station, urls, *, retry=False):
        with catalog.engine.connect() as db:
            saved = db.scalars(select(cards.c.card).where(cards.c.job_id == self.job_id, cards.c.station == station)
                               .order_by(cards.c.id)).all()
            if retry:
                return saved, 0
            row = db.execute(select(positions.c.position, positions.c.link).where(
                positions.c.job_id == self.job_id, positions.c.station == station)).first()
        if row and 1 <= row.position <= len(urls) and urls[row.position - 1] == row.link:
            return saved, row.position
        return saved, 0

    def finish_card(self, station, url, position, *, card=None, source=None, failure=None, retry=False):
        """Фиксирует результат, запись каталога и позицию одной транзакцией."""
        with self.write(update_catalog=card is not None and source is not None) as db:
            if card is not None:
                if source is not None:
                    catalog.apply_import_rows(db, source, station, [card])
                db.execute(cards.insert().values(job_id=self.job_id, station=station, card=card))
            db.execute(failures.delete().where(failures.c.job_id == self.job_id, failures.c.station == station,
                                               failures.c.link == url))
            if failure is not None:
                db.execute(failures.insert().values(job_id=self.job_id, station=station, link=url, **failure))
            if not retry:
                key = dict(job_id=self.job_id, station=station)
                values = dict(position=position, link=url)
                updated = db.execute(positions.update().where(positions.c.job_id == self.job_id,
                                                              positions.c.station == station).values(**values))
                if not updated.rowcount:
                    db.execute(positions.insert().values(**key, **values))

    def screenshot(self, filename, png):
        with self.write() as db:
            db.execute(screenshots.insert().values(job_id=self.job_id, filename=filename, content=png))

    def screenshot_names(self):
        with catalog.engine.connect() as db:
            return screenshot_names(db, self.job_id)

    def failed_count(self, station):
        with catalog.engine.connect() as db:
            return failure_count(db, self.job_id, station)
