from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from app.config.config import get_settings
from app.helper.database import get_session_factory
from app.middleware.exceptions import AppError
from app.modules.analysis import analysis_repository as repo
from app.modules.analysis.analysis_model import Analysis
from app.modules.analysis.analysis_n8n import N8nUnavailable, build_trigger_payload, trigger_workflow
from app.modules.analysis.analysis_report_html import (
    render_report_document,
    render_report_html,
)
from app.modules.analysis.analysis_report_pdf import (
    ReportRenderError,
    render_report_pdf,
)
from app.modules.analysis.analysis_signature import verify, verify_token

logger = logging.getLogger(__name__)

_ALLOWED = {
    # "completed" is reachable from "queued" because a fast callback can outrun the
    # background task's "running" write; perform_trigger must not then clobber it.
    "queued":    {"running", "completed", "failed"},
    "running":   {"completed", "failed"},
    "completed": set(),
    "failed":    {"queued"},
}

REQUIRED_REPORT_SECTIONS = (
    "executive_summary",
    "company_overview",
    "competitor_analysis",
    "market_positioning",
    "key_differentiators",
    "strengths_weaknesses",
    "opportunities_threats",
    "recommendations",
)


def _validate_report(report_json: dict) -> str | None:
    """Return a short reason the report is unusable, or None if it is fine.

    Phase 3 only logged missing sections; a report that fails these checks now
    fails the analysis rather than being stored as a false success.
    """
    missing = [s for s in REQUIRED_REPORT_SECTIONS if not str(report_json.get(s, "")).strip()]
    if missing:
        return f"missing or empty sections: {', '.join(sorted(missing))}"

    comparison = report_json.get("comparison")
    if not isinstance(comparison, list) or len(comparison) != 3:
        got = len(comparison) if isinstance(comparison, list) else "none"
        return f"comparison must hold 3 entries, got {got}"

    for i, entry in enumerate(comparison):
        if not isinstance(entry, dict):
            return f"comparison entry {i} is not an object"
        if not str(entry.get("name", "")).strip():
            return f"comparison entry {i} has no name"
        for field in ("profile", "target_customer", "pricing", "positioning", "go_to_market"):
            claim = entry.get(field)
            if not isinstance(claim, dict) or "support" not in claim:
                return f"comparison entry {i} field '{field}' is not a supported claim"

    roles = [e.get("role") for e in comparison]
    if roles.count("customer") != 1:
        return "comparison must name exactly one entry as the customer"

    return None


def read_priorities(analysis: Analysis) -> list[str]:
    """The stored focus list as a plain list.

    NULL, an empty string and a malformed value all mean "no preference": the
    column is advisory, so a bad read must never fail a request or a run.
    """
    raw = getattr(analysis, "analysis_priorities", None)
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return []
    return [str(p) for p in parsed] if isinstance(parsed, list) else []


def _to_response(analysis: Analysis) -> dict:
    report_summary = None
    if analysis.report:
        report_summary = {
            "id": str(analysis.report.id),
            "email_status": analysis.report.email_status,
            "created_at": analysis.report.created_at,
        }
    return {
        "id": str(analysis.id),
        "company_name": analysis.company_name,
        "company_website": analysis.company_website,
        "competitor_1_name": analysis.competitor_1_name,
        "competitor_1_website": analysis.competitor_1_website,
        "competitor_2_name": analysis.competitor_2_name,
        "competitor_2_website": analysis.competitor_2_website,
        "recipient_email": analysis.recipient_email,
        "analysis_priorities": read_priorities(analysis),
        "status": analysis.status,
        "n8n_execution_id": analysis.n8n_execution_id,
        "error_message": analysis.error_message,
        "report": report_summary,
        "created_at": analysis.created_at,
    }


def _can_transition(current: str, target: str) -> bool:
    return target in _ALLOWED.get(current, set())


def create_analysis(db: Session, customer_id, body) -> tuple[dict, Analysis]:
    analysis = repo.create_analysis(
        db,
        customer_id=customer_id,
        company_name=body.company_name,
        company_website=body.company_website,
        competitor_1_name=body.competitor_1_name,
        competitor_1_website=body.competitor_1_website,
        competitor_2_name=body.competitor_2_name,
        competitor_2_website=body.competitor_2_website,
        recipient_email=str(body.recipient_email),
        analysis_priorities=body.analysis_priorities,
    )
    db.commit()
    logger.info("Analysis created id=%s customer_id=%s", analysis.id, customer_id)
    return _to_response(analysis), analysis


