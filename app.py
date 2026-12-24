from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import quote
from parser_jobs import (ACTIVE_JOB_STATUSES, SCHEDULE_KINDS, check_reviews, checks, info_retries,
                         job_records, job_start_block, jobs, lock_job_start, recheck_targets,
                         schedules, successful_link_jobs)
from parser_storage import failure_count, log_query, log_tail, logs, screenshot_names, screenshots
from io import BytesIO
import json

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell

from fastapi import Body, FastAPI, HTTPException, Query, Request, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, select, update

from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

from access import CatalogAccess, SESSION_COOKIE, SESSION_SECONDS, finish_change, login, logout
from catalog import (MAX_RATING_COUNT, STATUSES, apply_import_rows, bars, categories, entries,
                     sources, engine, lock_catalog, prepare_schema, upsert_rows)
from models import (BarImport, BulkBarChange, CheckDecision, ImportText, NoteChange, ParserKind,
                    ParserRequest, ParserSchedule, RecheckRequest, StatusChange)

ROOT = Path(__file__).resolve().parent


@asynccontextmanager
async def lifespan(app):
    """При запуске подготавливает схему базы."""
    with engine.begin() as db:
        prepare_schema(db)
    yield


app = FastAPI(title="Snaqs", lifespan=lifespan)
app.add_middleware(CatalogAccess)


@app.get("/login", include_in_schema=False)
def login_page():
    """Отдаёт страницу входа Snaqs."""
    return FileResponse(ROOT / "login.html", headers={"X-Frame-Options": "DENY"})


@app.post("/login", include_in_schema=False)
def sign_in(request: Request, body: dict):
    """Проверяет логин и пароль, устанавливает cookie сеанса и возвращает адрес перехода."""
    if request.headers.get("x-snaqs-action") != "login":
        raise HTTPException(403)
    username, password = body.get("username"), body.get("password")
    if not isinstance(username, str) or not isinstance(password, str):
        raise HTTPException(400)
    result = login(username, password)
    if result is None:
        raise HTTPException(401, "Неверный логин или пароль.")
    token, must_change = result
    response = JSONResponse({"location": "/account/password" if must_change else "/"})
    response.set_cookie(SESSION_COOKIE, token, max_age=SESSION_SECONDS, httponly=True,
                        secure=request.url.scheme == "https", samesite="strict")
    return response


@app.post("/logout", include_in_schema=False)
def sign_out(request: Request):
    """Завершает текущий сеанс и удаляет cookie из браузера."""
    if request.headers.get("x-snaqs-action") != "logout":
        raise HTTPException(403)
    logout(request.cookies[SESSION_COOKIE])
    response = Response(status_code=204)
    response.delete_cookie(SESSION_COOKIE)
    return response


@app.get("/account/password", include_in_schema=False)
def password_page():
    """Отдаёт форму замены временного пароля."""
    return FileResponse(ROOT / "password.html", headers={"X-Frame-Options": "DENY"})


@app.post("/account/password", include_in_schema=False)
def password_change(request: Request, body: dict):
    """Проверяет подтверждение и сохраняет личный пароль текущего пользователя."""
    if request.headers.get("x-snaqs-action") != "change-password":
        raise HTTPException(403)
    password = body.get("password")
    if not isinstance(password, str) or password != body.get("confirmation"):
        raise HTTPException(400, "Введённые пароли не совпадают.")
    try:
        changed = finish_change(request.state.password_account, password)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not changed:
        raise HTTPException(409, "Учётная запись изменилась. Войдите заново.")
    return Response(status_code=204)


def require_worker_slot(db, kind, link_job_id=None):
    blocked = job_start_block(db, kind, link_job_id)
    if blocked:
        raise HTTPException(409, blocked)


