"""Задачи парсинга для основного сервиса и воркера."""
from calendar import monthrange

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, ForeignKeyConstraint, Integer, String, Table, func, select, text
from catalog import bars, metadata, refresh_verified_bar

ACTIVE_JOB_STATUSES = ("queued", "running", "cancelling")
SCHEDULE_KINDS = ("link", "info", "verify")

jobs = Table("parser_jobs", metadata,
             Column("id", Integer, primary_key=True),
             Column("kind", String, nullable=False),
             Column("link_job_id", ForeignKey("parser_jobs.id")),
             Column("status", String, nullable=False, server_default="queued"),
             Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
             Column("error", String))

info_retries = Table("parser_info_retries", metadata,
                     Column("job_id", ForeignKey("parser_jobs.id"), primary_key=True))


checks = Table("venue_checks", metadata,
               Column("job_id", ForeignKey("parser_jobs.id"), primary_key=True),
               Column("bar_id", ForeignKey("venues.id"), primary_key=True),
               Column("result", String, nullable=False),
               Column("reason", String, nullable=False),
               Column("url", String))

check_reviews = Table("venue_check_reviews", metadata,
                      Column("job_id", Integer, primary_key=True),
                      Column("bar_id", Integer, primary_key=True),
                      Column("decision", String, nullable=False),
                      ForeignKeyConstraint(("job_id", "bar_id"), ("venue_checks.job_id", "venue_checks.bar_id")))

recheck_targets = Table("venue_recheck_targets", metadata,
                        Column("job_id", ForeignKey("parser_jobs.id"), primary_key=True),
                        Column("bar_id", Integer, primary_key=True),
                        Column("source_job_id", Integer, nullable=False),
                        ForeignKeyConstraint(("source_job_id", "bar_id"), ("venue_checks.job_id", "venue_checks.bar_id")))

schedules = Table("parser_schedules", metadata,
                  Column("kind", String, primary_key=True),
                  Column("enabled", Boolean, nullable=False),
                  Column("frequency", String, nullable=False),
                  Column("day", Integer, nullable=False),
                  Column("time", String(5), nullable=False),
                  Column("last_slot", String(16)),
                  Column("last_result", String))


def lock_job_start(db):
    """Защищает проверку и создание задачи от одновременного запуска в другом запросе."""
    if db.dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(831122)"))
    else:
        db.exec_driver_sql("BEGIN IMMEDIATE")


def active_job_id(db):
    return db.scalar(select(jobs.c.id).where(jobs.c.status.in_(ACTIVE_JOB_STATUSES)).limit(1))


def successful_link_jobs():
    return select(jobs.c.id).where(jobs.c.kind == "link", jobs.c.status == "succeeded")


def job_records():
    recheck_of = select(recheck_targets.c.source_job_id).where(recheck_targets.c.job_id == jobs.c.id).limit(1)
    retry_unprocessed = select(info_retries.c.job_id).where(info_retries.c.job_id == jobs.c.id).exists()
    return select(jobs, recheck_of.scalar_subquery().label("recheck_of"),
                  retry_unprocessed.label("retry_unprocessed"))


def verification_bars(db, job_id):
    """Выбирает бары без результата в этой задаче или более новой проверке."""
    targets = select(recheck_targets.c.bar_id).where(recheck_targets.c.job_id == job_id)
    checked = select(checks.c.bar_id).where(checks.c.job_id >= job_id)
    query = select(bars.c.id, bars.c.name, bars.c.ypage).where(~bars.c.is_deleted, bars.c.id.not_in(checked))
    if db.scalar(targets.limit(1)) is not None:
        query = query.where(bars.c.id.in_(targets))
    return db.execute(query.order_by(bars.c.id)).all()


def save_verification_result(db, job_id, bar_id, url, result, message, *, details=None):
    """Сохраняет итог проверки вместе с обновлением карточки, если её удалось прочитать."""
    if result == "found" and details is not None:
        if refresh_verified_bar(db, bar_id, url, details):
            message = f"{message}. Данные обновлены"
        else:
            result, message = "unknown", "Бар удалён или его ссылка изменилась во время проверки"
    db.execute(checks.insert().values(job_id=job_id, bar_id=bar_id, result=result, reason=message, url=url))
    return message


def schedule_slot(now):
    """Возвращает ключ календарной минуты в часовом поясе расписания."""
    return now.strftime("%Y-%m-%dT%H:%M")


def dispatch_due_schedules(db, now):
    """Принимает не более одного запуска и записывает решение для каждой наступившей настройки."""
    lock_job_start(db)
    slot = schedule_slot(now)
    candidates = db.execute(select(schedules).where(
        schedules.c.enabled.is_(True), schedules.c.time == slot[-5:],
        schedules.c.last_slot.is_(None) | (schedules.c.last_slot < slot),
    )).mappings().all()
    last_day = monthrange(now.year, now.month)[1]
    due = {row["kind"] for row in candidates if (
        now.isoweekday() == row["day"] if row["frequency"] == "weekly"
        else now.day == min(row["day"], last_day)
    )}
    if not due:
        return

    occupied = active_job_id(db) is not None
    for kind in SCHEDULE_KINDS:
        if kind not in due:
            continue
        if occupied:
            result = "busy"
        else:
            link_id = db.scalar(successful_link_jobs().order_by(jobs.c.id.desc()).limit(1)) if kind == "info" else None
            if kind == "info" and link_id is None:
                result = "no_links"
            else:
                db.execute(jobs.insert().values(kind=kind, link_job_id=link_id))
                occupied = True
                result = "started"
        db.execute(schedules.update().where(schedules.c.kind == kind)
                   .values(last_slot=slot, last_result=result))
