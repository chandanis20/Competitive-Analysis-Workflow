from __future__ import annotations

import json
import uuid as uuid_mod

from datetime import datetime

from sqlalchemy.orm import Session, joinedload

from app.modules.analysis.analysis_model import Analysis, AnalysisReport


def _to_uuid(val) -> uuid_mod.UUID:
    if isinstance(val, uuid_mod.UUID):
        return val
    return uuid_mod.UUID(str(val))


def create_analysis(
    db: Session,
    customer_id,
    company_name: str,
    company_website: str | None,
    competitor_1_name: str,
    competitor_1_website: str | None,
    competitor_2_name: str,
    competitor_2_website: str | None,
    recipient_email: str,
    analysis_priorities: list[str] | None = None,
) -> Analysis:
    priorities_json = json.dumps(analysis_priorities) if analysis_priorities else None
    analysis = Analysis(
        customer_id=_to_uuid(customer_id),
        company_name=company_name,
        company_website=company_website,
        competitor_1_name=competitor_1_name,
        competitor_1_website=competitor_1_website,
        competitor_2_name=competitor_2_name,
        competitor_2_website=competitor_2_website,
        recipient_email=recipient_email,
        analysis_priorities=priorities_json,
        status="queued",
    )
    db.add(analysis)
    db.flush()
    return analysis


def find_analyses_by_customer(db: Session, customer_id) -> list[Analysis]:
    return (
        db.query(Analysis)
        .options(joinedload(Analysis.report))
        .filter(Analysis.customer_id == _to_uuid(customer_id))
        .order_by(Analysis.created_at.desc())
        .all()
    )


def find_analysis_by_id(db: Session, analysis_id, customer_id) -> Analysis | None:
    return (
        db.query(Analysis)
        .options(joinedload(Analysis.report))
        .filter(
            Analysis.id == _to_uuid(analysis_id),
            Analysis.customer_id == _to_uuid(customer_id),
        )
        .first()
    )


def update_analysis_status(
    db: Session,
    analysis_id,
    status: str,
    error_message: str | None = None,
    n8n_execution_id: str | None = None,
) -> None:
    analysis = db.query(Analysis).filter(Analysis.id == _to_uuid(analysis_id)).first()
    if analysis:
        analysis.status = status
        analysis.error_message = error_message
        if n8n_execution_id is not None:
            analysis.n8n_execution_id = n8n_execution_id
        db.flush()


def set_execution_id(db: Session, analysis_id, n8n_execution_id: str | None) -> None:
    analysis = db.query(Analysis).filter(Analysis.id == _to_uuid(analysis_id)).first()
    if analysis and n8n_execution_id is not None:
        analysis.n8n_execution_id = n8n_execution_id
        db.flush()


def find_analysis_by_id_unscoped(db: Session, analysis_id) -> Analysis | None:
    return (
        db.query(Analysis)
        .options(joinedload(Analysis.report))
        .filter(Analysis.id == _to_uuid(analysis_id))
        .first()
    )


def create_report(
    db: Session,
    analysis_id,
    report_json: str,
    report_html: str | None = None,
    sources: str | None = None,
) -> AnalysisReport:
    report = AnalysisReport(
        analysis_id=_to_uuid(analysis_id),
        report_json=report_json,
        report_html=report_html,
        sources=sources,
    )
    db.add(report)
    db.flush()
    return report


def find_report_by_analysis(db: Session, analysis_id) -> AnalysisReport | None:
    return (
        db.query(AnalysisReport)
        .filter(AnalysisReport.analysis_id == _to_uuid(analysis_id))
        .first()
    )


def find_stale_running(db: Session, cutoff: datetime) -> list[Analysis]:
    if db.bind is not None and db.bind.dialect.name == "sqlite" and cutoff.tzinfo is not None:
        cutoff = cutoff.replace(tzinfo=None)
    return (
        db.query(Analysis)
        .filter(Analysis.status == "running", Analysis.updated_at < cutoff)
        .all()
    )


def update_email_status(
    db: Session,
    report_id,
    email_status: str,
    email_error: str | None = None,
) -> AnalysisReport | None:
    """Delivery state lives on the report, independent of analysis status.

    A failed send does not un-complete an analysis: the report is still valid.
    """
    report = (
        db.query(AnalysisReport)
        .filter(AnalysisReport.id == _to_uuid(report_id))
        .first()
    )
    if report:
        report.email_status = email_status
        report.email_error = email_error
        db.flush()
    return report
