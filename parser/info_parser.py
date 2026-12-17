import os
import json
import random
import argparse
from pathlib import Path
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
from utils.constants import get_parsed_stations
from utils.browser import (CHROMIUM_ERROR_CODE, create_chrome_driver, describe_browser_page, is_limited_response,
                           open_browser_page, save_error_screenshot)
from utils.checkpoints import links_by_station, progress_path, read_links, read_unprocessed, resume_position, write_json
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

    def __init__(self, driver, output_format='json', max_retries=3, retry_delay=2, page_timeout=30, *,
                 request_interval=DEFAULT_REQUEST_INTERVAL):
        self.driver = driver
        self.soup_parser = SoupContentParser()
        if output_format != 'json':
            raise ValueError("output_format must be json")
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

    def parse_data(self, hrefs, output_name, station=None, *, station_progress=None,
                   save_to_catalog=False, retry_unprocessed=False):
        if save_to_catalog:
            from catalog import upsert_rows, yandex_org_id
            from models import BarImport

        self.driver.maximize_window()
        parent_handle = self.driver.window_handles[0]
        duplicates = 0
        output_dir = Path('result_output')
        station_name = station or output_name
        station_log = station_name
        if station_progress is not None:
            completed, total = station_progress
            station_log = f"{station_name} | пройдено станций {completed}/{total}"
        failure_path = output_dir / 'unprocessed.json'
        unprocessed = read_unprocessed(failure_path)
        json_path = output_dir / (output_name + '.json')
        try:
            outputs = json.loads(json_path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            outputs = []
        saved_ids = {row['ID'] for row in outputs}
        saved_urls = {row['ypage'] for row in outputs}
        start_at = 0 if retry_unprocessed else resume_position(json_path, hrefs)

        def save_position(position, organization_url):
            if not retry_unprocessed:
                write_json(progress_path(json_path), {'position': position, 'link': organization_url})

        def already_saved(url):
            if url in saved_urls:
                return True
            if save_to_catalog:
                try:
                    org_id = yandex_org_id(url)
                except ValueError:
                    return False
                return (f'yandex:{org_id}' if org_id is not None else url) in saved_ids
            return False

        def update_unprocessed(organization_url, attempts=None, error=None):
            nonlocal unprocessed
            old_count = len(unprocessed)
            unprocessed = [
                item for item in unprocessed
                if not (item.get('station') == station_name and item.get('link') == organization_url)
            ]
            if attempts is not None:
                unprocessed.append({
                    'station': station_name,
                    'link': organization_url,
                    'attempts': attempts,
                    'last_error': error,
                    'updated_at': datetime.now(timezone.utc).isoformat(),
                })
            if attempts is not None or len(unprocessed) != old_count:
                write_json(failure_path, {'unprocessed': unprocessed})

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
                update_unprocessed(organization_url)
                save_position(position, organization_url)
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
                    if save_to_catalog:
                        org_id = yandex_org_id(ypage)
                        if org_id is None:
                            org_id = yandex_org_id(organization_url)
                            if org_id is not None:
                                data['ypage'] = organization_url
                        data['ID'] = f'yandex:{org_id}' if org_id is not None else organization_url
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
                            screenshot = save_error_screenshot(self.driver, "info_card", error_type, once=True)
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
                    if save_to_catalog:
                        if data['ID'] in saved_ids:
                            duplicates += 1
                            succeeded = True
                            update_unprocessed(organization_url)
                            logger.info("%s уже загружена: %s", card_log, name)
                            break
                        try:
                            upsert_rows(json_path.name, station_name, [card], schema_ready=True)
                        except Exception as exc:
                            raise RuntimeError(
                                f"{station_name}: не удалось записать карточку {name} в каталог: {reason(exc)}"
                            ) from exc
                        saved_ids.add(data['ID'])
                    outputs.append(data)
                    saved_urls.add(data['ypage'])
                    write_json(json_path, outputs)
                    succeeded = True
                    update_unprocessed(organization_url)
                    message = "загружена в каталог" if save_to_catalog else "прочитана"
                    logger.info("%s %s: %s", card_log, message, name)
                    break
            if not succeeded:
                logger.error("%s | пропущена после %d попыток | %s | %s", card_log, attempts_made, organization_url, last_error)
                update_unprocessed(organization_url, attempts_made, last_error)

            save_position(position, organization_url)
        skipped = sum(item['station'] == station_name for item in unprocessed)
        logger.info("%s | обработано: %d | сохранено: %d | повторов за запуск: %d | пропущено: %d | %.1f с",
                    station_name, len(hrefs), len(outputs), duplicates, skipped,
                    monotonic() - started)
        self.driver.quit()


def main(type_org='bar', output_format='json', max_retries=3, retry_delay=2, page_timeout=30, *,
         save_to_catalog=False, retry_unprocessed=False, request_interval=DEFAULT_REQUEST_INTERVAL, schema_ready=False):
    if type_org not in type_org_mapping:
        raise ValueError(f"Unknown organization type: {type_org}")
    links_dir = Path('links') / type_org
    if not retry_unprocessed and not links_dir.is_dir():
        logger.warning("Каталог ссылок отсутствует: %s", links_dir)
        return
    if save_to_catalog and not schema_ready:
        from catalog import engine, prepare_schema

        with engine.begin() as db:
            prepare_schema(db)
    failed_by_station = links_by_station(read_unprocessed(Path('result_output/unprocessed.json'))) if retry_unprocessed else {}
    stations = list(failed_by_station) if retry_unprocessed else get_parsed_stations(type_org)
    total_stations = len(stations)
    parser = Parser(None, output_format=output_format, max_retries=max_retries, retry_delay=retry_delay,
                    page_timeout=page_timeout, request_interval=request_interval)
    logger.info("Сбор карточек | станций: %d | ожидание заголовка: %g с | попыток: %d | интервал запросов: %g с",
                total_stations, page_timeout, max_retries, request_interval)
    processed_stations = 0
    for idx, station in enumerate(stations, start=1):
        target_file = f"Москва Метро {station} {type_org_mapping[type_org]}.json"
        hrefs = failed_by_station[station] if retry_unprocessed else read_links(links_dir / target_file)
        if not retry_unprocessed and resume_position(Path('result_output') / target_file, hrefs) == len(hrefs):
            logger.info("Станция %d/%d: %s | ссылки уже обработаны", idx, total_stations, station)
            continue

        output_name = os.path.splitext(target_file)[0]
        logger.info("Станция %d/%d: %s | запускаю Chromium", idx, total_stations, station)
        logger.info("Вход: %s | карточек: %d | результат: result_output/%s.json", target_file, len(hrefs), output_name)

        parser.driver = create_chrome_driver()
        try:
            parser.parse_data(hrefs, output_name, station=station, station_progress=(idx - 1, total_stations),
                              save_to_catalog=save_to_catalog,
                              retry_unprocessed=retry_unprocessed)
        except Exception:
            save_error_screenshot(parser.driver, 'info', station)
            try:
                parser.driver.quit()
            except Exception:
                pass
            raise
        processed_stations += 1
        logger.info("Обход станций: %d/%d | обработано за запуск: %d", idx, total_stations, processed_stations)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description="Parse organization pages into JSON")
    cli.add_argument("type_org", nargs="?", default=os.getenv("ORG_TYPE", "bar"), choices=type_org_mapping)
    cli.add_argument("--format", choices=('json',), default='json')
    cli.add_argument("--retries", type=int, default=int(os.getenv('INFO_MAX_RETRIES', '3')))
    cli.add_argument("--retry-delay", type=float, default=float(os.getenv('INFO_RETRY_DELAY', '2')))
    cli.add_argument("--page-timeout", type=float, default=float(os.getenv('INFO_PAGE_TIMEOUT', '30')))
    cli.add_argument("--request-interval", type=float, default=os.getenv("INFO_REQUEST_INTERVAL", str(DEFAULT_REQUEST_INTERVAL)),
                     help="Minimum interval between opening card pages, in seconds")
    cli.add_argument("--save-to-catalog", action="store_true", help="Save each parsed organization to the catalog")
    cli.add_argument("--schema-ready", action="store_true", help="Use the schema prepared by the application")
    cli.add_argument("--retry-unprocessed", action="store_true", help="Retry pending links from unprocessed.json")
    args = cli.parse_args()
    main(args.type_org, args.format, args.retries, args.retry_delay, args.page_timeout,
         save_to_catalog=args.save_to_catalog, retry_unprocessed=args.retry_unprocessed,
         request_interval=args.request_interval, schema_ready=args.schema_ready)
