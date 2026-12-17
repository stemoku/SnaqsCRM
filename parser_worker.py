"""Выполняет одну назначенную задачу из общей очереди PostgreSQL."""
from contextlib import contextmanager
import fcntl
import os
import signal
import socket
import subprocess

import psutil
import sys
import time
from datetime import datetime
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, select
from sqlalchemy.exc import SQLAlchemyError
from catalog import engine
from parser_jobs import (claims, dispatch_due_schedules, job_records, jobs, require_shared_storage,
                         schedule_slot, worker_cutoff, workers)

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


def run_parser(job, db, worker_id, lock_fd, poll_schedules):
    """Запускает штатный CLI в отдельной папке задачи."""
    directory = DATA / str(job.id)
    resuming = (directory / "parser.log").is_file()
    directory.mkdir(parents=True, exist_ok=True)
    log_event(job, "Возобновление с сохранённых результатов" if resuming else "Подготовка запуска")
    if job.kind == "link":
        ensure_job_link(directory / "metro_stations.json", PARSERS / "metro_stations.json")
        args = ["link_parser.py", "bar"]
    elif job.kind == "verify":
        args = ["verify_bars.py", str(job.id)]
    else:
        args = ["info_parser.py", "bar", "--format", "json", "--save-to-catalog", "--schema-ready"]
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
                                   cwd=directory, start_new_session=True, stdout=log, stderr=subprocess.STDOUT,
                                   pass_fds=(lock_fd,))
    started = time.monotonic()
    next_report = started + 60
    next_recovery = started + 5
    try:
        while process.poll() is None:
            with db.begin():
                heartbeat(db, worker_id)
                status = db.scalar(select(jobs.c.status).join(claims).where(
                    jobs.c.id == job.id, claims.c.worker_id == worker_id))
            poll_schedules()
            if status == "cancelling":
                log_event(job, "Получен запрос на прерывание. Останавливаю парсер и браузер")
                break
            if status != "running":
                raise RuntimeError("Назначение задачи потеряно")
            now = time.monotonic()
            if now >= next_recovery:
                recover_abandoned_jobs(db)
                next_recovery = now + 5
            if now >= next_report:
                log_event(job, f"Процесс парсера активен | прошло {int(now-started)} с")
                next_report = now + 60
            time.sleep(1)
        if process.returncode:
            raise RuntimeError(f"Парсер завершился с кодом {process.returncode}")
    finally:
        if process.poll() is None:
            # ChromeDriver can start Chrome in a separate process group.
            try:
                descendants = psutil.Process(process.pid).children(recursive=True)
            except psutil.NoSuchProcess:
                descendants = []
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


