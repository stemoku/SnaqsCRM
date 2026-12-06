"""Локальные сценарии для штатного воркера. Сетевых запросов не делают."""

import json
import os
import sys
from pathlib import Path
from time import sleep

from sqlalchemy import select

from catalog import bars, engine, upsert_rows
from fixtures import PARSED_CARDS, VERIFY_RESULTS, source_name
from parser_jobs import checks


def pause(message):
    print(message, flush=True)
    sleep(float(os.environ.get("SNAQS_DEV_STEP_DELAY", "6")))


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def collect_links():
    for station, cards in PARSED_CARDS.items():
        pause(f"{station} | собираю тестовые ссылки")
        write_json(Path("links/bar") / source_name(station), {"1": [card["ypage"] for card in cards]})
        print(f"{station} | ссылок сохранено: {len(cards)}")


def collect_cards():
    for station, cards in PARSED_CARDS.items():
        source = source_name(station)
        link_file = Path("links/bar") / source
        links = json.loads(link_file.read_text(encoding="utf-8"))["1"]
        by_url = {card["ypage"]: card for card in cards}
        outputs = []
        for url in links:
            card = by_url[url]
            pause(f"{station} | читаю {card['name']}")
            upsert_rows(source, station, [card], schema_ready=True)
            outputs.append(card)
            write_json(Path("result_output") / source, outputs)
            print(f"{station} | загружено в каталог: {card['name']}")


def verify_cards(job_id):
    with engine.connect() as db:
        records = db.execute(select(bars.c.id, bars.c.name, bars.c.ypage)
                             .where(~bars.c.is_deleted).order_by(bars.c.id)).all()
    for bar in records:
        pause(f"Проверяю {bar.name}")
        result, reason = VERIFY_RESULTS.get(bar.ypage, ("unknown", "Демо: нет тестового результата"))
        with engine.begin() as db:
            db.execute(checks.insert().values(job_id=job_id, bar_id=bar.id, result=result, reason=reason, url=bar.ypage))
        print(f"{bar.name} | {reason}")


if __name__ == "__main__":
    entrypoint = Path(sys.argv[0]).stem
    if entrypoint == "link_parser":
        collect_links()
    elif entrypoint == "info_parser":
        collect_cards()
    elif entrypoint == "verify_bars":
        verify_cards(int(sys.argv[1]))
    else:
        raise SystemExit(f"Неизвестный сценарий dev воркера: {entrypoint}")
