import os
import argparse
from datetime import datetime, timezone
from math import isfinite

from time import monotonic, sleep
from utils.progress import logger, reason

from bs4 import BeautifulSoup
from selenium.common.exceptions import StaleElementReferenceException, WebDriverException
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait

from soup_parser import SoupContentParser
from utils import json_pattern
from catalog import yandex_org_id
from models import BarImport
from parser_storage import JobStorage
from utils.browser import (CHROMIUM_ERROR_CODE, create_chrome_driver, describe_browser_page, is_limited_response,
                           open_browser_page, save_error_screenshot)
from utils.constants import type_org_mapping


DEFAULT_REQUEST_INTERVAL = 3
LIMITED_RETRY_DELAY = 30


class MapsAccessLimited(WebDriverException):
    """Яндекс Карты вернули страницу ограничения доступа."""


def card_header(browser):
    headers = browser.find_elements(By.CSS_SELECTOR, "h1.orgpage-header-view__header")
    if not headers and is_limited_response(browser.find_element(By.TAG_NAME, "body").text):
        raise MapsAccessLimited("Яндекс Карты ограничили доступ к карточке (limited)")
    return headers


class Parser:
    BASE_URL = 'https://yandex.ru/maps'

    def __init__(self, driver, max_retries=3, retry_delay=2, page_timeout=30, *,
                 request_interval=DEFAULT_REQUEST_INTERVAL):
        self.driver = driver
        self.soup_parser = SoupContentParser()
        if max_retries < 1:
            raise ValueError("max_retries must be at least 1")
        if retry_delay < 0 or page_timeout <= 0:
            raise ValueError("retry_delay must be non-negative and page_timeout must be positive")
        if not isfinite(request_interval) or request_interval < 0:
            raise ValueError("request_interval must be finite and non-negative")
        self.max_retries = max_retries
        self.retry_delay = retry_delay
        self.page_timeout = page_timeout
        self.request_interval = request_interval
        self.next_request_at = 0.0

    def open_card(self, url):
        delay = self.next_request_at - monotonic()
        if delay > 0:
            sleep(delay)
        self.next_request_at = monotonic() + self.request_interval
        open_browser_page(self.driver, url)

    def parse_data(self, storage, hrefs, source, station, outputs, start_at, *, station_progress,
                   retry_unprocessed=False):
        self.driver.maximize_window()
        parent_handle = self.driver.window_handles[0]
        duplicates = 0
        completed, total = station_progress
        station_log = f"{station} | пройдено станций {completed}/{total}"
        saved_ids = {row['ID'] for row in outputs}
        saved_urls = {row['ypage'] for row in outputs}
        def already_saved(url):
            if url in saved_urls:
                return True
            try:
                org_id = yandex_org_id(url)
            except ValueError:
                return False
            return (f'yandex:{org_id}' if org_id is not None else url) in saved_ids

        def close_organization_tab(handle):
            try:
                if handle in self.driver.window_handles:
                    self.driver.switch_to.window(handle)
                    self.driver.close()
                if parent_handle in self.driver.window_handles:
                    self.driver.switch_to.window(parent_handle)
            except Exception:
                pass

        def restart_driver():
            nonlocal parent_handle
            try:
                self.driver.quit()
            except Exception:
                pass
            self.driver = create_chrome_driver()
            self.driver.maximize_window()
            parent_handle = self.driver.window_handles[0]

        started = monotonic()
        if 0 < start_at < len(hrefs):
            logger.info("%s | продолжаю с карточки %d/%d", station_log, start_at + 1, len(hrefs))
        for position, organization_url in enumerate(hrefs[start_at:], start_at + 1):
            card_log = f"{station_log} | карточка {position}/{len(hrefs)}"
            if already_saved(organization_url):
                storage.finish_card(station, organization_url, position, retry=retry_unprocessed)
                logger.info("%s уже сохранена", card_log)
                continue
            last_error = None
            succeeded = False
            attempts_made = 0
            for attempt in range(1, self.max_retries + 1):
                attempts_made = attempt
                child_handle = None
                logger.info("%s | попытка %d/%d | открываю %s", card_log, attempt, self.max_retries, organization_url)
                stage = "открытие вкладки"
                try:
                    self.driver.switch_to.window(parent_handle)
                    self.driver.execute_script("window.open('about:blank', 'org_tab');")
                    child_handle = next(handle for handle in self.driver.window_handles if handle != parent_handle)
                    self.driver.switch_to.window(child_handle)
                    stage = "загрузка страницы"
                    self.open_card(organization_url)
                    stage = "ожидание заголовка карточки"
                    WebDriverWait(self.driver, self.page_timeout,
                                  ignored_exceptions=(StaleElementReferenceException,)).until(
                        card_header,
                        message=f"За {self.page_timeout:g} с не появился h1.orgpage-header-view__header",
                    )
                    stage = "чтение карточки"
                    soup = BeautifulSoup(self.driver.page_source, "lxml")
                    ypage = self.driver.current_url
                    data = json_pattern.read_card(self.soup_parser, soup, len(outputs) + 1, ypage)
                    name = data['name']
                    org_id = yandex_org_id(ypage)
                    if org_id is None:
                        org_id = yandex_org_id(organization_url)
                        if org_id is not None:
                            data['ypage'] = organization_url
                    data['ID'] = f'yandex:{org_id}' if org_id is not None else organization_url
                    card = None
                    if data['ID'] not in saved_ids:
                        if not name.strip():
                            raise ValueError("Не удалось прочитать название заведения")
                        card = BarImport.model_validate(data).model_dump(by_alias=True, exclude_none=True)
                except Exception as exc:
                    failure = reason(exc)
                    last_error = f"{stage}: {failure}"
                    logger.warning("%s | попытка %d/%d: %s", card_log, attempt, self.max_retries, last_error)
                    limited = isinstance(exc, MapsAccessLimited)
                    if child_handle is not None and (limited or attempt == self.max_retries):
                        last_error += " | " + describe_browser_page(self.driver)
                        if isinstance(exc, WebDriverException):
                            error_type = type(exc).__name__
                            code = CHROMIUM_ERROR_CODE.search(failure)
                            if code:
                                error_type += "_" + code[0]
                            screenshot = save_error_screenshot(storage, self.driver, "info_card", error_type, once=True)
                            if screenshot:
                                last_error += f" | скриншот: {screenshot}"
                    close_organization_tab(child_handle)
                    if limited:
                        delay = max(self.retry_delay, LIMITED_RETRY_DELAY) * attempt
                        self.next_request_at = max(self.next_request_at, monotonic() + delay)
                        logger.info("%s | ограничение доступа | пауза перед следующим запросом не менее %g с",
                                    card_log, delay)
                    elif attempt < self.max_retries:
                        logger.info("%s | через %g с перезапускаю Chromium", card_log, self.retry_delay * attempt)
                        sleep(self.retry_delay * attempt)
                        try:
                            restart_driver()
                        except Exception as restart_error:
                            raise RuntimeError(f"Не удалось перезапустить Chromium: {reason(restart_error)}") from restart_error
                else:
                    close_organization_tab(child_handle)
                    storage.finish_card(station, organization_url, position, card=card, source=source,
                                        retry=retry_unprocessed)
                    if card is None:
                        duplicates += 1
                        logger.info("%s уже загружена: %s", card_log, name)
                    else:
                        saved_ids.add(data['ID'])
                        saved_urls.add(data['ypage'])
                        outputs.append(card)
                        logger.info("%s загружена в каталог: %s", card_log, name)
                    succeeded = True
                    break
            if not succeeded:
                logger.error("%s | пропущена после %d попыток | %s | %s", card_log, attempts_made, organization_url, last_error)
                storage.finish_card(station, organization_url, position, retry=retry_unprocessed, failure={
                    'attempts': attempts_made,
                    'last_error': last_error,
                    'updated_at': datetime.now(timezone.utc).isoformat(),
                })
        skipped = storage.failed_count(station)
        logger.info("%s | обработано: %d | сохранено: %d | повторов за запуск: %d | пропущено: %d | %.1f с",
                    station, len(hrefs), len(outputs), duplicates, skipped,
                    monotonic() - started)
        self.driver.quit()


