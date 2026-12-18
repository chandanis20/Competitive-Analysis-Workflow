from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    Column, DateTime, ForeignKey, Index, String, Text, Uuid,
)
from sqlalchemy.orm import relationship

from app.helper.database import Base


def _utcnow():
    return datetime.now(timezone.utc)


class Analysis(Base):
    __tablename__ = "analyses"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    customer_id = Column(Uuid, ForeignKey("customers.id", ondelete="CASCADE"), nullable=False, index=True)
    company_name = Column(String(255), nullable=False)
    company_website = Column(String(500), nullable=True)
    competitor_1_name = Column(String(255), nullable=False)
    competitor_1_website = Column(String(500), nullable=True)
    competitor_2_name = Column(String(255), nullable=False)
    competitor_2_website = Column(String(500), nullable=True)
    recipient_email = Column(String(320), nullable=False)
    analysis_priorities = Column(Text, nullable=True)
    status = Column(String(20), nullable=False, default="queued")
    n8n_execution_id = Column(String(100), nullable=True)
    error_message = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow)

    customer = relationship("Customer", backref="analyses")
    report = relationship("AnalysisReport", back_populates="analysis", uselist=False, cascade="all, delete-orphan")


class AnalysisReport(Base):
    __tablename__ = "analysis_reports"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    analysis_id = Column(Uuid, ForeignKey("analyses.id", ondelete="CASCADE"), unique=True, nullable=False)
    report_json = Column(Text, nullable=False)
    report_html = Column(Text, nullable=True)
    sources = Column(Text, nullable=True)
    email_status = Column(String(20), nullable=False, default="not_sent")
    email_error = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow)

    analysis = relationship("Analysis", back_populates="report")
