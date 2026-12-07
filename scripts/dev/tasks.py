"""Локальные сценарии для штатного воркера. Сетевых запросов не делают."""

import json
import os
import sys
from pathlib import Path
from time import sleep

from catalog import engine, upsert_rows
from fixtures import PARSED_CARDS, VERIFIED_CARDS, VERIFY_RESULTS, source_name
from parser_jobs import save_verification_result, verification_bars
from utils.checkpoints import links_by_station, read_links, read_unprocessed, write_json


def pause(message):
    print(message, flush=True)
    sleep(float(os.environ.get("SNAQS_DEV_STEP_DELAY", "6")))


def collect_links():
    for station, cards in PARSED_CARDS.items():
        output = Path("links/bar") / source_name(station)
        try:
            read_links(output)
        except (FileNotFoundError, ValueError):
            pass
        else:
            print(f"{station} | ссылки уже сохранены")
            continue
        pause(f"{station} | собираю тестовые ссылки")
        write_json(output, {"1": [card["ypage"] for card in cards]})
        print(f"{station} | ссылок сохранено: {len(cards)}")


def collect_cards(*, retry_unprocessed=False):
    failure_path = Path("result_output/unprocessed.json")
    failures = read_unprocessed(failure_path) if retry_unprocessed else []
    by_station = links_by_station(failures)
    for station in by_station if retry_unprocessed else PARSED_CARDS:
        source = source_name(station)
        links = by_station[station] if retry_unprocessed else read_links(Path("links/bar") / source)
        by_url = {card["ypage"]: card for card in PARSED_CARDS.get(station, [])}
        output = Path("result_output") / source
        outputs = json.loads(output.read_text(encoding="utf-8")) if output.is_file() else []
        saved = {card['ypage'] for card in outputs}
        for url in links:
            if url not in by_url and retry_unprocessed:
                print(f"{station} | для ссылки нет тестовой карточки: {url}")
                continue
            card = by_url[url]
            if url in saved:
                print(f"{station} | карточка уже сохранена: {card['name']}")
            else:
                pause(f"{station} | читаю {card['name']}")
                upsert_rows(source, station, [card], schema_ready=True)
                outputs.append(card)
                saved.add(url)
                write_json(output, outputs)
                print(f"{station} | загружено в каталог: {card['name']}")
            if retry_unprocessed:
                failures = [item for item in failures if (item["station"], item["link"]) != (station, url)]
                write_json(failure_path, {"unprocessed": failures})


def verify_cards(job_id):
    with engine.connect() as db:
        records = verification_bars(db, job_id)
    for bar in records:
        pause(f"Проверяю {bar.name}")
        result, reason = VERIFY_RESULTS.get(bar.ypage, ("unknown", "Демо: нет тестового результата"))
        with engine.begin() as db:
            reason = save_verification_result(db, job_id, bar.id, bar.ypage, result, reason,
                                              details=VERIFIED_CARDS.get(bar.ypage))
        print(f"{bar.name} | {reason}")


if __name__ == "__main__":
    entrypoint = Path(sys.argv[0]).stem
    if entrypoint == "link_parser":
        collect_links()
    elif entrypoint == "info_parser":
        collect_cards(retry_unprocessed="--retry-unprocessed" in sys.argv[1:])
    elif entrypoint == "verify_bars":
        verify_cards(int(sys.argv[1]))
    else:
        raise SystemExit(f"Неизвестный сценарий dev воркера: {entrypoint}")
