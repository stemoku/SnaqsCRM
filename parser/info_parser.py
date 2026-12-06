import os
import json
import random
import argparse
from pathlib import Path
from datetime import datetime, timezone

from time import monotonic, sleep
from utils.progress import logger, reason

from bs4 import BeautifulSoup
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC

from soup_parser import SoupContentParser
from utils import json_pattern
from utils.constants import get_parsed_files, get_parsed_stations
from utils.browser import create_chrome_driver, save_error_screenshot
from utils.constants import type_org_mapping


class Parser:
    BASE_URL = 'https://yandex.ru/maps'

    def __init__(self, driver, output_format='json', max_retries=3, retry_delay=2, page_timeout=30):
        self.driver = driver
        self.soup_parser = SoupContentParser()
        if output_format != 'json':
            raise ValueError("output_format must be json")
        if max_retries < 1:
            raise ValueError("max_retries must be at least 1")
        if retry_delay < 0 or page_timeout <= 0:
            raise ValueError("retry_delay must be non-negative and page_timeout must be positive")
        self.max_retries = max_retries
        self.retry_delay = retry_delay
        self.page_timeout = page_timeout

    def parse_data(self, hrefs, output_name, station=None, *, save_to_catalog=False):
        if save_to_catalog:
            from catalog import upsert_rows, yandex_org_id
            from models import BarImport

        self.driver.maximize_window()
        parent_handle = self.driver.window_handles[0]
        outputs = []
        saved_ids = set()
        duplicates = 0
        output_dir = 'result_output'
        os.makedirs(output_dir, exist_ok=True)
        station_name = station or output_name
        failure_path = Path(output_dir) / 'unprocessed.json'
        try:
            failure_data = json.loads(failure_path.read_text(encoding='utf-8'))
            unprocessed = failure_data.get('unprocessed', []) if isinstance(failure_data, dict) else []
        except FileNotFoundError:
            unprocessed = []
        except (json.JSONDecodeError, OSError) as exc:
            logger.warning("Не удалось прочитать %s: %s", failure_path, reason(exc))
            unprocessed = []
        json_path = Path(output_dir) / (output_name + '.json')

        def save_outputs():
            if not outputs:
                return
            temporary_path = json_path.with_suffix('.json.tmp')
            with temporary_path.open('w', encoding='utf-8') as output_file:
                json.dump(outputs, output_file, ensure_ascii=False, indent=2)
            temporary_path.replace(json_path)

        def save_unprocessed():
            temporary_path = failure_path.with_suffix('.json.tmp')
            temporary_path.write_text(
                json.dumps({'unprocessed': unprocessed}, ensure_ascii=False, indent=2),
                encoding='utf-8',
            )
            os.replace(temporary_path, failure_path)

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
                save_unprocessed()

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
        for position, organization_url in enumerate(hrefs, 1):
            last_error = None
            succeeded = False
            attempts_made = 0
            for attempt in range(1, self.max_retries + 1):
                attempts_made = attempt
                child_handle = None
                logger.info("%s | карточка %d/%d | попытка %d/%d | открываю %s", station_name, position, len(hrefs), attempt, self.max_retries, organization_url)
                try:
                    self.driver.switch_to.window(parent_handle)
                    self.driver.execute_script("window.open('about:blank', 'org_tab');")
                    child_handle = next(handle for handle in self.driver.window_handles if handle != parent_handle)
                    self.driver.switch_to.window(child_handle)
                    self.driver.get(organization_url)
                    WebDriverWait(self.driver, self.page_timeout).until(
                        EC.presence_of_element_located((By.CSS_SELECTOR, 'h1.orgpage-header-view__header'))
                    )
                    soup = BeautifulSoup(self.driver.page_source, "lxml")
                    name = self.soup_parser.get_name(soup)
                    address = self.soup_parser.get_address(soup)
                    website = self.soup_parser.get_website(soup)
                    opening_hours = self.soup_parser.get_opening_hours(soup)
                    ypage = self.driver.current_url
                    rating = self.soup_parser.get_rating(soup)
                    social = self.soup_parser.get_social(soup)
                    phone = self.soup_parser.get_phone(soup)
                    categories = self.soup_parser.get_categories(soup)
                    data = json_pattern.into_json(
                        len(outputs) + 1, name, address, website, opening_hours, ypage, rating,
                        phone, social, categories, rating_count=self.soup_parser.get_rating_count(soup),
                    )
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
                    last_error = reason(exc)
                    logger.warning("%s | карточка %d/%d | попытка %d/%d: %s", station_name, position, len(hrefs), attempt, self.max_retries, last_error)
                    close_organization_tab(child_handle)
                    if attempt < self.max_retries:
                        logger.info("Через %g с перезапускаю Chromium для повторной попытки", self.retry_delay * attempt)
                        sleep(self.retry_delay * attempt)
                        try:
                            restart_driver()
                        except Exception as restart_error:
                            last_error = f'{last_error}; browser restart failed: {restart_error}'
                            break
                else:
                    close_organization_tab(child_handle)
                    if save_to_catalog:
                        if data['ID'] in saved_ids:
                            duplicates += 1
                            succeeded = True
                            update_unprocessed(organization_url)
                            logger.info("%s | карточка %d/%d уже загружена: %s",
                                        station_name, position, len(hrefs), name)
                            break
                        try:
                            upsert_rows(json_path.name, station_name, [card], schema_ready=True)
                        except Exception as exc:
                            raise RuntimeError(
                                f"{station_name}: не удалось записать карточку {name} в каталог: {reason(exc)}"
                            ) from exc
                        saved_ids.add(data['ID'])
                    outputs.append(data)
                    succeeded = True
                    update_unprocessed(organization_url)
                    message = "загружена в каталог" if save_to_catalog else "прочитана"
                    logger.info("%s | карточка %d/%d %s: %s", station_name, position, len(hrefs), message, name)
                    if len(outputs) % 100 == 0:
                        save_outputs()
                    break
            if not succeeded:
                logger.error("%s | пропущена карточка %d/%d после %d попыток | %s | %s", station_name, position, len(hrefs), attempts_made, organization_url, last_error)
                update_unprocessed(organization_url, attempts_made, last_error)

        save_outputs()
        logger.info("%s | обработано: %d | сохранено: %d | повторов: %d | пропущено: %d | %.1f с",
                    station_name, len(hrefs), len(outputs), duplicates, len(hrefs) - len(outputs) - duplicates,
                    monotonic() - started)
        self.driver.quit()