def list_analyses(db: Session, customer_id) -> dict:
    analyses = repo.find_analyses_by_customer(db, customer_id)
    return {
        "analyses": [_to_response(a) for a in analyses],
        "total": len(analyses),
    }


def get_analysis(db: Session, analysis_id: str, customer_id) -> dict:
    analysis = repo.find_analysis_by_id(db, analysis_id, customer_id)
    if analysis is None:
        raise AppError(404, "ANALYSIS_NOT_FOUND", "Analysis not found")
    return _to_response(analysis)


def get_report(db: Session, analysis_id: str, customer_id) -> dict:
    # Ownership is resolved through the SCOPED finder first, so another
    # customer's id yields 404 rather than leaking that the analysis exists.
    analysis = repo.find_analysis_by_id(db, analysis_id, customer_id)
    if analysis is None:
        raise AppError(404, "ANALYSIS_NOT_FOUND", "Analysis not found")

    report = repo.find_report_by_analysis(db, analysis.id)
    if report is None:
        raise AppError(
            404, "REPORT_NOT_READY",
            f"No report yet — the analysis is {analysis.status}",
        )

    return {
        "id": str(report.id),
        "analysis_id": str(analysis.id),
        "report_json": json.loads(report.report_json),
        "report_html": report.report_html,
        "sources": json.loads(report.sources) if report.sources else [],
        "email_status": report.email_status,
        "email_error": report.email_error,
        "created_at": report.created_at,
    }


def trigger_analysis(db: Session, analysis_id: str, customer_id) -> dict:
    analysis = repo.find_analysis_by_id(db, analysis_id, customer_id)
    if analysis is None:
        raise AppError(404, "ANALYSIS_NOT_FOUND", "Analysis not found")

    if analysis.status in ("running", "completed"):
        raise AppError(409, "ANALYSIS_NOT_RETRYABLE", f"Analysis is {analysis.status} and cannot be re-triggered")

    # failed -> running is not a legal transition, so a retry must pass back through queued
    if analysis.status == "failed":
        repo.update_analysis_status(db, analysis.id, "queued", error_message=None)
        db.commit()
        db.refresh(analysis)

    return _to_response(analysis)


def perform_trigger(analysis_id, session_factory=None):
    factory = session_factory or get_session_factory()
    db = factory()
    try:
        analysis = repo.find_analysis_by_id_unscoped(db, analysis_id)
        if analysis is None:
            logger.warning("perform_trigger: analysis %s not found", analysis_id)
            return

        if not _can_transition(analysis.status, "running"):
            logger.info("perform_trigger: analysis %s status=%s, skipping", analysis_id, analysis.status)
            return

        payload = build_trigger_payload(analysis)
        try:
            exec_id = trigger_workflow(payload)
        except N8nUnavailable as e:
            repo.update_analysis_status(db, analysis_id, "failed", error_message=str(e))
            db.commit()
            logger.error("Trigger failed for analysis=%s: %s", analysis_id, e)
            return

        # Re-read: the callback may have landed while trigger_workflow was in flight.
        # expire_all is required — without it the identity map replays the pre-trigger row.
        db.expire_all()
        fresh = repo.find_analysis_by_id_unscoped(db, analysis_id)
        if fresh is not None and _can_transition(fresh.status, "running"):
            repo.update_analysis_status(db, analysis_id, "running", n8n_execution_id=exec_id)
        else:
            repo.set_execution_id(db, analysis_id, exec_id)
        db.commit()
        logger.info("Analysis %s triggered, execution=%s", analysis_id, exec_id)
    finally:
        db.close()


