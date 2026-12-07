"""Последовательно выполняет задания PostgreSQL в отдельном контейнере."""
import os
import signal
import subprocess

import psutil
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from catalog import engine
from parser_jobs import dispatch_due_schedules, job_records, jobs, schedule_slot

PARSERS = Path(__file__).resolve().parent / "parser"
DATA = Path("/data/jobs")
SCHEDULE_TIMEZONE = ZoneInfo("Europe/Moscow")


def log_event(job, message):
    """Записывает событие воркера в тот же журнал, что и вывод парсера."""
    stamp = time.strftime("%Y-%m-%d %H:%M:%SZ", time.gmtime())
    with (DATA / str(job.id) / "parser.log").open("a", encoding="utf8") as log:
        print(f"{stamp} [worker] Задача №{job.id} ({job.kind}) | {message}", file=log)


def ensure_job_link(link, target):
    if not link.is_symlink():
        link.symlink_to(target, target_is_directory=target.is_dir())
    elif link.resolve() != target.resolve():
        raise ValueError(f"Некорректный источник данных задачи: {link.name}")


def run_parser(job, db, poll_schedules):
    """Запускает штатный CLI в отдельной папке задачи."""
    directory = DATA / str(job.id)
    resuming = directory.is_dir()
    directory.mkdir(parents=True, exist_ok=True)
    log_event(job, "Возобновление с сохранённых результатов" if resuming else "Подготовка запуска")
    if job.kind == "link":
        ensure_job_link(directory / "metro_stations.json", PARSERS / "metro_stations.json")
        args = ["link_parser.py", "bar"]
    elif job.kind == "verify":
        args = ["verify_bars.py", str(job.id)]
    else:
        args = ["info_parser.py", "bar", "--format", "json", "--save-to-catalog"]
        if job.retry_unprocessed:
            log_event(job, "Повторный сбор карточек по проблемным ссылкам")
            args.append("--retry-unprocessed")
        else:
            links = DATA / str(job.link_job_id) / "links"
            if not (links / "bar").is_dir():
                raise ValueError("В исходной задаче нет каталога ссылок")
            ensure_job_link(directory / "links", links)
    with (directory / "parser.log").open("ab") as log:
        process = subprocess.Popen([sys.executable, "-u", str(PARSERS / args[0]), *args[1:]],
                                   cwd=directory, start_new_session=True, stdout=log, stderr=subprocess.STDOUT)
    started = time.monotonic()
    next_report = started + 60
    try:
        while process.poll() is None:
            status = db.scalar(select(jobs.c.status).where(jobs.c.id == job.id))
            db.commit()
            poll_schedules()
            if status == "cancelling":
                log_event(job, "Получен запрос на прерывание. Останавливаю парсер и браузер")
                break
            now = time.monotonic()
            if now >= next_report:
                log_event(job, f"Процесс парсера активен | прошло {int(now-started)} с")
                next_report = now + 60
            time.sleep(1)
        if process.returncode:
            raise RuntimeError(f"Парсер завершился с кодом {process.returncode}")
    finally:
        if process.poll() is None:
            # ChromeDriver can start Chrome in a separate process group.
            descendants = psutil.Process(process.pid).children(recursive=True)
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            for child in descendants:
                try:
                    child.kill()
                except psutil.NoSuchProcess:
                    pass
            process.wait()
            psutil.wait_procs(descendants, timeout=5)



def main():
    """Блокировка PostgreSQL оставляет одного исполнителя задач."""
    with engine.connect() as db:
        db.execute(text("SELECT pg_advisory_lock(831121)"))
        db.execute(jobs.update().where(jobs.c.status == "running").values(
            status="failed", error="Работа воркера была прервана"))
        db.commit()
        db.execute(jobs.update().where(jobs.c.status == "cancelling").values(status="cancelled"))
        db.commit()
        last_checked = None

        def poll_schedules():
            nonlocal last_checked
            now = datetime.now(SCHEDULE_TIMEZONE)
            slot = schedule_slot(now)
            if slot == last_checked:
                return
            try:
                with db.begin():
                    dispatch_due_schedules(db, now)
            except SQLAlchemyError as exc:
                print(f"Не удалось проверить расписание: {exc}", flush=True)
            else:
                last_checked = slot

        while True:
            poll_schedules()
            job = db.execute(job_records().where(jobs.c.status == "queued").order_by(jobs.c.id)
                             .limit(1).with_for_update()).first()
            if job is None:
                db.commit()
                time.sleep(2)
                continue
            task = jobs.update().where(jobs.c.id == job.id)
            db.execute(task.values(status="running"))
            db.commit()
            try:
                run_parser(job, db, poll_schedules)
            except Exception as exc:
                outcome = {"status": "failed", "error": str(exc)}
            else:
                outcome = {"status": "succeeded"}
            db.execute(task.where(jobs.c.status == "running").values(**outcome))
            db.execute(task.where(jobs.c.status == "cancelling").values(status="cancelled"))
            final_status = db.scalar(select(jobs.c.status).where(jobs.c.id == job.id))
            db.commit()
            message = {"failed": "Ошибка", "succeeded": "Процесс парсера завершён", "cancelled": "Задача прервана"}[final_status]
            if outcome.get("error"):
                message += ": " + outcome["error"]
            try:
                log_event(job, message)
            except OSError as exc:
                print(f"Не удалось обновить журнал задачи №{job.id}: {exc}", flush=True)


if __name__ == "__main__":
    main()
