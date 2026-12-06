"""Проверка существующих карточек без изменения каталога."""
import re
import sys
from time import monotonic
from urllib.parse import urlsplit

from selenium import webdriver
from selenium.common.exceptions import StaleElementReferenceException, TimeoutException, WebDriverException
from selenium.webdriver.common.by import By
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.support.ui import WebDriverWait
from catalog import engine
from parser_jobs import checks, verification_bars
from utils.browser import chrome_options
from utils.progress import logger, reason


CLOSURE_MESSAGES = ("больше не работает", "организация закрыта навсегда", "закрыто навсегда",
                    "организация не найдена", "такой организации нет")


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


def classify(text, same_card, has_title, working_statuses=()):
    """Отличает явное закрытие от режима работы и ошибок загрузки."""
    if any(marker in text.casefold() for marker in ("подтвердите, что вы", "вы не робот", "captcha")):
        return "unknown", "Карта запросила проверку пользователя"
    if not same_card:
        return None
    messages = {" ".join(status.casefold().split()) for status in working_statuses}
    if not has_title:
        messages.update(line.strip().casefold() for line in text.splitlines())
    for label in CLOSURE_MESSAGES:
        if label in messages:
            return "candidate", label.capitalize()
    if has_title:
        return "found", "Карточка доступна"
    return None


def inspect_card(driver, url):
    """Ожидает признаков карточки или явного сообщения карты."""
    driver.get(url)
    title_seen_at = None

    def observe(browser):
        nonlocal title_seen_at
        same_card = card_url(browser.current_url) == url
        headers = browser.find_elements(By.CSS_SELECTOR, "h1.orgpage-header-view__header")
        statuses = [element.text.strip() for element in browser.find_elements(
            By.CSS_SELECTOR, ".business-working-status-view"
        ) if element.is_displayed()]
        result = classify(browser.find_element(By.TAG_NAME, "body").text,
                          same_card, any(h.is_displayed() for h in headers), statuses)
        if result and result[0] == "found" and not any(statuses):
            # Блок режима работы может появиться позже заголовка.
            now = monotonic()
            if title_seen_at is None:
                title_seen_at = now
            if now - title_seen_at < 1:
                return None
        else:
            title_seen_at = None
        return result

    try:
        return WebDriverWait(driver, 12, ignored_exceptions=(StaleElementReferenceException,)).until(observe)
    except TimeoutException:
        return "unknown", "Карточка не распознана или ссылка ведёт в другое место"


def main(job_id):
    """Сохраняет результат каждой проверки отдельно, включая частичный запуск."""
    with engine.connect() as db:
        venues = verification_bars(db, job_id)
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