def handle_callback(
    db: Session,
    raw_body: bytes,
    signature: str | None,
    payload,
    token: str | None = None,
) -> dict:
    # Authenticated two ways, either of which is sufficient:
    #   X-Callback-Token  - what n8n actually sends, via a Header Auth credential
    #   X-Signature       - HMAC over the raw body, stronger, kept for any caller
    #                       that can compute it (and used by /expire-stale)
    # Until Phase 8 an absent header was accepted, which left an endpoint that
    # writes reports and moves an analysis to a final state open to anyone who
    # could reach it. Both headers absent is now a 401.
    if not (verify_token(token) or verify(raw_body, signature)):
        raise AppError(
            401,
            "CALLBACK_SIGNATURE_INVALID",
            "Callback requires a valid X-Callback-Token or X-Signature",
        )

    analysis = repo.find_analysis_by_id_unscoped(db, payload.analysis_id)
    if analysis is None:
        logger.warning("Callback for unknown analysis_id=%s", payload.analysis_id)
        raise AppError(404, "ANALYSIS_NOT_FOUND", "Analysis not found")

    if analysis.status in ("completed", "failed") or analysis.report is not None:
        return {"status": "ignored", "reason": "already final"}

    if not _can_transition(analysis.status, payload.status):
        logger.warning(
            "Callback for analysis=%s rejected: %s -> %s is not allowed",
            analysis.id, analysis.status, payload.status,
        )
        return {"status": "ignored", "reason": f"cannot move from {analysis.status} to {payload.status}"}

    if payload.status == "failed":
        error_msg = (payload.error or "unknown error")[:500]
        repo.update_analysis_status(db, analysis.id, "failed", error_message=error_msg)
        db.commit()
        logger.info("Callback marked analysis=%s as failed: %s", analysis.id, error_msg)
        return {"status": "failed", "analysis_id": str(analysis.id)}

    if not payload.report or not payload.report.report_json:
        repo.update_analysis_status(db, analysis.id, "failed", error_message="callback payload did not match the report schema")
        db.commit()
        return {"status": "failed", "analysis_id": str(analysis.id)}

    problem = _validate_report(payload.report.report_json)
    if problem:
        repo.update_analysis_status(
            db, analysis.id, "failed",
            error_message=f"callback payload did not match the report schema: {problem}",
        )
        db.commit()
        logger.warning("Report for analysis=%s rejected: %s", analysis.id, problem)
        return {"status": "failed", "analysis_id": str(analysis.id)}

    report_json_str = json.dumps(payload.report.report_json)

    sources_str = (
        json.dumps([s.model_dump() for s in payload.report.sources])
        if payload.report.sources
        else None
    )

    # Rendered here, not in n8n: keeps the callback body small, lets the HTML be
    # fixed without re-running a research job, and Phase 5's email reuses it.
    report_html = payload.report.report_html or render_report_html(
        payload.report.report_json,
        [s.model_dump() for s in payload.report.sources] if payload.report.sources else [],
    )

    repo.create_report(
        db,
        analysis_id=analysis.id,
        report_json=report_json_str,
        report_html=report_html,
        sources=sources_str,
    )
    repo.update_analysis_status(db, analysis.id, "completed")
    db.commit()
    logger.info("Callback completed analysis=%s", analysis.id)
    return {"status": "completed", "analysis_id": str(analysis.id)}


def expire_stale_runs(db: Session) -> int:
    settings = get_settings()
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=settings.ANALYSIS_RUN_TIMEOUT_MINUTES)
    stale = repo.find_stale_running(db, cutoff)
    for analysis in stale:
        repo.update_analysis_status(
            db, analysis.id, "failed",
            error_message=f"no callback received within {settings.ANALYSIS_RUN_TIMEOUT_MINUTES} minutes",
        )
    if stale:
        db.commit()
        logger.info("Expired %d stale running analyses", len(stale))
    return len(stale)