@app.post("/api/parser/jobs", status_code=202, responses={409: {"description": "Нет свободного воркера или задача уже запущена"}})
def enqueue_parser(body: ParserRequest):
    """Создаёт задачу, если есть свободный воркер."""
    with engine.begin() as db:
        lock_job_start(db)
        if body.kind == "info":
            parent = db.scalar(successful_link_jobs().where(jobs.c.id == body.link_job_id))
            if parent is None:
                raise HTTPException(422, "Выберите завершённый сбор ссылок")
        elif body.link_job_id is not None:
            raise HTTPException(422, "Для сбора ссылок исходная задача не требуется")
        require_worker_slot(db, body.kind, body.link_job_id)
        job_id = db.execute(jobs.insert().values(kind=body.kind, link_job_id=body.link_job_id)).inserted_primary_key[0]
        return {"id": job_id, "status": "queued"}


@app.post("/api/parser/jobs/{job_id}/cancel")
def cancel_parser(job_id: int):
    """Отменяет запуск задачи или запрашивает остановку процесса."""
    with engine.begin() as db:
        state = db.scalar(select(jobs.c.status).where(jobs.c.id == job_id).with_for_update())
        if state is None:
            raise HTTPException(404, "Задача не найдена")
        if state in ("queued", "running"):
            state = "cancelled" if state == "queued" else "cancelling"
            db.execute(jobs.update().where(jobs.c.id == job_id).values(status=state))
        return {"id": job_id, "status": state}


@app.post("/api/parser/jobs/{job_id}/resume", status_code=202)
def resume_parser(job_id: int):
    """Продолжает остановленную задачу с сохранёнными результатами."""
    with engine.begin() as db:
        lock_job_start(db)
        state = db.scalar(select(jobs.c.status).where(jobs.c.id == job_id).with_for_update())
        if state is None:
            raise HTTPException(404, "Задача не найдена")
        if state not in ("failed", "cancelled"):
            raise HTTPException(409, "Продолжить можно задачу с ошибкой или отменённую задачу")
        return restart_existing_job(db, job_id)


def restart_existing_job(db, job_id):
    job = db.execute(select(jobs.c.kind, jobs.c.link_job_id).where(jobs.c.id == job_id)).one()
    require_worker_slot(db, job.kind, job.link_job_id)
    db.execute(jobs.update().where(jobs.c.id == job_id).values(status="queued", error=None))
    return {"id": job_id, "status": "queued"}


@app.post("/api/parser/jobs/{job_id}/retry-unprocessed", status_code=202)
def retry_unprocessed_info(job_id: int):
    """Запускает повторный сбор только для проблемных ссылок завершённой задачи info."""
    with engine.begin() as db:
        lock_job_start(db)
        state = db.scalar(select(jobs.c.status).where(jobs.c.id == job_id, jobs.c.kind == "info").with_for_update())
        if state is None:
            raise HTTPException(404, "Задача сбора карточек не найдена")
        if state != "succeeded":
            raise HTTPException(409, "Дождитесь завершения сбора карточек")
        if not failure_count(db, job_id):
            raise HTTPException(409, "В задаче нет проблемных ссылок для повторного сбора")
        response = restart_existing_job(db, job_id)
        if db.scalar(select(info_retries.c.job_id).where(info_retries.c.job_id == job_id)) is None:
            db.execute(info_retries.insert().values(job_id=job_id))
        return response


def require_finished_verification(db, job_id):
    state = db.scalar(select(jobs.c.status).where(jobs.c.id == job_id, jobs.c.kind == "verify"))
    if state is None:
        raise HTTPException(404, "Задача актуализации не найдена")
    if state in ACTIVE_JOB_STATUSES:
        raise HTTPException(409, "Дождитесь завершения актуализации")


@app.post("/api/parser/jobs/{job_id}/results/{bar_id}/decision")
def review_verification_result(job_id: int, bar_id: int, body: CheckDecision):
    """Подтверждает мягкое удаление или оставляет бар в каталоге по результату актуализации."""
    with engine.begin() as db:
        lock_job_start(db)
        require_finished_verification(db, job_id)
        result = db.scalar(select(checks.c.result).where(checks.c.job_id == job_id, checks.c.bar_id == bar_id))
        if result is None:
            raise HTTPException(404, "У бара нет результата в этой задаче")
        if result != "candidate":
            raise HTTPException(422, "Решение доступно для результата «Возможно закрыт»")
        deleted = db.scalar(select(bars.c.is_deleted).where(bars.c.id == bar_id).with_for_update())
        previous = db.scalar(select(check_reviews.c.decision).where(
            check_reviews.c.job_id == job_id, check_reviews.c.bar_id == bar_id))
        if previous == body.decision:
            return {"decision": previous, "is_deleted": deleted}
        if previous is not None or deleted:
            raise HTTPException(409, "По этому результату уже принято решение или бар удалён")
        newer = db.scalar(select(checks.c.job_id).where(checks.c.bar_id == bar_id, checks.c.job_id > job_id).limit(1))
        if newer is not None:
            raise HTTPException(409, "У бара есть более свежий результат актуализации")
        if body.decision == "confirmed":
            mark_bar_deleted(db, bar_id)
            deleted = True
        db.execute(check_reviews.insert().values(job_id=job_id, bar_id=bar_id, decision=body.decision))
        return {"decision": body.decision, "is_deleted": deleted}