def job_lock(job_id):
    """Блокировка общего каталога сохраняется и у процесса парсера."""
    directory = DATA.resolve() / str(job_id)
    if directory.resolve() != directory:
        raise ValueError(f"Некорректный каталог задачи №{job_id}")
    directory.mkdir(parents=True, exist_ok=True)
    fd = os.open(directory / ".worker.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    lock = os.fdopen(fd, "rb+")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        return None
    except OSError:
        lock.close()
        raise
    return lock


def heartbeat(db, worker_id):
    db.execute(workers.update().where(workers.c.id == worker_id).values(heartbeat=func.now()))


def abandoned_jobs(db):
    return select(jobs.c.id).select_from(jobs.outerjoin(claims).outerjoin(workers)).where(
        jobs.c.status.in_(("running", "cancelling")),
        (workers.c.heartbeat <= worker_cutoff(db)) | workers.c.id.is_(None))


def recover_abandoned_jobs(db):
    with db.begin():
        abandoned = db.scalars(abandoned_jobs(db)).all()
    for job_id in abandoned:
        lock = job_lock(job_id)
        if lock is None:
            continue
        with lock, db.begin():
            if db.scalar(abandoned_jobs(db).where(jobs.c.id == job_id)) is None:
                continue
            task = jobs.update().where(jobs.c.id == job_id)
            db.execute(task.where(jobs.c.status == "running").values(
                status="failed", error="Потеряно соединение с воркером. Задачу можно продолжить."))
            db.execute(task.where(jobs.c.status == "cancelling").values(status="cancelled"))
            db.execute(delete(claims).where(claims.c.job_id == job_id))
    with db.begin():
        db.execute(delete(workers).where(workers.c.heartbeat <= worker_cutoff(db),
                                         workers.c.id.not_in(select(claims.c.worker_id))))


@contextmanager
def claim_job(db, worker_id):
    with db.begin():
        queued = db.scalars(select(jobs.c.id).where(jobs.c.status == "queued").order_by(jobs.c.id)).all()
    for job_id in queued:
        lock = job_lock(job_id)
        if lock is None:
            continue
        with lock:
            with db.begin():
                job = db.execute(job_records().where(jobs.c.id == job_id, jobs.c.status == "queued")
                                 .with_for_update(of=jobs, skip_locked=True)).first()
                if job is None:
                    continue
                db.execute(claims.insert().values(job_id=job_id, worker_id=worker_id))
                db.execute(jobs.update().where(jobs.c.id == job_id).values(status="running"))
            yield job, lock.fileno()
            return
    yield None


def finish_job(db, job_id, worker_id, outcome):
    with db.begin():
        task = jobs.update().where(
            jobs.c.id == job_id, select(claims.c.job_id).where(claims.c.job_id == job_id,
                                                            claims.c.worker_id == worker_id).exists())
        db.execute(task.where(jobs.c.status == "running").values(**outcome))
        db.execute(task.where(jobs.c.status == "cancelling").values(status="cancelled"))
        db.execute(delete(claims).where(claims.c.job_id == job_id, claims.c.worker_id == worker_id))
        return db.scalar(select(jobs.c.status).where(jobs.c.id == job_id))


def main():
    require_shared_storage(DATA.parent)
    DATA.mkdir(parents=True, exist_ok=True)
    worker_id = str(uuid4())
    name = (os.getenv("SNAQS_WORKER_NAME") or socket.gethostname()).strip()
    if not name or len(name) > 64 or not name.isprintable():
        raise ValueError("SNAQS_WORKER_NAME должен содержать от 1 до 64 печатных символов")
    with engine.connect() as db:
        with db.begin():
            db.execute(workers.insert().values(id=worker_id, name=name, heartbeat=func.now()))
        print(f"Воркер подключён: {name}", flush=True)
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

        try:
            while True:
                with db.begin():
                    heartbeat(db, worker_id)
                recover_abandoned_jobs(db)
                poll_schedules()
                with claim_job(db, worker_id) as assignment:
                    if assignment is None:
                        time.sleep(2)
                        continue
                    job, lock_fd = assignment
                    try:
                        run_parser(job, db, worker_id, lock_fd, poll_schedules)
                    except SQLAlchemyError:
                        raise  # Разрываем работу при потере связи. Назначение снимет другой воркер.
                    except Exception as exc:
                        outcome = {"status": "failed", "error": str(exc)[:1000]}
                    else:
                        outcome = {"status": "succeeded"}
                    final_status = finish_job(db, job.id, worker_id, outcome)
                    message = {"failed": "Ошибка", "succeeded": "Процесс парсера завершён",
                               "cancelled": "Задача прервана"}[final_status]
                    if outcome.get("error"):
                        message += ": " + outcome["error"]
                    try:
                        log_event(job, message)
                    except OSError as exc:
                        print(f"Не удалось обновить журнал задачи №{job.id}: {exc}", flush=True)
        finally:
            try:
                with db.begin():
                    db.execute(workers.update().where(workers.c.id == worker_id).values(heartbeat=worker_cutoff(db)))
            except SQLAlchemyError:
                pass  # При разрыве соединения запись устареет по времени последнего сигнала.


if __name__ == "__main__":
    def stop_worker(*_):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stop_worker)
    main()
