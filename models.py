"""Модели запросов API Snaqs."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StringConstraints, field_validator


ImportText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
TrimmedText = Annotated[str, StringConstraints(strip_whitespace=True)]


class ParserRequest(BaseModel):
    kind: Literal["link", "info", "verify"]
    link_job_id: int | None = None


class BarImport(BaseModel):
    """Карточка бара из JSON-выгрузки."""
    model_config = ConfigDict(extra="forbid")

    source_id: StrictInt | ImportText = Field(alias="ID")
    name: TrimmedText | None = None
    address: TrimmedText | None = None
    website: TrimmedText | None = None
    ypage: TrimmedText | None = None
    rating: float | None = Field(default=None, ge=0, le=5)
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
