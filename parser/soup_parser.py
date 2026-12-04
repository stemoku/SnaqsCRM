from bs4 import BeautifulSoup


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
