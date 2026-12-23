"""Проверка и обновление существующих карточек по Яндекс Картам."""
import re
from time import monotonic
from urllib.parse import urlsplit

from bs4 import BeautifulSoup
from selenium.common.exceptions import StaleElementReferenceException, TimeoutException, WebDriverException
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from catalog import engine
from models import BarImport
from parser_jobs import save_verification_result, verification_bars
from parser_storage import JobStorage
from soup_parser import SoupContentParser
from utils.browser import close_chrome_driver, create_chrome_driver, is_limited_response, open_browser_page
from utils.json_pattern import read_card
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
    page_text = text.casefold()
    if is_limited_response(page_text):
        return "unknown", "Яндекс Карты ограничили доступ к карточке"
    if any(marker in page_text for marker in ("подтвердите, что вы", "вы не робот", "captcha")):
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
    open_browser_page(driver, url)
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


def read_verified_details(driver, parser, bar_id, url):
    """Читает данные из уже открытой карточки проверенной организации."""
    current_url = driver.current_url
    soup = BeautifulSoup(driver.page_source, "lxml")
    if card_url(current_url) != url or card_url(driver.current_url) != url:
        raise ValueError("Открылась другая организация")
    card = read_card(parser, soup, bar_id, current_url)
    if not card["name"].strip():
        raise ValueError("Не удалось прочитать название заведения")
    return BarImport.model_validate(card).model_dump(by_alias=True, exclude_none=True)


def main(storage):
    """Сохраняет результат и изменения каждой карточки отдельно."""
    with engine.connect() as db:
        venues = verification_bars(db, storage.job_id)
    driver = None
    parser = SoupContentParser()
    logger.info("Актуализация | заведений к проверке: %d", len(venues))
    try:
        for index, bar in enumerate(venues, 1):
            url = card_url(bar.ypage)
            details = None
            logger.info("%d/%d | №%d | %s", index, len(venues), bar.id, bar.name)
            if url:
                if driver is None:
                    driver = create_chrome_driver()
                try:
                    result, message = inspect_card(driver, url)
                    if result == "found":
                        details = read_verified_details(driver, parser, bar.id, url)
                except WebDriverException as exc:
                    result, message = "unknown", reason(exc)[:400]
                except ValueError as exc:
                    result, message = "unknown", f"Не удалось прочитать данные карточки: {reason(exc)}"[:400]
            else:
                result, message = "unknown", "Нет прямой ссылки на организацию в Яндекс Картах"
            with storage.write() as db:
                message = save_verification_result(db, storage.job_id, bar.id, url, result, message, details=details)
            logger.info("№%d | %s", bar.id, message)
    finally:
        close_chrome_driver(driver)


if __name__ == "__main__":
    main(JobStorage.from_environment())
