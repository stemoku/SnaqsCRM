import argparse
import time
import getpass
import hashlib
import hmac
import secrets
from string import ascii_letters, digits, punctuation

from sqlalchemy import BigInteger, Boolean, false, func, update, Column, LargeBinary, String, Table, delete, insert, select
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response

from catalog import engine, metadata


USERNAME_CHARACTERS = frozenset(ascii_letters + digits + "_")
PASSWORD_CHARACTERS: frozenset[str] = frozenset(ascii_letters + digits + punctuation)

accounts = Table("catalog_accounts", metadata,
                 Column("username", String(128), primary_key=True),
                 Column("salt", LargeBinary, nullable=False),
                 Column("digest", LargeBinary, nullable=False),
                 Column("must_change", Boolean, nullable=False, server_default=false()))


def account_exists(db, username):
    """Проверяет, занят ли логин в любом регистре."""
    return db.scalar(select(accounts.c.username).where(func.lower(accounts.c.username) == username.lower()).limit(1)) is not None


def find_account(db, username):
    """Находит аккаунт по логину, сохраняя точное совпадение для старых дубликатов."""
    query = select(accounts)
    account = db.execute(query.where(accounts.c.username == username)).first()
    if account is not None:
        return account
    matches = db.execute(query.where(func.lower(accounts.c.username) == username.lower()).limit(2)).all()
    return matches[0] if len(matches) == 1 else None


def password_digest(password, salt):
    """Вычисляет хеш пароля с переданной солью."""
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 600_000)


def grant(username, password):
    """Создаёт учётную запись с обязательной сменой временного пароля."""
    if not 3 <= len(username) <= 64 or any(character not in USERNAME_CHARACTERS for character in username):
        raise ValueError("Логин должен содержать от 3 до 64 символов. "
                         "Разрешены латинские буквы, цифры и знак подчёркивания (_).")
    username = username.lower()
    credentials = new_credentials(password)
    with engine.begin() as db:
        if account_exists(db, username):
            raise ValueError("Логин уже существует.")
        db.execute(insert(accounts).values(username=username, must_change=True, **credentials))


def new_credentials(password: str) -> dict[str, bytes]:
    """Проверяет новый пароль и возвращает свежую соль и хеш."""
    if not 10 <= len(password) <= 64:
        raise ValueError("Пароль должен содержать от 10 до 64 символов.")
    if any(character not in PASSWORD_CHARACTERS for character in password):
        raise ValueError("Пароль может содержать только латинские буквы A–Z, a–z, цифры 0–9 и знаки пунктуации ASCII.")
    salt = secrets.token_bytes(16)
    return {"salt": salt, "digest": password_digest(password, salt)}


def reset(username, password):
    """Задаёт новый временный пароль и лишает прежние сеансы доступа."""
    credentials = new_credentials(password)
    with engine.begin() as db:
        row = find_account(db, username)
        if row is None:
            raise ValueError("Логин не найден.")
        if hmac.compare_digest(password_digest(password, row.salt), row.digest):
            raise ValueError("Введите новый временный пароль.")
        result = db.execute(update(accounts).where(accounts.c.username == row.username, accounts.c.digest == row.digest)
                            .values(must_change=True, **credentials))
        if not result.rowcount:
            raise ValueError("Учётная запись изменилась. Повторите сброс.")


def finish_change(account, password):
    """Заменяет временный пароль, если учётные данные с момента входа не изменились."""
    credentials = new_credentials(password)
    if hmac.compare_digest(password_digest(password, account.salt), account.digest):
        raise ValueError("Новый пароль должен отличаться от временного.")
    with engine.begin() as db:
        result = db.execute(update(accounts).where(accounts.c.username == account.username,
                            accounts.c.digest == account.digest, accounts.c.must_change.is_(True))
                            .values(must_change=False, **credentials))
        return bool(result.rowcount)


def revoke(username):
    """Удаляет учётную запись и возвращает признак успешного отзыва доступа."""
    with engine.begin() as db:
        account = find_account(db, username)
        if account is None:
            return False
        return bool(db.execute(delete(accounts).where(accounts.c.username == account.username)).rowcount)


