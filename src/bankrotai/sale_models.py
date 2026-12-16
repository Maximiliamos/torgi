"""Shared declarative registry and evidence tables."""
from __future__ import annotations
from datetime import datetime, timezone
from sqlalchemy import JSON, Index, MetaData, String, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# Recommended naming convention for SQLite to ensure all constraints have names
# https://alembic.sqlalchemy.org/en/latest/batch.html#conntrol-of-naming-conventions
naming_convention = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=naming_convention)
    pass


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class SalePage(Base):
    __tablename__ = "sale_pages"
    __table_args__ = (UniqueConstraint("run_id", "source", "ordinal", name="uq_sale_page"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[str] = mapped_column(String(100))
    source: Mapped[str] = mapped_column(String(50))
    ordinal: Mapped[int]
    observed_at: Mapped[datetime] = mapped_column(default=utc_now)
    evidence: Mapped[dict] = mapped_column(JSON)


class SaleObjectWork(Base):
    __tablename__ = "sale_object_work"
    __table_args__ = (UniqueConstraint("source", "external_id", name="uq_sale_object_work"),
                      Index("ix_sale_work_queue", "state", "updated_at"))
    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(String(50))
    external_id: Mapped[str] = mapped_column(String(100))
    version: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(30))
    updated_at: Mapped[datetime] = mapped_column(default=utc_now)
    facts: Mapped[dict] = mapped_column(JSON)
    resolution: Mapped[dict] = mapped_column(JSON, default=dict)