@app.post("/api/parser/jobs/{job_id}/recheck", status_code=202)
def recheck_bars(job_id: int, body: RecheckRequest):
    """Принимает перепроверку выбранных баров из отчёта актуализации."""
    with engine.begin() as db:
        lock_job_start(db)
        require_finished_verification(db, job_id)
        require_worker_slot(db, "verify")
        selected = set(body.bar_ids)
        available = set(db.scalars(select(checks.c.bar_id).join(bars).where(
            checks.c.job_id == job_id, checks.c.bar_id.in_(selected), VISIBLE)))
        if available != selected:
            raise HTTPException(422, "Перепроверить можно только доступные бары из этого отчёта")
        recheck_id = db.execute(jobs.insert().values(kind="verify")).inserted_primary_key[0]
        db.execute(recheck_targets.insert(), [{"job_id": recheck_id, "bar_id": bar_id, "source_job_id": job_id}
                                              for bar_id in sorted(selected)])
        return {"id": recheck_id, "status": "queued"}


@app.get("/api/parser/jobs/{job_id}/error-screenshot", response_class=Response)
def download_error_screenshot(job_id: int, filename: str | None = None):
    """Скачивает выбранный или последний снимок браузера из задачи."""
    with engine.connect() as db:
        exists = db.scalar(select(jobs.c.id).where(jobs.c.id == job_id))
        if exists is None:
            raise HTTPException(404, "Задача не найдена")
        query = select(screenshots.c.filename, screenshots.c.content).where(screenshots.c.job_id == job_id)
        if filename is not None:
            query = query.where(screenshots.c.filename == filename)
        screenshot = db.execute(query.order_by(screenshots.c.filename.desc()).limit(1)).first()
    if screenshot is None:
        raise HTTPException(404, "Скриншот ошибки отсутствует")
    encoded = quote(screenshot.filename, safe="")
    name = (f'filename="{encoded}"' if encoded == screenshot.filename else f"filename*=UTF-8''{encoded}")
    return Response(screenshot.content, media_type="image/png", headers={"Content-Disposition": f"attachment; {name}"})


def stream_job_log(job_id):
    with engine.connect() as db:
        with db.execute(log_query(job_id).order_by(logs.c.id).execution_options(yield_per=16)) as result:
            yield from result.scalars()


@app.get("/api/parser/jobs/{job_id}/log")
def parser_log(job_id: int, download: bool = False):
    """Возвращает последние 64 КиБ журнала или полный файл задачи."""
    with engine.connect() as db:
        job = db.execute(job_records().where(jobs.c.id == job_id)).mappings().first()
        if job is None:
            raise HTTPException(404, "Задача не найдена")
        if download:
            if not db.scalar(select(log_query(job_id).exists())):
                raise HTTPException(404, "Журнал отсутствует")
            return StreamingResponse(stream_job_log(job_id), media_type="text/plain",
                                     headers={"Content-Disposition": f'attachment; filename="parser-{job_id}.log"'})
        content, truncated = log_tail(db, job_id)
        filenames = screenshot_names(db, job_id)
        report = {}
        if job["kind"] == "info" and job["status"] == "succeeded":
            report["failed_links"] = failure_count(db, job_id)
        if job["kind"] == "verify":
            counts = dict(db.execute(select(checks.c.result, func.count()).where(
                checks.c.job_id == job_id).group_by(checks.c.result)).all())
            newer_check = checks.alias("newer_check")
            newer_job = select(func.max(newer_check.c.job_id)).where(
                newer_check.c.bar_id == checks.c.bar_id, newer_check.c.job_id > checks.c.job_id)
            results = select(checks.c.bar_id, bars.c.name, bars.c.address, checks.c.url,
                             checks.c.result, checks.c.reason, bars.c.is_deleted, check_reviews.c.decision,
                             newer_job.scalar_subquery().label("newer_job_id")
                             ).select_from(checks.join(bars).outerjoin(check_reviews)).where(
                                 checks.c.job_id == job_id, checks.c.result.in_(("candidate", "unknown")))
            findings = db.execute(results.order_by(checks.c.result, bars.c.name)).mappings().all()
            report = {"counts": counts, "findings": findings}
    return {"job": dict(job), "text": content, "truncated": truncated,
            "has_error_screenshot": bool(filenames), "error_screenshots": filenames, **report}


