"""Проверка существующих карточек без изменения каталога."""
import re
import sys
from urllib.parse import urlsplit

from selenium import webdriver
from selenium.common.exceptions import TimeoutException, WebDriverException
from selenium.webdriver.common.by import By
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.support.ui import WebDriverWait
from sqlalchemy import select

from catalog import bars, engine
from parser_jobs import checks
from utils.browser import chrome_options
from utils.progress import logger, reason


def card_url(raw):
    """Извлекает ID организации из сохранённой ссылки."""
    try:
        url = urlsplit(raw or "")
        if url.scheme not in ("https", "http") or url.hostname not in (
            "yandex.ru", "www.yandex.ru", "yandex.com", "www.yandex.com"
        ):
            return None
        match = re.fullmatch(r"/maps/org/(?:[^/]+/)?([0-9]+)(?:/.*)?", url.path)
        return f"https://yandex.ru/maps/org/{match[1]}/" if match else None
    except ValueError:
        return None


def classify(text, same_card, has_title):
    """Отличает явное закрытие от режима работы и ошибок загрузки."""
    lines = {line.strip().casefold() for line in text.splitlines()}
    if any(marker in text.casefold() for marker in ("подтвердите, что вы", "вы не робот", "captcha")):
        return "unknown", "Карта запросила проверку пользователя"
    for label in ("больше не работает", "организация закрыта навсегда", "закрыто навсегда",
                  "организация не найдена", "такой организации нет"):
        if same_card and label in lines:
            return "candidate", label.capitalize()
    if same_card and has_title:
        return "found", "Карточка доступна"
    return None


def inspect_card(driver, url):
    """Ожидает признаков карточки или явного сообщения карты."""
    driver.get(url)
    def observe(browser):
        headers = browser.find_elements(By.CSS_SELECTOR, "h1.orgpage-header-view__header")
        return classify(browser.find_element(By.TAG_NAME, "body").text,
                        card_url(browser.current_url) == url, any(h.is_displayed() for h in headers))
    try:
        return WebDriverWait(driver, 12).until(observe)
    except TimeoutException:
        return "unknown", "Карточка не распознана или ссылка ведёт в другое место"


def main(job_id):
    """Сохраняет результат каждой проверки отдельно, включая частичный запуск."""
    with engine.connect() as db:
        venues = db.execute(select(bars.c.id, bars.c.name, bars.c.ypage)
                            .where(~bars.c.is_deleted).order_by(bars.c.id)).all()
    driver = None
    logger.info("Актуализация | заведений к проверке: %d", len(venues))
    try:
        for index, bar in enumerate(venues, 1):
            url = card_url(bar.ypage)
            logger.info("%d/%d | №%d | %s", index, len(venues), bar.id, bar.name)
            if url:
                if driver is None:
                    driver = webdriver.Chrome(service=Service("/usr/bin/chromedriver"), options=chrome_options())
                    driver.set_page_load_timeout(30)
                try:
                    result, message = inspect_card(driver, url)
                except WebDriverException as exc:
                    result, message = "unknown", reason(exc)[:400]
            else:
                result, message = "unknown", "Нет прямой ссылки на организацию в Яндекс Картах"
            with engine.begin() as db:
                db.execute(checks.insert().values(job_id=job_id, bar_id=bar.id, result=result,
                                                  reason=message, url=url))
            logger.info("№%d | %s", bar.id, message)
    finally:
        if driver is not None:
            driver.quit()


if __name__ == "__main__":
    main(int(sys.argv[1]))
