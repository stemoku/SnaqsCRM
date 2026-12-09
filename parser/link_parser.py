import os
import random
import argparse
from pathlib import Path
from time import monotonic, sleep
from utils.progress import logger, reason

from selenium import webdriver
from selenium.webdriver import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import (
    InvalidSessionIdException,
    NoSuchWindowException,
    StaleElementReferenceException,
    MoveTargetOutOfBoundsException,
    TimeoutException,
    WebDriverException,
)


from utils.constants import ACCEPT_BUTTON, get_metro_stations_by_line, get_metro_lines, type_org_mapping
from utils.browser import close_chrome_driver, create_chrome_driver, open_browser_page, save_error_screenshot
from utils.checkpoints import read_links, write_json

STATION_ATTEMPTS = 3
STATION_RETRY_DELAY = 2


class LinksCollector:

    def __init__(self,
                 driver: webdriver.Chrome,
                 link='https://yandex.ru/maps',
                 max_errors=5,
                 accept_button=ACCEPT_BUTTON,
                 accept=False):
        self.driver = driver
        self.max_errors = max_errors
        self.link = link
        self.accept_button = accept_button
        self.accept = accept
        # локатор индикатора загрузки списка результатов (нужно подогнать под фактический DOM)
        self.loading_locator = (By.CSS_SELECTOR, '.progress__spinner')

    def _init_driver(self):
        self.driver.maximize_window()


    def _open_page(self, request):
        logger.info("Открываю карту для поиска: %s", request)
        open_browser_page(self.driver, self.link)
        sleep(random.uniform(1, 2))
        wait = WebDriverWait(self.driver, 20)
        # click container to focus search
        wait.until(EC.element_to_be_clickable((By.CLASS_NAME, 'search-form-view__input'))).click()
        # type into the actual input (nested input.input__control)
        search_input = wait.until(EC.visibility_of_element_located((By.CSS_SELECTOR, '.search-form-view__input input.input__control')))
        search_input.clear()
        search_input.send_keys(request)
        sleep(random.uniform(0.4, 0.7))
        self.driver.find_element(By.CLASS_NAME, 'small-search-form-view__button').click()
        # Нажимаем на кнопку поиска
        sleep(random.uniform(1.4, 2))
        logger.info("Запрос отправлен. Ожидаю список заведений")
        wait.until(EC.presence_of_element_located((By.CLASS_NAME, 'scroll__scrollbar-thumb')))

        if self.accept:
            wait.until(EC.element_to_be_clickable((By.XPATH, self.accept_button))).click()

    def _scroll_results(self, offset: int = 40, max_retries: int = 3) -> bool:
        """
        Пытается проскроллить список результатов.
        Возвращает True, если скролл выполнен успешно, False если достигнут конец списка.
        """
        scroll_errors = 0
        while scroll_errors < max_retries:
            try:
                slider = self.driver.find_element(By.CLASS_NAME, 'scroll__scrollbar-thumb')

                # move slider by a small, fixed offset to avoid
                # "move target out of bounds" when the scrollbar
                # is already near the bottom
                ActionChains(self.driver).move_to_element(slider).click_and_hold(slider).move_by_offset(0, offset).release().perform()
                return True
            except (StaleElementReferenceException, MoveTargetOutOfBoundsException):
                scroll_errors += 1
                offset = int(offset / 2) or 1
                sleep(random.uniform(0.5, 3.0))

        # if we consistently cannot move the slider, assume end of list
        return False

    def _wait_loading_indicator(self, timeout: float = 30.0):
        # 1) быстрый чек, появился ли индикатор
        is_loading = False
        try:
            WebDriverWait(self.driver, 0.5).until(
                EC.presence_of_element_located(self.loading_locator)
            )
            is_loading = True
        except TimeoutException:
            is_loading = False

        # 2) если индикатор есть – ждём до timeout секунд, пока он не исчезнет
        if is_loading:
            try:
                WebDriverWait(self.driver, timeout).until(
                    EC.invisibility_of_element_located(self.loading_locator)
                )
            except TimeoutException:
                logger.warning("Список продолжает загружаться спустя %g с", timeout)


    def run(self, city, place, type_org_ru, type_org):
        self._init_driver()
        request = city + ' ' + place + ' ' + type_org_ru
        self._open_page(request)
        organizations_hrefs = []
        count = 0
        link_number = [0]
        errors = 0
        stop_reason = None
        while self.max_errors > errors:
            try:
                # re-acquire scrollbar each iteration to avoid stale element
                if not self._scroll_results(offset=40, max_retries=3):
                    stop_reason = "scroll_end"
                    break

                # после каждого скролла проверяем наличие индикатора загрузки
                self._wait_loading_indicator(timeout=30.0)

                slider_organizations_hrefs = self.driver.find_elements(By.CSS_SELECTOR, 'a.link-overlay[href*="/maps/org/"]')
                slider_organizations_hrefs = [href.get_attribute("href") for href in slider_organizations_hrefs]
                organizations_hrefs = list(set(organizations_hrefs + slider_organizations_hrefs))
                count += 1
                if count % 3 == 0:
                    if len(organizations_hrefs) == link_number[-1]:
                        errors += 1
                    logger.info("%s | прокруток: %d | ссылок: %d (+%d за три прокрутки) | лимит ошибок и проверок без прироста: %d/%d", place, count, len(organizations_hrefs), len(organizations_hrefs)-link_number[-1], errors, self.max_errors)
                    link_number.append(len(organizations_hrefs))

                sleep(random.uniform(0.05, 0.1))
            except (InvalidSessionIdException, NoSuchWindowException):
                raise
            except Exception as exc:
                errors += 1
                logger.warning("%s | после %d прокруток | сбой %d/%d: %s", place, count, errors, self.max_errors, reason(exc))
                sleep(random.uniform(0.3, 0.4))
        if stop_reason == "scroll_end":
            logger.info("%s | прокрутка больше не продвигается", place)
        else:
            logger.warning("%s | исчерпан лимит ошибок и проверок без новых ссылок (%d)", place, self.max_errors)

        output = Path('links') / type_org / f'{request}.json'
        write_json(output, {'1': [url for url in organizations_hrefs if url]})
        logger.info("%s | сохранено ссылок: %d | %s", place, len(organizations_hrefs), output)


