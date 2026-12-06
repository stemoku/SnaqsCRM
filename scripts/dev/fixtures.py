"""Вымышленные карточки для локального стенда."""


def card(org_id, name, address, coordinates, rating, rating_count, categories):
    return {
        "ID": f"yandex:{org_id}",
        "name": name,
        "address": address,
        "website": None,
        "ypage": f"https://yandex.ru/maps/org/{org_id}/?ll={coordinates}",
        "rating": rating,
        "rating_count": rating_count,
        "categories": categories,
        "phone": [],
        "social": [],
        "opening_hours": {"fri": "17:00–01:00", "sat": "17:00–01:00"},
    }


SHARED = card(990000000001, "Демо Маяк", "Москва, Таганская площадь, 1", "37.6538,55.7424", 4.7, 1275, ["Бар"])
PUB = card(990000000002, "Демо Медь", "Москва, Верхняя Радищевская улица, 3", "37.6498,55.7431", 4.3, 84, ["Паб"])
CLUB = card(990000000003, "Демо Полночь", "Москва, Марксистская улица, 5", "37.6582,55.7399", 4.5, None, ["Бар"])
NEW = card(990000000004, "Демо Смена", "Москва, Таганская улица, 7", "37.6613,55.7410", 4.8, 12, ["Бар"])

INITIAL_CARDS = {"Таганская": [SHARED, PUB], "Марксистская": [CLUB]}
PARSED_CARDS = {"Таганская": [SHARED, PUB], "Марксистская": [SHARED, CLUB, NEW]}

VERIFY_RESULTS = {
    SHARED["ypage"]: ("found", "Демо: карточка доступна"),
    PUB["ypage"]: ("candidate", "Демо: заведение предположительно закрыто"),
    CLUB["ypage"]: ("unknown", "Демо: карточка не распознана"),
    NEW["ypage"]: ("found", "Демо: карточка доступна"),
}
VERIFIED_CARDS = {
    SHARED["ypage"]: {**SHARED, "rating": 4.9, "rating_count": 1280},
    NEW["ypage"]: NEW,
}


def source_name(station):
    return f"Москва Метро {station} Бар.json"
