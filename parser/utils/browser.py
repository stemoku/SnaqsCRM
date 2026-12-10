"""Shared Chrome setup for local and containerized runs."""

import os
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

from .progress import logger, reason

from selenium import webdriver
from selenium.common.exceptions import WebDriverException
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By

CHROMIUM_ERROR_CODE = re.compile(r"(?:ERR_|DNS_PROBE_)[A-Z0-9_]+")


def is_limited_response(text):
    """Распознаёт страницу Яндекс Карт с единственным сообщением limited."""
    return text.strip().casefold() == "limited"


def chrome_options() -> Options:
    options = Options()
    binary = os.getenv("CHROME_BIN") or shutil.which("chromium") or shutil.which("chromium-browser")
    if binary:
        options.binary_location = binary
    options.add_argument("--headless=new")
    if sys.platform.startswith("linux"):
        options.add_argument("--no-sandbox")
        options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--disable-gpu")
    options.add_argument("--window-size=1920,1080")
    return options


def create_chrome_driver():
    options = chrome_options()
    driver_path = os.getenv("CHROMEDRIVER") or shutil.which("chromedriver")
    service = Service(executable_path=driver_path) if driver_path else Service()
    driver = webdriver.Chrome(service=service, options=options)

    # Yandex Maps returns a plain-text "limited" document to Chromium's
    # HeadlessChrome UA in Docker. Keep the actual browser/version/platform,
    # but expose the equivalent regular Chrome UA for headless requests.
    try:
        driver.set_page_load_timeout(30)
        user_agent = driver.execute_script("return navigator.userAgent")
        if "HeadlessChrome/" in user_agent:
            driver.execute_cdp_cmd(
                "Network.setUserAgentOverride",
                {"userAgent": user_agent.replace("HeadlessChrome/", "Chrome/")},
            )
    except Exception:
        close_chrome_driver(driver)
        raise
    return driver


def close_chrome_driver(driver):
    if driver is None:
        return
    try:
        driver.quit()
    except Exception as exc:
        logger.warning("Не удалось завершить Chromium: %s", reason(exc))


def open_browser_page(driver, url):
    """Открывает страницу и сообщает код встроенной страницы ошибки Chromium."""
    driver.get(url)
    for element in driver.find_elements(By.CSS_SELECTOR, ".error-code, #error-code"):
        code = element.text.strip()
        if CHROMIUM_ERROR_CODE.fullmatch(code.removeprefix("NET::")):
            raise WebDriverException(f"Страница ошибки Chromium: {code}")


def describe_browser_page(driver):
    """Возвращает состояние вкладки для диагностики ошибки загрузки."""
    try:
        url, title, ready_state = driver.execute_script("return [location.href, document.title, document.readyState]")
    except Exception:
        return "Состояние вкладки недоступно"
    title = " ".join(str(title or "").split())[:160] or "—"
    return f"URL вкладки: {url} | заголовок: {title} | readyState: {ready_state}"


def save_error_screenshot(driver, stage: str, context: str, output_dir="result_output/errors", *, once=False):
    """Сохраняет снимок вкладки при ошибке или повторно использует имеющийся."""
    if driver is None:
        return None

    safe_context = re.sub(r"[^\w.-]+", "_", context, flags=re.UNICODE).strip("_.") or "unknown"
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    screenshot_path = Path(output_dir) / f"{timestamp}_{stage}_{safe_context}.png"
    temporary = screenshot_path.with_suffix(".png.tmp")
    try:
        if once:
            existing = next((path for path in screenshot_path.parent.glob(f"*_{stage}_{safe_context}.png")
                             if path.is_file()), None)
            if existing is not None:
                return str(existing)
        screenshot_path.parent.mkdir(parents=True, exist_ok=True)
        png = driver.get_screenshot_as_png()
        if png:
            try:
                temporary.write_bytes(png)
                temporary.replace(screenshot_path)
            finally:
                temporary.unlink(missing_ok=True)
            logger.info("Снимок браузера при ошибке: %s", screenshot_path)
            return str(screenshot_path)
        logger.warning("Браузер не сохранил снимок: %s", screenshot_path)
    except Exception as exc:
        logger.warning("Не удалось сохранить снимок браузера: %s", reason(exc))
    return None
