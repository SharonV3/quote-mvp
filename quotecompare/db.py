import os
from datetime import datetime, timezone

from sqlalchemy import JSON, ForeignKey, create_engine
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker

URL = os.getenv("DATABASE_URL", "postgresql+psycopg://quotes:quotes@localhost:5432/quotes")
engine = create_engine(URL, pool_pre_ping=True)
Session = sessionmaker(engine)
Json = JSON().with_variant(JSONB, "postgresql")


class Base(DeclarativeBase):
    pass


class Comparison(Base):
    __tablename__ = "comparisons"
    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str]
    config: Mapped[dict] = mapped_column(Json)  # base, required, weights, gates, rates
    quotations: Mapped[list["Quotation"]] = relationship(cascade="all, delete-orphan", order_by="Quotation.id")
    reports: Mapped[list["Report"]] = relationship(cascade="all, delete-orphan", order_by="Report.id")


class Quotation(Base):
    __tablename__ = "quotations"
    id: Mapped[int] = mapped_column(primary_key=True)
    comparison_id: Mapped[int] = mapped_column(ForeignKey("comparisons.id"))
    data: Mapped[dict] = mapped_column(Json)  # label, facts, lines, evidence, overrides, flags


class Report(Base):
    __tablename__ = "reports"
    id: Mapped[int] = mapped_column(primary_key=True)
    comparison_id: Mapped[int] = mapped_column(ForeignKey("comparisons.id"))
    body: Mapped[str]
    table: Mapped[dict] = mapped_column(Json)
    stale: Mapped[bool] = mapped_column(default=False)
    approval: Mapped[str | None]


class AuditEvent(Base):
    __tablename__ = "audit_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(default=lambda: datetime.now(timezone.utc))
    comparison_id: Mapped[int]  # no foreign key: audit survives deletion
    action: Mapped[str]