def send_report_email(db: Session, analysis_id: str, customer_id) -> dict:
    """Email a completed report from the caller's own connected account.

    Checks run in a deliberate order so each failure says the true reason:
    does it exist and belong to you, is it finished, is there a report, and is
    an account connected.
    """
    # Imported here: the analysis module is loaded by the webhook path too, and
    # that path has no business pulling in the email stack.
    from app.modules.email import email_service as email_svc

    analysis = repo.find_analysis_by_id(db, analysis_id, customer_id)
    if analysis is None:
        raise AppError(404, "ANALYSIS_NOT_FOUND", "Analysis not found")

    if analysis.status != "completed":
        raise AppError(
            409,
            "ANALYSIS_NOT_COMPLETED",
            f"Analysis is {analysis.status} — only a completed analysis can be emailed",
        )

    report = repo.find_report_by_analysis(db, analysis.id)
    if report is None:
        raise AppError(404, "REPORT_NOT_READY", "No report is stored for this analysis")

    html_body = report.report_html
    if not html_body:
        # Rendered on demand rather than stored twice; the research is not re-run.
        html_body = render_report_html(
            json.loads(report.report_json),
            json.loads(report.sources) if report.sources else [],
        )

    subject = f"Competitive analysis: {analysis.company_name}"

    # The PDF is a convenience copy of the same body. If it cannot be produced,
    # send the HTML anyway and say so: a delivery that loses an attachment is
    # far better than a delivery that does not happen.
    attachment = None
    attachment_note = None
    try:
        sources = json.loads(report.sources) if report.sources else []
        created = report.created_at
        bits = []
        if created:
            bits.append(created.strftime("%d %B %Y"))
        bits.append(f"{len(sources)} source{'' if len(sources) == 1 else 's'}")
        pdf = render_report_pdf(
            json.loads(report.report_json),
            sources,
            title=analysis.company_name or "",
            subtitle=" · ".join(bits),
        )
        attachment = (pdf, f"{_filename_stem(analysis.company_name)}.pdf")
    except (ReportRenderError, ValueError) as exc:
        attachment_note = f"PDF attachment skipped: {exc}"
        logger.warning(
            "report_pdf_skipped analysis_id=%s error=%s", analysis.id, exc
        )

    repo.update_email_status(db, report.id, "sending", None)
    db.commit()

    try:
        sender_email, message_id = email_svc.send_html(
            db,
            customer_id=customer_id,
            recipient_email=analysis.recipient_email,
            subject=subject,
            html_body=html_body,
            attachment=attachment,
        )
    except AppError as exc:
        repo.update_email_status(db, report.id, "failed", exc.message)
        db.commit()
        logger.warning(
            "report_email_failed analysis_id=%s code=%s", analysis.id, exc.code
        )
        raise

    repo.update_email_status(db, report.id, "sent", attachment_note)
    db.commit()
    logger.info(
        "report_email_sent analysis_id=%s sender=%s message_id=%s",
        analysis.id,
        sender_email,
        message_id,
    )

    return {
        "analysis_id": str(analysis.id),
        "email_status": "sent",
        "sender_email": sender_email,
        "recipient_email": analysis.recipient_email,
        "provider_message_id": message_id,
        "email_error": None,
    }


_SAFE_FILENAME = re.compile(r"[^A-Za-z0-9]+")


def _filename_stem(company_name: str | None) -> str:
    """Reduce a customer-supplied name to something safe for a header.

    `company_name` reaches a response header via Content-Disposition, so a
    quote or a CR/LF in it would be header injection. Only ASCII letters,
    digits and single hyphens survive.
    """
    stem = _SAFE_FILENAME.sub("-", (company_name or "")).strip("-")[:40].strip("-")
    return f"competitive-analysis-{stem}" if stem else "competitive-analysis-report"


def _report_for_render(db: Session, analysis_id: str, customer_id):
    """Shared lookup for the rendered formats.

    Deliberately reuses get_report's ordering — scoped finder first, so a
    foreign id is 404 ANALYSIS_NOT_FOUND and never 403 — so the three report
    endpoints cannot drift apart on authorisation.
    """
    analysis = repo.find_analysis_by_id(db, analysis_id, customer_id)
    if analysis is None:
        raise AppError(404, "ANALYSIS_NOT_FOUND", "Analysis not found")

    report = repo.find_report_by_analysis(db, analysis.id)
    if report is None:
        raise AppError(
            404, "REPORT_NOT_READY",
            f"No report yet — the analysis is {analysis.status}",
        )

    sources = json.loads(report.sources) if report.sources else []
    created = report.created_at
    subtitle_bits = [analysis.company_name or ""]
    if created:
        subtitle_bits.append(created.strftime("%d %B %Y"))
    subtitle_bits.append(f"{len(sources)} source{'' if len(sources) == 1 else 's'}")
    subtitle = " · ".join(b for b in subtitle_bits[1:] if b)

    return {
        "report_json": json.loads(report.report_json),
        "sources": sources,
        "title": analysis.company_name or "",
        "subtitle": subtitle,
        "stem": _filename_stem(analysis.company_name),
    }


def get_report_document(db: Session, analysis_id: str, customer_id) -> str:
    """The report as a standalone HTML page."""
    ctx = _report_for_render(db, analysis_id, customer_id)
    return render_report_document(
        ctx["report_json"], ctx["sources"],
        title=ctx["title"], subtitle=ctx["subtitle"],
    )


def get_report_pdf(db: Session, analysis_id: str, customer_id) -> tuple[bytes, str]:
    """The report as an A4 PDF, plus a safe filename stem."""
    ctx = _report_for_render(db, analysis_id, customer_id)
    try:
        pdf = render_report_pdf(
            ctx["report_json"], ctx["sources"],
            title=ctx["title"], subtitle=ctx["subtitle"],
        )
    except ReportRenderError as exc:
        logger.warning("report_pdf_failed analysis_id=%s error=%s", analysis_id, exc)
        raise AppError(500, "REPORT_RENDER_FAILED", str(exc)) from exc
    return pdf, ctx["stem"]
