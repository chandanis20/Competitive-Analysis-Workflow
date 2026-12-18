from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, Depends, Response
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app.config.config import get_settings
from app.helper.database import get_db
from app.helper.dependencies import get_current_customer
from app.modules.analysis import analysis_service as service
from app.modules.analysis.analysis_schema import (
    AnalysisListResponse,
    AnalysisResponse,
    CreateAnalysisRequest,
    ReportResponse,
    RunResponse,
    SendReportResponse,
)

router = APIRouter()


@router.post("", response_model=AnalysisResponse, status_code=201)
def create_analysis(
    body: CreateAnalysisRequest,
    background_tasks: BackgroundTasks,
    customer=Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    response, analysis = service.create_analysis(db, customer.id, body)
    if get_settings().n8n_enabled():
        background_tasks.add_task(service.perform_trigger, analysis.id)
    return response


@router.get("", response_model=AnalysisListResponse)
def list_analyses(
    customer=Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    return service.list_analyses(db, customer.id)


@router.get("/{analysis_id}", response_model=AnalysisResponse)
def get_analysis(
    analysis_id: str,
    customer=Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    return service.get_analysis(db, analysis_id, customer.id)


@router.get("/{analysis_id}/report", response_model=ReportResponse)
def get_report(
    analysis_id: str,
    customer=Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    return service.get_report(db, analysis_id, customer.id)


# Both renderers below are plain `def`, not `async def`, so FastAPI runs them in
# a threadpool: a PDF takes a few hundred milliseconds and must not block the
# event loop for every other request.
@router.get("/{analysis_id}/report.html", response_class=HTMLResponse)
def get_report_html(
    analysis_id: str,
    customer=Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    """The same report as a standalone HTML page rather than JSON."""
    return HTMLResponse(service.get_report_document(db, analysis_id, customer.id))


@router.get("/{analysis_id}/report.pdf")
def get_report_pdf(
    analysis_id: str,
    customer=Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    """The report as an A4 PDF, generated on demand and not stored."""
    pdf, stem = service.get_report_pdf(db, analysis_id, customer.id)
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{stem}.pdf"'},
    )


@router.post("/{analysis_id}/run", response_model=RunResponse)
def run_analysis(
    analysis_id: str,
    background_tasks: BackgroundTasks,
    customer=Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    result = service.trigger_analysis(db, analysis_id, customer.id)
    if get_settings().n8n_enabled():
        background_tasks.add_task(service.perform_trigger, analysis_id)
    return result


@router.post("/{analysis_id}/send", response_model=SendReportResponse)
def send_report(
    analysis_id: str,
    customer=Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    """Email the finished report from this customer's own connected account.

    Sending is explicit rather than automatic on completion, so a delivery
    failure never looks like an analysis failure and can be retried on its own.
    """
    return service.send_report_email(db, analysis_id, customer.id)
