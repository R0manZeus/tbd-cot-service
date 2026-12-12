"""Table owned exclusively by this service (monolith: Supabase table `cot_data`)."""

from datetime import date, datetime

from sqlalchemy import BigInteger, Date, DateTime, Float, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class COTDataRecord(Base):
    __tablename__ = "cot_data"
    __table_args__ = (
        UniqueConstraint("currency", "report_date", name="uq_cot_currency_report_date"),
        Index("ix_cot_currency_report_date", "currency", "report_date"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    currency: Mapped[str] = mapped_column(String(3))
    long_contracts: Mapped[int] = mapped_column(BigInteger)
    short_contracts: Mapped[int] = mapped_column(BigInteger)
    net_position: Mapped[int] = mapped_column(BigInteger)
    net_change: Mapped[int] = mapped_column(BigInteger)
    cot_score: Mapped[float] = mapped_column(Float)
    sentiment: Mapped[str] = mapped_column(String(20))
    report_date: Mapped[date] = mapped_column(Date)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # NULL until cot.positioning.updated for this row was accepted by the broker (at-least-once).
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