@app.get("/api/parser/jobs")
def parser_history():
    """Возвращает последние сто задач и их состояния."""
    with engine.connect() as db:
        recent = select(jobs.c.id).order_by(jobs.c.id.desc()).limit(100)
        active = jobs.c.status.in_(ACTIVE_JOB_STATUSES)
        return db.execute(job_records().where(active | jobs.c.id.in_(recent)).order_by(jobs.c.id.desc())).mappings().all()


@app.get("/api/parser/schedules")
def list_parser_schedules():
    """Возвращает сохранённое или выключенное расписание для каждого типа задач."""
    with engine.connect() as db:
        saved = {row["kind"]: dict(row) for row in db.execute(select(schedules)).mappings()}
    return [saved.get(kind, {"kind": kind, "enabled": False, "frequency": "weekly", "day": 1, "time": "09:00",
                             "last_slot": None, "last_result": None}) for kind in SCHEDULE_KINDS]


@app.put("/api/parser/schedules/{kind}")
def save_parser_schedule(kind: ParserKind, settings: ParserSchedule):
    """Сохраняет день, время и состояние автозапуска."""
    with engine.begin() as db:
        lock_job_start(db)
        query = select(schedules).where(schedules.c.kind == kind)
        if db.execute(query).first() is None:
            db.execute(schedules.insert().values(kind=kind, **settings.model_dump()))
        else:
            db.execute(schedules.update().where(schedules.c.kind == kind).values(**settings.model_dump()))
        return dict(db.execute(query).mappings().one())


VISIBLE = ~bars.c.is_deleted


@app.get("/api/filters")
def filters():
    """Возвращает статусы и доступные в каталоге станции метро и категории."""
    with engine.connect() as db:
        return {"status": STATUSES, "metro": db.scalars(select(sources.c.metro).select_from(sources.join(entries).join(bars)).where(~bars.c.is_deleted).distinct().order_by(sources.c.metro)).all(),
                "category": db.scalars(select(categories.c.category).join(bars).where(VISIBLE).distinct().order_by(categories.c.category)).all()}


def catalog_rows(db, stmt):
    """Загружает карточки со станциями и категориями для просмотра и экспорта."""
    rows = [dict(row, categories=[], metros=[]) for row in db.execute(stmt).mappings()]
    indexed = {row["id"]: row for row in rows}
    for bar_id, label in db.execute(select(categories).where(categories.c.bar_id.in_(indexed)).order_by(categories.c.category)):
        indexed[bar_id]["categories"].append(label)
    links = select(entries.c.bar_id, sources.c.metro).select_from(entries.join(sources))
    for bar_id, station in db.execute(links.where(entries.c.bar_id.in_(indexed)).order_by(sources.c.metro, entries.c.source)):
        row = indexed[bar_id]
        if station not in row["metros"]:
            row["metros"].append(station)
    for row in rows:
        row.pop("identity")
        row.pop("search_text")
        row["metro"] = ", ".join(row["metros"])
    return rows


def catalog_order(rating_count_order):
    default = (bars.c.search_text, bars.c.id)
    if rating_count_order is None:
        return default
    order = bars.c.rating_count.asc() if rating_count_order == "asc" else bars.c.rating_count.desc()
    return (order.nulls_last(), *default)


