import re


RATING_NUMBER = r"[0-9]{1,3}(?:[\s,][0-9]{3})+|[0-9]+"
RATING_LABEL = re.compile(rf"({RATING_NUMBER})\s*(?:оценка|оценки|оценок|ratings?)", re.IGNORECASE)


class SoupContentParser(object):

    def get_name(self, soup_content):
        try:
            for data in soup_content.find_all("h1", {"class": "orgpage-header-view__header"}):
                name = data.getText()
            return name
        except Exception:
            return ""

    def get_phone(self, soup_content):
        try:
            phones = []
            for data in soup_content.find_all("div", {"class": "card-phones-view__number"}):
                phone = data.getText().replace('Показать телефон', '')
                phones.append(phone)
            return phones
        except Exception:
            return []

    def get_social(self, soup_content):
        try:
            socials = []
            for data in soup_content.find_all("a", {"class": "button _view_secondary-gray _ui _size_medium _link"}):
                social = data['href']
                socials.append(social)
            return socials
        except Exception:
            return []

    def get_address(self, soup_content):
        try:
            for data in soup_content.find_all("a", {"class": "business-contacts-view__address-link"}):
                address = data.getText()
            return address
        except Exception:
            return ""

    def get_website(self, soup_content):
        try:
            for data in soup_content.find_all("span", {"class": "business-urls-view__text"}):
                website = data.getText()
            return website
        except Exception:
            return ""

    def get_opening_hours(self, soup_content):
        opening_hours = []
        try:
            for data in soup_content.find_all("meta", {"itemprop": "openingHours"}):
                opening_hours.append(data.get('content'))
            return opening_hours
        except Exception:
            return ""

    def get_categories(self, soup_content):
        try:
            categories = []
            container = soup_content.find("div", {"class": "orgpage-categories-info-view"})
            if not container:
                return []
            for span in container.find_all("span", {"class": "button__text"}):
                text = span.get_text(strip=True)
                categories.append(text)
            return categories
        except Exception:
            return []

    def get_rating(self, soup_content):
        rating = ""
        try:
            for data in soup_content.find_all("span", {"class": "business-summary-rating-badge-view__rating-text"}):
                rating += data.getText()
            return rating
        except Exception:
            return ""

    def get_rating_count(self, soup_content):
        """Читает количество оценок организации из разметки или подписи рейтинга."""
        for element in soup_content.select('[itemprop="ratingCount"]'):
            value = element.get("content") or element.get_text(" ", strip=True)
            if re.fullmatch(RATING_NUMBER, value.strip()):
                return int(re.sub(r"[\s,]", "", value))

        labels = [element.get_text(" ", strip=True) for element in soup_content.select(
            ".business-rating-amount-view, .business-rating-with-text-view__count, "
            ".business-summary-rating-badge-view__rating-count"
        )]
        for element in soup_content.select(".business-summary-rating-badge-view, .orgpage-header-view"):
            labels.extend(element.stripped_strings)
        for label in labels:
            match = RATING_LABEL.fullmatch(label)
            if match:
                return int(re.sub(r"[\s,]", "", match[1]))
        return None
