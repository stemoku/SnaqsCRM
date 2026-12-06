def into_json(org_id, name, address, website, opening_hours, ypage,
              rating, phone, social, categories, *, rating_count=None):
    """Формирует карточку для записи в каталог или выгрузки в JSON."""
    return {
        "ID": org_id,
        "name": name,
        "address": address,
        "website": website,
        "opening_hours": normalize_opening_hours(opening_hours),
        "ypage": ypage,
        "rating": rating,
        "rating_count": rating_count,
        "phone": phone,
        "social": social,
        "categories": categories,
    }


def normalize_opening_hours(opening_hours):
    """Сохраняет пустое расписание, если карта не показала часы работы."""
    days = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
    weekdays = {day[:2]: day for day in days}
    observed = {}
    for value in opening_hours or ():
        parts = (value or "").split(maxsplit=1)
        if len(parts) == 2 and parts[0][:2].lower() in weekdays:
            observed[weekdays[parts[0][:2].lower()]] = parts[1].strip()
    return {day: observed.get(day, "выходной") for day in days} if observed else {}


def read_card(parser, soup, org_id, ypage):
    """Читает общие поля для сбора карточек и актуализации."""
    return into_json(
        org_id, parser.get_name(soup), parser.get_address(soup), parser.get_website(soup),
        parser.get_opening_hours(soup), ypage, parser.get_rating(soup), parser.get_phone(soup),
        parser.get_social(soup), parser.get_categories(soup), rating_count=parser.get_rating_count(soup),
    )