@app.get("/api/bars")
def list_bars(q: str = "", metro: str = "", category: str = "", status: str = "",
              rating: float = Query(0, ge=0, le=5), rating_max: float = Query(5, ge=0, le=5),
              page: int = Query(1, ge=1), map_view: bool = False,
              rating_count_min: Annotated[int | None, Query(ge=0, le=MAX_RATING_COUNT)] = None,
              rating_count_order: Literal["asc", "desc"] | None = None):
    """Возвращает страницу таблицы или всю выборку для карты с учётом фильтров."""
    clauses = [VISIBLE]
    if not status:
        clauses.append(bars.c.status.not_in(("Перестал", "Отказался", "Не интересен")))
    elif status != "all":
        if status not in STATUSES:
            raise HTTPException(422, "Неизвестный статус")
        clauses.append(bars.c.status == status)
    if metro:
        clauses.append(bars.c.id.in_(select(entries.c.bar_id).select_from(entries.join(sources)).where(sources.c.metro == metro)))
    if q.strip():
        clauses.append(bars.c.search_text.contains(q.strip().casefold(), autoescape=True))
    if category:
        clauses.append(bars.c.id.in_(select(categories.c.bar_id).where(categories.c.category == category)))
    if rating > rating_max:
        raise HTTPException(422, "Минимальный рейтинг превышает максимальный")
    effective_rating = func.coalesce(bars.c.rating, 0.0)
    if rating_max < 5:
        clauses.append(effective_rating <= rating_max)
    if rating:
        clauses.append(effective_rating >= rating)
    if rating_count_min is not None:
        clauses.append(func.coalesce(bars.c.rating_count, 0) >= rating_count_min)
    with engine.begin() as db:
        total = db.scalar(select(func.count()).select_from(bars).where(*clauses))
        stmt = select(bars).where(*clauses).order_by(*catalog_order(rating_count_order))
        if not map_view:
            stmt = stmt.offset((page-1)*25).limit(25)
        rows = catalog_rows(db, stmt)
        matching_ids = ([row["id"] for row in rows] if map_view else
                        db.scalars(select(bars.c.id).where(*clauses)).all())
        return {"items": rows, "total": total, "page_size": 25, "matching_ids": matching_ids}


@app.post("/api/bars/import")
def import_bars(body: Annotated[list[BarImport], Body(min_length=1)],
                source: Annotated[ImportText, Query()], metro: Annotated[ImportText, Query()],
                update_existing: bool = True):
    """Добавляет новые бары и при необходимости обновляет существующие карточки."""
    rows = (bar.model_dump(by_alias=True, exclude_unset=True, exclude_none=True) for bar in body)
    try:
        count = upsert_rows(source, metro, rows, update_existing=update_existing)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"imported": count}


@app.post("/api/bars/import/new")
def import_new_bars(body: Annotated[list[BarImport], Body(min_length=1)],
                    source: Annotated[ImportText, Query()], metro: Annotated[ImportText, Query()]) -> dict[str, int]:
    """Добавляет новые заведения и станции без изменения существующих карточек."""
    rows = (bar.model_dump(by_alias=True, exclude_unset=True, exclude_none=True) for bar in body)
    try:
        with engine.begin() as db:
            lock_catalog(db)
            counts = apply_import_rows(db, source, metro, rows, update_existing=False, add_stations=True)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"imported": counts.imported, "added_stations": counts.added_stations}


@app.post("/api/bars/selected")
def selected_bars(ids: list[int], page: int = Query(1, ge=1), map_view: bool = False,
                  rating_count_order: Literal["asc", "desc"] | None = None):
    """Возвращает отмеченные заведения для таблицы или карты."""
    with engine.connect() as db:
        stmt = select(bars).where(VISIBLE, bars.c.id.in_(set(ids))).order_by(*catalog_order(rating_count_order))
        matching_ids = db.scalars(stmt.with_only_columns(bars.c.id)).all()
        if not map_view:
            stmt = stmt.offset((page - 1) * 25).limit(25)
        return {"items": catalog_rows(db, stmt), "matching_ids": matching_ids,
                "total": len(matching_ids), "page_size": 25}


