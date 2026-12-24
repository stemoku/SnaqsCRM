import base64
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.engine import URL
from starlette.routing import Mount

import access
import app as service
import catalog
from parser_storage import LOG_TAIL_BYTES, logs, screenshots


class CatalogAuthorizationTest(unittest.TestCase):
    """Проверяет доступ к каталогу на временной SQLite-базе."""
    def test_route_permissions_and_account_lifecycle(self) -> None:
        """Проверяет маршруты для гостя и пользователя при смене пароля, выходе и отзыве доступа."""
        with ExitStack() as stack:
            root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
            db = create_engine(URL.create("sqlite", database=str(root / "test.db")))
            stack.callback(db.dispose)
            for module in (catalog, access, service):
                stack.enter_context(patch.object(module, "engine", db))

            app = service.app
            if not any(isinstance(route, Mount) for route in app.routes):
                dist = root / "dist"
                dist.mkdir()
                (dist / "index.html").write_text("catalog", encoding="utf-8")
                (dist / "sw.js").write_text("", encoding="utf-8")
                stack.enter_context(patch.object(app.router, "routes", list(app.routes)))
                app.mount("/", StaticFiles(directory=dist, html=True))
            client = stack.enter_context(TestClient(app, follow_redirects=False))
            with db.begin() as connection:
                connection.execute(service.jobs.insert().values(id=1, kind="info", status="running"))
            catalog.upsert_rows("test", "Таганская", [{"ID": 1, "name": "Тестовый бар"}], schema_ready=True)

            routes = [(method, route.path.replace("{bar_id}", "1").replace("{job_id}", "1"))
                      for route in app.routes for method in sorted(getattr(route, "methods", ())) if route.path != "/login"]
            routes.extend([("GET", "/"), ("GET", "/sw.js"), ("HEAD", "/sw.js")])
            log_url = "/api/parser/jobs/1/log"
            screenshot_url = "/api/parser/jobs/1/error-screenshot"
            temp = "Temporary-Test!Password0123456789"
            personal = "Personal09"
            replacement = "Replacement-Test!Password42"
            for invalid_user in ("ab", "test-user", "тест", "test user"):
                with self.subTest(username=invalid_user):
                    with self.assertRaisesRegex(ValueError, "латинские буквы"):
                        access.grant(invalid_user, temp)
            user = "Test_user1"
            access.grant(user, temp)
            with self.assertRaisesRegex(ValueError, "Логин уже существует"):
                access.grant(user.swapcase(), temp)

            def sign_in(password):
                """Отправляет тестовый запрос входа."""
                return client.post("/login", json={"username":user, "password":password},
                                   headers={"x-snaqs-action":"login"})

            def denied_everywhere():
                """Проверяет отказ API и перенаправление браузера на вход."""
                for method, path in routes:
                    with self.subTest(method=method, path=path):
                        response = client.request(method, path)
                        self.assertEqual(response.status_code, 303 if path == "/" else 401)
                        self.assertNotIn("www-authenticate", response.headers)
                        if method == "GET":
                            nav = client.get(path, headers={"accept":"text/html"})
                            self.assertEqual(nav.headers["location"], "/login")

            denied_everywhere()
            self.assertEqual(client.get("/login").status_code, 200)
            self.assertEqual(sign_in("incorrect").status_code, 401)
            self.assertEqual(sign_in(temp).json()["location"], "/account/password")
            for method, path in routes:
                if path in ("/account/password","/logout"):
                    continue
                response = client.request(method, path)
                if (method, path) == ("GET", "/"):
                    self.assertEqual(response.status_code, 303)
                    self.assertEqual(response.headers["location"], "/account/password")
                else:
                    self.assertEqual(response.status_code, 403, (method, path))
            self.assertEqual(client.get("/account/password").status_code, 200)
            for invalid_character in ("１", " ", "я", "—"):
                with self.subTest(invalid_character=invalid_character):
                    invalid = personal + invalid_character
                    rejected = client.post("/account/password", json={"password": invalid, "confirmation": invalid},
                                           headers={"X-Snaqs-Action": "change-password"})
                    self.assertEqual(rejected.status_code, 400)
                    self.assertIn("латинские буквы", rejected.json()["detail"])
            passwords = {"password": personal, "confirmation": personal}
            self.assertEqual(client.post("/account/password", json=passwords).status_code, 403)
            changed = client.post("/account/password", json=passwords,
                                  headers={"X-Snaqs-Action": "change-password"})
            self.assertEqual(changed.status_code, 204)
            denied_everywhere()

            self.assertEqual(sign_in(personal).json()["location"], "/")
            for method, path in routes:
                if method in ("GET", "HEAD") and path != "/account/password":
                    self.assertEqual(client.request(method, path).status_code, 404 if path == screenshot_url else 200, path)

            png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")
            self.assertFalse(client.get(log_url).json()["has_error_screenshot"])
            self.assertEqual(client.get(screenshot_url).status_code, 404)
            old_log = b"old text\n" + b"x" * LOG_TAIL_BYTES
            recent_log = "Готово\n".encode()
            with db.begin() as connection:
                connection.execute(screenshots.insert().values(job_id=1, filename="error.png", content=png))
                connection.execute(logs.insert(), [{"job_id": 1, "content": chunk} for chunk in (old_log, recent_log)])
            log = client.get(log_url).json()
            self.assertEqual(log["job"]["status"], "running")
            self.assertTrue(log["has_error_screenshot"])
            self.assertEqual(log["error_screenshots"], ["error.png"])
            self.assertEqual(log["text"].encode(), (old_log + recent_log)[-LOG_TAIL_BYTES:])
            self.assertTrue(log["truncated"])
            self.assertEqual(client.get(log_url, params={"download": True}).content, old_log + recent_log)
            response = client.get(screenshot_url)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.content, png)
            self.assertEqual(response.headers["content-disposition"], 'attachment; filename="error.png"')

            for method in ("GET", "POST"):
                self.assertEqual(client.request(method, "/account/password").status_code, 403)
            bar = client.get("/api/bars").json()["items"][0]
            url = f"/api/bars/{bar['id']}"
            self.assertEqual(bar["note"], "")
            note = "Позвонить в пятницу\nПосле 18:00"
            self.assertEqual(client.patch(url + "/note", json={"note": note}).status_code, 204)
            new_url = "/api/bars/import/new"
            params = {"source": "first.xlsx", "metro": "Первая"}
            card = {"ID": 1, "name": "Исходное название", "ypage": "https://yandex.ru/maps/org/bar/123456/"}
            self.assertEqual(client.post(new_url, params=params, json=[card]).json()["imported"], 1)
            params = {"source": "second.xlsx", "metro": "Вторая"}
            other = {**card, "ID": 7, "name": "Подмена", "ypage": card["ypage"] + "?z=12"}
            for expected in (1, 0):
                result = client.post(new_url, params=params, json=[other])
                self.assertEqual(result.json(), {"imported": 0, "added_stations": expected})
            imported = client.get("/api/bars", params={"metro": "Вторая"}).json()["items"]
            self.assertEqual(len(imported), 1)
            self.assertEqual(imported[0]["name"], card["name"])
            self.assertCountEqual(imported[0]["metros"], ["Первая", "Вторая"])
            self.assertEqual(client.delete(f"/api/bars/{imported[0]['id']}").status_code, 204)
            self.assertEqual(client.patch(url + "/note", json={"note": "а" * 2001}).status_code, 422)
            self.assertEqual(client.patch(url + "/status", json={"status": catalog.STATUSES[1]}).status_code, 204)
            catalog.upsert_rows("test", "Таганская", [{"ID": 1, "rating": 4.5}], schema_ready=True)
            self.assertEqual(client.get("/api/bars").json()["items"][0]["note"], note)
            self.assertEqual(client.patch(url + "/note", json={"note": ""}).status_code, 204)
            self.assertEqual(client.get("/api/bars").json()["items"][0]["note"], "")
            inactive = "Не интересен"
            self.assertIn(inactive, client.get("/api/filters").json()["status"])
            self.assertEqual(client.patch(url + "/status", json={"status": inactive}).status_code, 204)
            for map_view in (False, True):
                params = {"map_view": map_view}
                self.assertEqual(client.get("/api/bars", params=params).json()["items"], [])
                for status in (inactive, "all"):
                    response = client.get("/api/bars", params={**params, "status": status})
                    self.assertEqual(response.json()["items"][0]["status"], inactive)
            self.assertEqual(client.delete(url).status_code, 204)
            self.assertEqual(client.patch(url + "/note", json={"note": note}).status_code, 404)

            bulk = "/api/bars/selected"
            catalog.upsert_rows("bulk", "Таганская", [
                {"ID": i, "name": f"Бар {i}"} for i in range(27)
            ], schema_ready=True)
            ids = client.get("/api/bars").json()["matching_ids"]
            self.assertEqual(len(ids), 27)
            selected = ids[:-1]
            for invalid in ({"ids": selected}, {"ids": [], "delete": True},
                            {"ids": selected, "status": "?", "delete": True}):
                self.assertEqual(client.patch(bulk, json=invalid).status_code, 422)
            changes = {"ids": selected, "status": "Переговоры", "note": "Связаться завтра"}
            self.assertEqual(client.patch(bulk, json=changes).status_code, 204)
            for page in (1, 2):
                items = client.post(bulk, params={"page": page}, json=selected).json()["items"]
                self.assertTrue(items)
                for item in items:
                    self.assertEqual(item["note"], changes["note"])
                    self.assertEqual(item["status"], changes["status"])
            stale = {"ids": [*selected, bar["id"]], "delete": True}
            self.assertEqual(client.patch(bulk, json=stale).status_code, 409)
            self.assertEqual(client.patch(bulk, json={"ids": selected, "delete": True}).status_code, 204)
            remaining = client.get("/api/bars").json()["items"]
            self.assertEqual([item["id"] for item in remaining], [ids[-1]])
            self.assertEqual(remaining[0]["note"], "")

            old_cookie = client.cookies.get(access.SESSION_COOKIE)
            self.assertEqual(client.post("/logout", headers={"x-snaqs-action":"logout"}).status_code, 204)
            self.assertEqual(client.get("/api/bars", headers={"cookie": f"{access.SESSION_COOKIE}={old_cookie}"}).status_code, 401)
            self.assertEqual(sign_in(personal).status_code, 200)
            access.reset(user.swapcase(), replacement)
            denied_everywhere()
            self.assertEqual(sign_in(replacement).status_code, 200)
            self.assertEqual(client.get("/api/bars").status_code, 403)
            access.revoke(user.swapcase())
            denied_everywhere()


if __name__ == "__main__":
    unittest.main()
