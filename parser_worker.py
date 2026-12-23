"""Выполняет одну назначенную задачу из общей очереди PostgreSQL."""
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
from parser_jobs import claims, dispatch_due_schedules, job_records, jobs, schedule_slot, worker_cutoff, workers
from parser_storage import LOG_TAIL_BYTES, LostJobClaim, lock_claim, log_query, logs

PARSERS = Path(__file__).resolve().parent / "parser"
SCHEDULE_TIMEZONE = ZoneInfo("Europe/Moscow")


def event_text(job, message):
    stamp = time.strftime("%Y-%m-%d %H:%M:%SZ", time.gmtime())
    return f"{stamp} [worker] Задача №{job.id} ({job.kind}) | {message}\n".encode("utf-8")


def append_log(db, job_id, worker_id, content):
    with db.begin():
        lock_claim(db, job_id, worker_id, cancelling=True)
        db.execute(logs.insert().values(job_id=job_id, content=content))


def read_output(pipe):
    try:
        return os.read(pipe.fileno(), LOG_TAIL_BYTES)
    except BlockingIOError:
        return b""


def run_parser(job, db, worker_id, poll_schedules):
    """Запускает парсер и сохраняет его вывод в базе по мере поступления."""
    with db.begin():
        resuming = db.scalar(select(log_query(job.id).exists()))
    message = "Возобновление с сохранённых результатов" if resuming else "Подготовка запуска"
    append_log(db, job.id, worker_id, event_text(job, message))
    if job.kind == "link":
        args = ["link_parser.py", "bar"]
    elif job.kind == "verify":
        args = ["verify_bars.py"]
    else:
        args = ["info_parser.py", "bar"]
        if job.retry_unprocessed:
            append_log(db, job.id, worker_id, event_text(job, "Повторный сбор карточек по проблемным ссылкам"))
            args.append("--retry-unprocessed")
    child_env = dict(os.environ, SNAQS_JOB_ID=str(job.id), SNAQS_JOB_WORKER_ID=worker_id)
    process = subprocess.Popen([sys.executable, "-u", str(PARSERS / args[0]), *args[1:]],
                               cwd=PARSERS, env=child_env, start_new_session=True,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    os.set_blocking(process.stdout.fileno(), False)
    started = time.monotonic()
    next_control = started
    next_report = started + 60
    next_recovery = started + 5
    cancelled = False
    try:
        try:
            while process.poll() is None:
                now = time.monotonic()
                if now >= next_control:
                    with db.begin():
                        heartbeat(db, worker_id)
                        cancelled = lock_claim(db, job.id, worker_id, cancelling=True) == "cancelling"
                    if cancelled:
                        break
                    poll_schedules()
                    next_control = now + 1
                if now >= next_recovery:
                    recover_abandoned_jobs(db)
                    next_recovery = now + 5
                if now >= next_report:
                    append_log(db, job.id, worker_id,
                               event_text(job, f"Процесс парсера активен | прошло {int(now-started)} с"))
                    next_report = now + 60
                content = read_output(process.stdout)
                if content:
                    append_log(db, job.id, worker_id, content)
                else:
                    time.sleep(0.15)
        finally:
            stop_parser(process)
        while content := read_output(process.stdout):
            append_log(db, job.id, worker_id, content)
        if not cancelled and process.returncode:
            raise RuntimeError(f"Парсер завершился с кодом {process.returncode}")
    finally:
        process.stdout.close()


def stop_parser(process):
    if process.poll() is not None:
        return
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


def heartbeat(db, worker_id, name=None):
    updated = db.execute(workers.update().where(workers.c.id == worker_id).values(heartbeat=func.now()))
    if not updated.rowcount and name is not None:
        db.execute(workers.insert().values(id=worker_id, name=name, heartbeat=func.now()))


def abandoned_jobs(db):
    return select(jobs.c.id).select_from(jobs.outerjoin(claims).outerjoin(workers)).where(
        jobs.c.status.in_(("running", "cancelling")),
        (workers.c.heartbeat <= worker_cutoff(db)) | workers.c.id.is_(None))


def recover_abandoned_jobs(db):
    with db.begin():
        abandoned = db.scalars(abandoned_jobs(db)).all()
    for job_id in abandoned:
        with db.begin():
            if db.scalar(select(jobs.c.id).where(jobs.c.id == job_id).with_for_update(skip_locked=True)) is None:
                continue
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


def claim_job(db, worker_id):
    with db.begin():
        job = db.execute(job_records().where(jobs.c.status == "queued").order_by(jobs.c.id)
                         .limit(1).with_for_update(of=jobs, skip_locked=True)).first()
        if job is not None:
            db.execute(claims.insert().values(job_id=job.id, worker_id=worker_id))
            db.execute(jobs.update().where(jobs.c.id == job.id).values(status="running"))
        return job


def finish_job(db, job, worker_id, outcome):
    with db.begin():
        state = lock_claim(db, job.id, worker_id, cancelling=True)
        if state == "cancelling":
            outcome = {"status": "cancelled"}
        final_status = outcome["status"]
        message = {"failed": "Ошибка", "succeeded": "Процесс парсера завершён",
                   "cancelled": "Задача прервана"}[final_status]
        if outcome.get("error"):
            message += ": " + outcome["error"]
        db.execute(logs.insert().values(job_id=job.id, content=event_text(job, message)))
        db.execute(jobs.update().where(jobs.c.id == job.id).values(**outcome))
        db.execute(delete(claims).where(claims.c.job_id == job.id))


def main():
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
                    heartbeat(db, worker_id, name)
                recover_abandoned_jobs(db)
                poll_schedules()
                job = claim_job(db, worker_id)
                if job is None:
                    time.sleep(2)
                    continue
                try:
                    run_parser(job, db, worker_id, poll_schedules)
                except LostJobClaim:
                    continue
                except SQLAlchemyError:
                    raise  # Разрываем работу при потере связи. Назначение снимет другой воркер.
                except Exception as exc:
                    outcome = {"status": "failed", "error": str(exc)[:1000]}
                else:
                    outcome = {"status": "succeeded"}
                try:
                    finish_job(db, job, worker_id, outcome)
                except LostJobClaim:
                    continue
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