SESSION_COOKIE = "snaqs_session"
SESSION_SECONDS = 12 * 60 * 60
sessions = Table("catalog_sessions", metadata,
                 Column("token_hash", LargeBinary, primary_key=True),
                 Column("username", String(128), nullable=False),
                 Column("account_salt", LargeBinary, nullable=False),
                 Column("expires", BigInteger, nullable=False, index=True))


def token_digest(token):
    """Вычисляет хеш токена для поиска сеанса в базе."""
    return hashlib.sha256(token.encode("utf-8")).digest()


def login(username, password):
    """При успешном входе возвращает токен сеанса и признак обязательной смены пароля."""
    if len(username) > 128 or len(password) > 256:
        return None
    with engine.connect() as db:
        account = find_account(db, username)
    salt, digest = (account.salt, account.digest) if account else (bytes(16), bytes(32))
    if not hmac.compare_digest(password_digest(password, salt), digest) or account is None:
        return None
    token = secrets.token_urlsafe(32)
    now = int(time.time())
    with engine.begin() as db:
        db.execute(delete(sessions).where(sessions.c.expires <= now))
        db.execute(insert(sessions).values(token_hash=token_digest(token), username=account.username,
                                           account_salt=salt, expires=now + SESSION_SECONDS))
    return token, account.must_change


def session_account(token):
    """Возвращает владельца действующего сеанса или None."""
    query = select(accounts).join(sessions, (accounts.c.username == sessions.c.username)
                                  & (accounts.c.salt == sessions.c.account_salt))
    with engine.connect() as db:
        return db.execute(query.where(sessions.c.token_hash == token_digest(token),
                                      sessions.c.expires > int(time.time()))).first()


def logout(token):
    """Завершает сеанс по его токену."""
    with engine.begin() as db:
        db.execute(delete(sessions).where(sessions.c.token_hash == token_digest(token)))


class CatalogAccess:
    """Проверяет сеансы и ограничивает доступ до смены временного пароля."""
    def __init__(self, app):
        """Сохраняет ASGI-приложение, которое обрабатывает разрешённые запросы."""
        self.app = app

    async def __call__(self, scope, receive, send):
        """Проверяет доступ к маршруту и перенаправляет гостя на страницу входа при навигации."""
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request = Request(scope)
        path, method = scope["path"], scope["method"]
        navigation = method in ("GET", "HEAD") and (
            path == "/" or request.headers.get("sec-fetch-mode") == "navigate"
            or "text/html" in request.headers.get("accept", "")
        )
        async def send_private(message):
            """Запрещает кеширование HTTP-ответа."""
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["Cache-Control"] = "private, no-store"
            await send(message)

        if path == "/login" and method in ("GET", "POST"):
            return await self.app(scope, receive, send_private)
        token = request.cookies.get(SESSION_COOKIE)
        account = await run_in_threadpool(session_account, token) if token else None
        if account is None:
            response = RedirectResponse("/login", 303) if navigation else Response(status_code=401)
            return await response(scope, receive, send_private)
        if method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("sec-fetch-site") == "cross-site":
            return await Response(status_code=403)(scope, receive, send_private)
        if path == "/logout" and method == "POST":
            return await self.app(scope, receive, send_private)
        if account.must_change:
            if scope["path"] == "/account/password" and scope["method"] in ("GET", "POST"):
                scope.setdefault("state", {})["password_account"] = account
            elif navigation:
                return await RedirectResponse("/account/password", status_code=303)(scope, receive, send_private)
            else:
                return await Response(status_code=403)(scope, receive, send_private)
        elif scope["path"] == "/account/password":
            return await Response(status_code=403)(scope, receive, send_private)
        await self.app(scope, receive, send_private)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Управление доступом к Snaqs")
    parser.add_argument("action", choices=("grant", "reset", "revoke"))
    parser.add_argument("username")
    args = parser.parse_args()
    if args.action == "revoke":
        print("Доступ отозван." if revoke(args.username) else "Логин не найден.")
    else:
        password = getpass.getpass("Временный пароль: ")
        if password != getpass.getpass("Повторите пароль: "):
            parser.exit(1, "Пароли не совпадают.\n")
        try:
            if args.action == "reset":
                reset(args.username, password)
            else:
                grant(args.username, password)
        except IntegrityError:
            parser.exit(1, "Логин уже существует.\n")
        except ValueError as exc:
            parser.exit(1, f"{exc}\n")
        print("При входе потребуется сменить временный пароль.")