def main(storage, type_org='bar', max_retries=3, retry_delay=2, page_timeout=30, *,
         retry_unprocessed=False, request_interval=DEFAULT_REQUEST_INTERVAL):
    if type_org not in type_org_mapping:
        raise ValueError(f"Unknown organization type: {type_org}")
    inputs = storage.input_links(retry=retry_unprocessed)
    if not inputs and not retry_unprocessed:
        raise ValueError("В исходной задаче нет ссылок в базе. Перенесите старые результаты или запустите новый сбор ссылок.")
    total_stations = len(inputs)
    parser = Parser(None, max_retries=max_retries, retry_delay=retry_delay,
                    page_timeout=page_timeout, request_interval=request_interval)
    logger.info("Сбор карточек | станций: %d | ожидание заголовка: %g с | попыток: %d | интервал запросов: %g с",
                total_stations, page_timeout, max_retries, request_interval)
    processed_stations = 0
    for idx, (station, hrefs) in enumerate(inputs.items(), start=1):
        source = f"Москва Метро {station} {type_org_mapping[type_org]}.json"
        outputs, start_at = storage.station_state(station, hrefs, retry=retry_unprocessed)
        if start_at == len(hrefs):
            logger.info("Станция %d/%d: %s | ссылки уже обработаны", idx, total_stations, station)
            continue

        logger.info("Станция %d/%d: %s | запускаю Chromium", idx, total_stations, station)
        logger.info("%s | карточек: %d", station, len(hrefs))

        parser.driver = create_chrome_driver()
        try:
            parser.parse_data(storage, hrefs, source, station, outputs, start_at,
                              station_progress=(idx - 1, total_stations),
                              retry_unprocessed=retry_unprocessed)
        except Exception:
            save_error_screenshot(storage, parser.driver, 'info', station)
            try:
                parser.driver.quit()
            except Exception:
                pass
            raise
        processed_stations += 1
        logger.info("Обход станций: %d/%d | обработано за запуск: %d", idx, total_stations, processed_stations)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description="Parse organization pages for the assigned job")
    cli.add_argument("type_org", nargs="?", default=os.getenv("ORG_TYPE", "bar"), choices=type_org_mapping)
    cli.add_argument("--retries", type=int, default=int(os.getenv('INFO_MAX_RETRIES', '3')))
    cli.add_argument("--retry-delay", type=float, default=float(os.getenv('INFO_RETRY_DELAY', '2')))
    cli.add_argument("--page-timeout", type=float, default=float(os.getenv('INFO_PAGE_TIMEOUT', '30')))
    cli.add_argument("--request-interval", type=float, default=os.getenv("INFO_REQUEST_INTERVAL", str(DEFAULT_REQUEST_INTERVAL)),
                     help="Minimum interval between opening card pages, in seconds")
    cli.add_argument("--retry-unprocessed", action="store_true", help="Retry pending links recorded for the job")
    args = cli.parse_args()
    main(JobStorage.from_environment(), args.type_org, args.retries, args.retry_delay, args.page_timeout,
         retry_unprocessed=args.retry_unprocessed,
         request_interval=args.request_interval)
