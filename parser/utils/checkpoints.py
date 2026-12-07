"""Атомарная запись результатов и позиции парсера на диске."""

import json


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def read_links(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    links = data.get("1") if isinstance(data, dict) else None
    if not isinstance(links, list) or any(not isinstance(url, str) or not url.strip() for url in links):
        raise ValueError(f"Некорректный список ссылок: {path}")
    return links


def read_unprocessed(path):
    """Читает уникальные неудачные пары «станция, ссылка» из результата сбора."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    records = data.get("unprocessed") if isinstance(data, dict) else None
    if not isinstance(records, list):
        raise ValueError(f"Некорректный список проблемных ссылок: {path}")
    unique = {}
    for record in records:
        station = record.get("station") if isinstance(record, dict) else None
        link = record.get("link") if isinstance(record, dict) else None
        if (not isinstance(station, str) or not station.strip() or any(c in station for c in ("/", "\\", "\0"))
                or not isinstance(link, str) or not link.strip()):
            raise ValueError(f"Некорректная запись о проблемной ссылке: {path}")
        unique[station, link] = record
    return list(unique.values())


def links_by_station(records):
    grouped = {}
    for record in records:
        grouped.setdefault(record["station"], []).append(record["link"])
    return grouped


def progress_path(result_path):
    return result_path.parent / ".progress" / result_path.name


def resume_position(result_path, links):
    try:
        state = json.loads(progress_path(result_path).read_text(encoding="utf-8"))
        position = state["position"]
        if type(position) is int and 1 <= position <= len(links) and links[position - 1] == state["link"]:
            return position
    except (FileNotFoundError, ValueError, TypeError, KeyError):
        pass
    return 0
