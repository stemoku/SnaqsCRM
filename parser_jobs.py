"""Очередь задач парсинга для основного сервиса и воркера."""
from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, Table, func
from catalog import metadata

jobs = Table("parser_jobs", metadata,
             Column("id", Integer, primary_key=True),
             Column("kind", String, nullable=False),
             Column("link_job_id", ForeignKey("parser_jobs.id")),
             Column("status", String, nullable=False, server_default="queued"),
             Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
             Column("error", String))


checks = Table("venue_checks", metadata,
               Column("job_id", ForeignKey("parser_jobs.id"), primary_key=True),
               Column("bar_id", ForeignKey("venues.id"), primary_key=True),
               Column("result", String, nullable=False),
               Column("reason", String, nullable=False),
               Column("url", String))
