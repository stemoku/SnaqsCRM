"""Единый формат журнала парсеров с временем UTC."""
import logging
import time

logger = logging.getLogger("snaqs.parser")
if not logger.handlers:
    handler = logging.StreamHandler()
    formatter = logging.Formatter("%(asctime)sZ %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S")
    formatter.converter = time.gmtime
    handler.setFormatter(formatter)
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False


def reason(error):
    """Возвращает тип ошибки Selenium и сообщение без стека драйвера."""
    message = str(getattr(error, "msg", None) or error).split("Stacktrace:", 1)[0].strip()
    message = message.removeprefix("Message:").strip()
    return f"{type(error).__name__}: {message}" if message else type(error).__name__
