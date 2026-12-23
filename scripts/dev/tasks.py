"""Локальные сценарии для штатного воркера. Сетевых запросов не делают."""

import os
import sys
from pathlib import Path
from time import sleep

from catalog import engine
from fixtures import PARSED_CARDS, VERIFIED_CARDS, VERIFY_RESULTS, source_name
from parser_jobs import save_verification_result, verification_bars
from parser_storage import JobStorage


def pause(message):
    print(message, flush=True)
    sleep(float(os.environ.get("SNAQS_DEV_STEP_DELAY", "6")))


def collect_links(storage):
    completed = storage.linked_stations()
    for station, cards in PARSED_CARDS.items():
        if station in completed:
            print(f"{station} | ссылки уже сохранены")
            continue
        pause(f"{station} | собираю тестовые ссылки")
        storage.save_links(station, [card["ypage"] for card in cards])
        print(f"{station} | ссылок сохранено: {len(cards)}")


def collect_cards(storage, *, retry_unprocessed=False):
    for station, links in storage.input_links(retry=retry_unprocessed).items():
        source = source_name(station)
        by_url = {card["ypage"]: card for card in PARSED_CARDS.get(station, [])}
        outputs, start_at = storage.station_state(station, links, retry=retry_unprocessed)
        saved = {card['ypage'] for card in outputs}
        for position, url in enumerate(links[start_at:], start_at + 1):
            if url not in by_url and retry_unprocessed:
                print(f"{station} | для ссылки нет тестовой карточки: {url}")
                continue
            card = by_url[url]
            if url in saved:
                storage.finish_card(station, url, position, retry=retry_unprocessed)
                print(f"{station} | карточка уже сохранена: {card['name']}")
            else:
                pause(f"{station} | читаю {card['name']}")
                storage.finish_card(station, url, position, card=card, source=source, retry=retry_unprocessed)
                saved.add(url)
                print(f"{station} | загружено в каталог: {card['name']}")


def verify_cards(storage):
    with engine.connect() as db:
        records = verification_bars(db, storage.job_id)
    for bar in records:
        pause(f"Проверяю {bar.name}")
        result, reason = VERIFY_RESULTS.get(bar.ypage, ("unknown", "Демо: нет тестового результата"))
        with storage.write() as db:
            reason = save_verification_result(db, storage.job_id, bar.id, bar.ypage, result, reason,
                                              details=VERIFIED_CARDS.get(bar.ypage))
        print(f"{bar.name} | {reason}")


if __name__ == "__main__":
    storage = JobStorage.from_environment()
    entrypoint = Path(sys.argv[0]).stem
    if entrypoint == "link_parser":
        collect_links(storage)
    elif entrypoint == "info_parser":
        collect_cards(storage, retry_unprocessed="--retry-unprocessed" in sys.argv[1:])
    elif entrypoint == "verify_bars":
        verify_cards(storage)
    else:
        raise SystemExit(f"Неизвестный сценарий dev воркера: {entrypoint}")