@app.patch("/api/bars/selected", status_code=204)
def change_selected_bars(change: BulkBarChange) -> Response:
    """Применяет изменения целиком или откатывает их, если часть подборки недоступна."""
    ids = set(change.ids)
    values: dict[str, str | bool] = {}
    if change.status is not None:
        if change.status not in STATUSES:
            raise HTTPException(422, "Неизвестный статус")
        values["status"] = change.status
    if change.note is not None:
        values["note"] = change.note.strip()
    if change.delete:
        values["is_deleted"] = True
    with engine.begin() as db:
        result = db.execute(update(bars).where(bars.c.id.in_(ids), VISIBLE).values(**values))
        if result.rowcount != len(ids):
            raise HTTPException(409, "Часть выбранных баров недоступна. Обновите подборку.")
    return Response(status_code=204)


@app.post("/api/bars/export")
def export_bars(ids: list[int]):
    """Формирует XLSX по выбранным ID, пропуская удалённые заведения."""
    fields = {"id": "ID", "name": "Заведение", "address": "Адрес", "metro": "Метро",
              "status": "Статус", "categories": "Категории", "rating": "Рейтинг", "rating_count": "Оценок",
              "phone": "Телефон", "website": "Сайт", "ypage": "Яндекс Карты",
              "social": "Соцсети", "opening_hours": "Часы работы",
              "created_at": "Время добавления (UTC)", "updated_at": "Последнее обновление (UTC)"}
    book = Workbook(write_only=True)
    sheet = book.create_sheet("Бары")
    sheet.append(list(fields.values()))
    unique_ids = sorted(set(ids))
    with engine.connect() as db:
        for offset in range(0, len(unique_ids), 500):
            stmt = select(bars).where(VISIBLE, bars.c.id.in_(unique_ids[offset:offset+500])).order_by(bars.c.id)
            for row in catalog_rows(db, stmt):
                values = []
                for key in fields:
                    value = row[key]
                    if isinstance(value, list):
                        value = ", ".join(map(str, value))
                    elif isinstance(value, dict):
                        value = json.dumps(value, ensure_ascii=False)
                    elif key in ("created_at", "updated_at") and value:
                        value = value.isoformat()
                    cell = WriteOnlyCell(sheet, value=value)
                    if isinstance(value, str):
                        cell.data_type = "s"
                    values.append(cell)
                sheet.append(values)
    output = BytesIO()
    book.save(output)
    return Response(output.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": 'attachment; filename="bars.xlsx"'})


@app.patch("/api/bars/{bar_id}/status", status_code=204)
def change_status(bar_id: int, change: StatusChange):
    """Обновляет статус доступного в каталоге заведения."""
    if change.status not in STATUSES:
        raise HTTPException(422, "Неизвестный статус")
    with engine.begin() as db:
        result = db.execute(update(bars).where(bars.c.id == bar_id, VISIBLE).values(status=change.status))
        if not result.rowcount:
            raise HTTPException(404, "Заведение недоступно")
    return Response(status_code=204)


@app.patch("/api/bars/{bar_id}/note", status_code=204)
def change_note(bar_id: int, change: NoteChange) -> Response:
    """Сохраняет общую пометку в карточке бара."""
    with engine.begin() as db:
        result = db.execute(update(bars).where(bars.c.id == bar_id, VISIBLE).values(note=change.note.strip()))
        if not result.rowcount:
            raise HTTPException(404, "Заведение недоступно")
    return Response(status_code=204)


def mark_bar_deleted(db, bar_id):
    return db.execute(update(bars).where(bars.c.id == bar_id).values(is_deleted=True)).rowcount


@app.delete("/api/bars/{bar_id}", status_code=204)
def remove_bar(bar_id: int):
    """Помечает заведение удалённым и сохраняет его запись в базе."""
    with engine.begin() as db:
        if not mark_bar_deleted(db, bar_id):
            raise HTTPException(404, "Заведение не найдено")
    return Response(status_code=204)


if (ROOT / "dist").exists():
    app.mount("/", StaticFiles(directory=ROOT / "dist", html=True), name="frontend")

