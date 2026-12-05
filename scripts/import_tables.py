"""Пакетный импорт выгрузок московских станций для локального тестирования."""

import argparse
import re
from pathlib import Path

from catalog import import_file


def station_name(path):
    """Извлекает станцию из имени файла с необязательным суффиксом «Бар»."""
    match = re.fullmatch(r"Москва\s+Метро\s+(.+?)(?:\s+Бар)?", path.stem.strip(), re.I)
    return match[1].strip() if match else None


def main():
    """Обрабатывает файлы по порядку и сообщает об ошибках по каждому источнику."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    directory = parser.parse_args().directory
    if not directory.is_dir():
        parser.error(f"Каталог не найден: {directory}")
    files = sorted(p for p in directory.iterdir()
                   if p.is_file() and p.suffix.lower() in (".csv", ".json") and station_name(p))
    if not files:
        parser.error("Не найдены файлы CSV или JSON «Москва Метро <станция>»")
    errors = imported = skipped = 0
    for path in files:
        try:
            count, empty = import_file(path, station_name(path))
        except Exception as exc:
            errors += 1
            print(f"{path.name}: ошибка: {exc}")
        else:
            imported += count
            skipped += empty
            print(f"{path.name}: строк {count}, без названия {empty}")
    print(f"Файлов: {len(files)}, ошибок: {errors}, строк импортировано: {imported}, без названия: {skipped}")
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
