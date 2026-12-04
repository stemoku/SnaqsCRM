"""Shared Chrome setup for local and containerized runs."""

import os
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

from .progress import logger, reason

from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service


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
    user_agent = driver.execute_script("return navigator.userAgent")
    if "HeadlessChrome/" in user_agent:
        driver.execute_cdp_cmd(
            "Network.setUserAgentOverride",
            {"userAgent": user_agent.replace("HeadlessChrome/", "Chrome/")},
        )
    return driver


def save_error_screenshot(driver, stage: str, context: str, output_dir="result_output/errors"):
    """Save the current browser viewport for an unexpected parser error."""
    if driver is None:
        return None

    safe_context = re.sub(r"[^\w.-]+", "_", context, flags=re.UNICODE).strip("_.") or "unknown"
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    screenshot_path = Path(output_dir) / f"{timestamp}_{stage}_{safe_context}.png"
    try:
        screenshot_path.parent.mkdir(parents=True, exist_ok=True)
        if driver.save_screenshot(str(screenshot_path)):
            logger.info("Снимок браузера при ошибке: %s", screenshot_path)
            return str(screenshot_path)
        logger.warning("Браузер не сохранил снимок: %s", screenshot_path)
    except Exception as exc:
        logger.warning("Не удалось сохранить снимок браузера: %s", reason(exc))
    return None