def main(type_org='bar', output_format='json', max_retries=3, retry_delay=2, page_timeout=30, *, save_to_catalog=False):
    if type_org not in type_org_mapping:
        raise ValueError(f"Unknown organization type: {type_org}")
    links_dir = f'links/{type_org}'
    if not os.path.isdir(links_dir):
        logger.warning("Каталог ссылок отсутствует: %s", links_dir)
        return
    if save_to_catalog:
        from catalog import engine, prepare_schema

        with engine.begin() as db:
            prepare_schema(db)
    files = os.listdir(links_dir)
    files_set = set(files)
    stations = get_parsed_stations(type_org)
    parsed_stations = get_parsed_files(type_org)
    total_stations = len(stations)
    logger.info("Сбор карточек | станций: %d | ожидание заголовка: %g с | попыток: %d", total_stations, page_timeout, max_retries)
    processed_stations = 0
    for idx, station in enumerate(stations, start=1):
        if station in parsed_stations:
            logger.info("Станция %d/%d: %s | результат уже существует", idx, total_stations, station)
            continue

        target_file = f"Москва Метро {station} {type_org_mapping[type_org]}.json"
        if target_file not in files_set:
            logger.warning("Станция %d/%d: %s | файл не найден: %s", idx, total_stations, station, target_file)
            continue

        json_path = os.path.join('links', type_org, target_file)
        with open(json_path, 'r', encoding='utf-8') as f:
            hrefs = json.load(f)['1']

        output_name = os.path.splitext(target_file)[0]
        logger.info("Станция %d/%d: %s | запускаю Chromium", idx, total_stations, station)
        logger.info("Вход: %s | карточек: %d | результат: result_output/%s.json", target_file, len(hrefs), output_name)

        driver = create_chrome_driver()
        parser = Parser(
            driver,
            output_format=output_format,
            max_retries=max_retries,
            retry_delay=retry_delay,
            page_timeout=page_timeout,
        )
        try:
            parser.parse_data(hrefs, output_name, station=station, save_to_catalog=save_to_catalog)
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
    cli.add_argument("--save-to-catalog", action="store_true", help="Save each parsed organization to the catalog")
    args = cli.parse_args()
    main(args.type_org, args.format, args.retries, args.retry_delay, args.page_timeout,
         save_to_catalog=args.save_to_catalog)
