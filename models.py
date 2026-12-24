"""Модели запросов API Snaqs."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StringConstraints, field_validator, model_validator

from catalog import MAX_RATING_COUNT


ImportText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
TrimmedText = Annotated[str, StringConstraints(strip_whitespace=True)]
ParserKind = Literal["link", "info", "verify"]


class ParserRequest(BaseModel):
    kind: ParserKind
    link_job_id: int | None = None


class CheckDecision(BaseModel):
    decision: Literal["confirmed", "rejected"]


class RecheckRequest(BaseModel):
    bar_ids: list[Annotated[StrictInt, Field(gt=0)]] = Field(min_length=1)


class ParserSchedule(BaseModel):
    """Настройки автоматического запуска для одного типа задач."""
    enabled: bool
    frequency: Literal["weekly", "monthly"]
    day: int = Field(ge=1, le=31)
    time: str = Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")

    @model_validator(mode="after")
    def check_weekday(self):
        if self.frequency == "weekly" and self.day > 7:
            raise ValueError("День недели должен быть от 1 до 7")
        return self


class BarImport(BaseModel):
    """Карточка бара из JSON-выгрузки."""
    model_config = ConfigDict(extra="forbid")

    source_id: StrictInt | ImportText = Field(alias="ID")
    name: TrimmedText | None = None
    address: TrimmedText | None = None
    website: TrimmedText | None = None
    ypage: TrimmedText | None = None
    rating: float | None = Field(default=None, ge=0, le=5)
    rating_count: StrictInt | None = Field(default=None, ge=0, le=MAX_RATING_COUNT)
    phone: list[TrimmedText] | None = None
    social: list[TrimmedText] | None = None
    opening_hours: dict[str, str] | None = None
    categories: list[TrimmedText] | None = None

    @field_validator("phone", "social", "opening_hours", "categories", mode="before")
    @classmethod
    def ignore_blank_text(cls, value):
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("phone", "social", "categories")
    @classmethod
    def remove_blank_items(cls, values):
        return [value for value in values if value] if values is not None else None

    @field_validator("rating", mode="before")
    @classmethod
    def normalize_rating(cls, value):
        """Принимает числовой рейтинг и строку рейтинга из парсера."""
        if isinstance(value, str):
            return value.strip().replace(",", ".") or None
        if isinstance(value, bool):
            raise ValueError("Рейтинг должен быть числом")
        return value


class StatusChange(BaseModel):
    """Новый статус заведения для запроса PATCH."""
    status: str


class NoteChange(BaseModel):
    """Пустой текст очищает пометку бара."""
    note: str = Field(max_length=2000)


class BulkBarChange(BaseModel):
    """Один набор изменений для всех выбранных заведений."""
    model_config = ConfigDict(extra="forbid")
    ids: list[Annotated[StrictInt, Field(gt=0)]] = Field(min_length=1)
    status: str | None = None
    note: str | None = Field(default=None, max_length=2000)
    delete: StrictBool = False

    @model_validator(mode="after")
    def require_change(self) -> "BulkBarChange":
        if self.status is None and self.note is None and not self.delete:
            raise ValueError("Выберите хотя бы одно изменение")
        return self