def collect_station(city, station, type_org):
    """Повторяет сбор на одной станции при сбое Chromium или ожидания страницы."""
    driver = None
    try:
        for attempt in range(1, STATION_ATTEMPTS + 1):
            logger.info("%s | попытка %d/%d", station, attempt, STATION_ATTEMPTS)
            try:
                if driver is None:
                    logger.info("%s | запускаю Chromium", station)
                    driver = create_chrome_driver()
                LinksCollector(driver).run(city, f"Метро {station}", type_org_mapping[type_org], type_org)
                return
            except WebDriverException as exc:
                failure = reason(exc)
                if attempt == STATION_ATTEMPTS:
                    raise RuntimeError(f"{station} | сбор ссылок не удался после {attempt} попыток | {failure}") from exc
                delay = STATION_RETRY_DELAY * attempt
                logger.warning("%s | попытка %d/%d: %s | повтор через %d с",
                               station, attempt, STATION_ATTEMPTS, failure, delay)
                if attempt + 1 == STATION_ATTEMPTS or isinstance(exc, (InvalidSessionIdException, NoSuchWindowException)):
                    close_chrome_driver(driver)
                    driver = None
                sleep(delay)
    except Exception:
        save_error_screenshot(driver, 'links', f'{type_org}_{station}')
        raise
    finally:
        close_chrome_driver(driver)


def main(type_org='bar', city='Москва'):
    if type_org not in type_org_mapping:
        raise ValueError(f"Unknown organization type: {type_org}")
    work_items = []
    seen = set()
    for line in get_metro_lines():
        if "МЦД" in line or "Троицкая" in line:
            continue
        for station in get_metro_stations_by_line(line):
            if station in seen:
                continue
            seen.add(station)
            output = Path('links') / type_org / f'{city} Метро {station} {type_org_mapping[type_org]}.json'
            try:
                read_links(output)
            except (FileNotFoundError, ValueError):
                pass
            else:
                logger.info("%s | ссылки уже сохранены", station)
                continue
            work_items.append((line, station))

    total = len(work_items)
    logger.info("Сбор ссылок | город: %s | тип: %s | станций к обработке: %d", city, type_org, total)

    for idx, (line, station) in enumerate(work_items, start=1):
        started = monotonic()
        logger.info("Станция %d/%d: %s | линия: %s", idx, total, station, line)
        sleep(1)
        collect_station(city, station, type_org)
        logger.info("Завершена станция %d/%d: %s | %.1f с", idx, total, station, monotonic()-started)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description="Collect Yandex Maps organization links")
    cli.add_argument("type_org", nargs="?", default=os.getenv("ORG_TYPE", "bar"), choices=type_org_mapping)
    cli.add_argument("--city", default=os.getenv("CITY", "Москва"))
    args = cli.parse_args()
    main(args.type_org, args.city)
