"""HTML pages and the HTMX partials that update them."""

from datetime import date, datetime
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app import clock, db, services
from app.api import read_document
from app.db import get_session
from app.models import Account, AcknowledgementRequest, AckStatus, Case, CaseRepresentation, EndReason, LawFirm

router = APIRouter(include_in_schema=False)
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")

SOURCES = ["Letter from firm", "Phone call", "Email", "Court docket", "Plaintiff"]


def money(cents: int | None) -> str:
    return "Missing" if cents is None else f"${cents / 100:,.2f}"


def day(value: date | datetime | None) -> str:
    return f"{value:%b} {value.day}, {value.year}" if value else "None"


templates.env.filters.update(money=money, day=day)


@router.get("/")
def home():
    return RedirectResponse("/cases")


@router.get("/cases")
def cases_page(request: Request, q: str = "", session: Session = Depends(get_session)):
    query = (
        select(Case)
        .options(
            selectinload(Case.accounts),
            selectinload(Case.work_items),
            selectinload(Case.representations).selectinload(CaseRepresentation.law_firm),
        )
        .order_by(Case.case_number)
    )
    if q.strip():
        query = query.where(Case.case_number.icontains(q.strip(), autoescape=True))
    # Typing in the search box swaps only the rows.
    template = "partials/case_rows.html" if "HX-Request" in request.headers else "cases.html"
    return templates.TemplateResponse(
        request, template, {"cases": session.scalars(query).all(), "q": q}
    )


@router.get("/cases/{case_id}")
def case_page(request: Request, case_id: int, session: Session = Depends(get_session)):
    return _render_case(request, session, case_id, "case.html")


@router.post("/cases/{case_id}/attorney-change")
def submit_change(
    request: Request,
    case_id: int,
    ending_firm_id: int | None = Form(None),
    end_reason: EndReason | None = Form(None),
    effective_date: date | None = Form(None),
    new_firm_id: int | None = Form(None),
    source: str | None = Form(None, max_length=200),
    session: Session = Depends(get_session),
):
    values = {
        "ending_firm_id": ending_firm_id,
        "end_reason": end_reason,
        "effective_date": effective_date,
        "new_firm_id": new_firm_id,
        "source": source,
    }
    template = "partials/case_body.html"
    try:
        result = services.record_change(session, case_id, **values)
    except services.NotFound:
        raise
    except services.ServiceError as error:
        return _render_case(
            request, session, case_id, template, error.status_code, error=str(error), form=values
        )
    if result.accounts_moved:
        message = f"Change recorded. {result.accounts_moved} accounts moved to No Longer Represented."
    else:
        message = "Change recorded. The case stays in the No Longer Represented queue."
    return _render_case(request, session, case_id, template, success=message)


@router.get("/queue")
def queue_page(request: Request, session: Session = Depends(get_session)):
    return _render_queue(request, session, "queue.html")


@router.post("/queue/advance-clock")
def advance_clock(request: Request, session: Session = Depends(get_session)):
    expired = services.advance_clock(session)
    noun = "request" if expired == 1 else "requests"
    message = f"Clock moved forward 7 days. {expired} unanswered {noun} expired"
    message += " and now needs a follow-up." if expired == 1 else "."
    return _render_queue(request, session, "partials/queue_body.html", message)


def _render_queue(request: Request, session: Session, template: str, success: str | None = None):
    rows = services.list_queue(session)
    context = {
        "rows": rows,
        "total_cents": sum(r.balance_at_risk_cents for r in rows),
        "missing": sum(r.missing_balances for r in rows),
        "overdue": sum(r.overdue for r in rows),
        "today": clock.today(session),
        "success": success,
    }
    return templates.TemplateResponse(request, template, context)


@router.get("/weekly")
def weekly_page(request: Request, session: Session = Depends(get_session)):
    numbers = services.weekly_numbers(session)
    context = {"n": numbers, "peak": max(w.entered for w in numbers.weeks) or 1}
    return templates.TemplateResponse(request, "weekly.html", context)


@router.get("/cases/{case_id}/acknowledgement")
def acknowledgement_page(
    request: Request, case_id: int, session: Session = Depends(get_session)
):
    return _render_ack(request, session, case_id, "acknowledgement.html")


@router.post("/cases/{case_id}/acknowledgement")
def submit_request(request: Request, case_id: int, session: Session = Depends(get_session)):
    try:
        sent = services.send_request(session, case_id)
    except services.NotFound:
        raise
    except services.ServiceError as error:
        return _render_ack(request, session, case_id, error=error)
    message = f"One request sent to {sent.law_firm.name}, listing {len(sent.balances)} balances."
    return _render_ack(request, session, case_id, success=message)


@router.post("/acknowledgement-requests/{request_id}/response")
def submit_response(
    request: Request,
    request_id: int,
    status: AckStatus | None = Form(None),
    document: UploadFile | None = File(None),
    session: Session = Depends(get_session),
):
    ack = session.get(AcknowledgementRequest, request_id)
    if ack is None:
        raise services.NotFound("Acknowledgement request not found.")
    case_id = ack.case_id
    try:
        services.record_response(session, request_id, status, read_document(document))
    except services.ServiceError as error:
        return _render_ack(request, session, case_id, error=error)
    if status is AckStatus.RECEIVED:
        count = len(services.get_case(session, case_id).accounts)
        message = f"Acknowledgement received. {count} accounts returned to Active."
    else:
        message = "Rejection recorded. The case stays in the queue for follow-up."
    return _render_ack(request, session, case_id, success=message)


@router.get("/acknowledgement-requests/{request_id}/document")
def view_document(request_id: int, session: Session = Depends(get_session)):
    ack = session.get(AcknowledgementRequest, request_id)
    path = db.UPLOAD_DIR / ack.document_path if ack and ack.document_path else None
    if path is None or not path.is_file():
        raise services.NotFound("Document not found.")
    return FileResponse(
        path,
        media_type="application/pdf",
        filename=ack.document_name,
        content_disposition_type="inline",
        headers={"X-Content-Type-Options": "nosniff"},
    )


def _render_ack(
    request: Request,
    session: Session,
    case_id: int,
    template: str = "partials/ack_body.html",
    *,
    success: str | None = None,
    error: services.ServiceError | None = None,
):
    case = services.get_case(session, case_id)
    latest = case.ack_requests[-1] if case.ack_requests else None
    answerable = latest is not None and services.can_answer(case, latest)
    waiting = answerable and latest.status is AckStatus.REQUESTED
    context = {
        "case": case,
        "current": case.current_representation,
        "latest": latest,
        "answerable": answerable,
        "waiting": waiting,
        "blocker": services.send_blocker(case),
        "success": success,
        "error": str(error) if error else None,
    }
    status_code = error.status_code if error else 200
    return templates.TemplateResponse(request, template, context, status_code=status_code)


@router.get("/accounts/{account_id}/timeline-panel")
def timeline_panel(request: Request, account_id: int, session: Session = Depends(get_session)):
    account = session.get(Account, account_id)
    if account is None:
        raise services.NotFound("Account not found.")
    return templates.TemplateResponse(request, "partials/timeline.html", {"account": account})


def _render_case(
    request: Request,
    session: Session,
    case_id: int,
    template: str,
    status_code: int = 200,
    *,
    success: str | None = None,
    error: str | None = None,
    form: dict | None = None,
):
    case = services.get_case(session, case_id)
    current = case.current_representation
    today = clock.today(session)
    context = {
        "case": case,
        "account": case.accounts[0],
        "current": current,
        "firms": session.scalars(select(LawFirm).order_by(LawFirm.name)).all(),
        # Only firms that have been on this case can end.
        "case_firms": list({r.law_firm_id: r.law_firm for r in case.representations}.values()),
        "end_reasons": list(EndReason),
        "sources": SOURCES,
        "today": today,
        "success": success,
        "error": error,
        "form": form
        or {
            "ending_firm_id": current.law_firm_id if current else None,
            "end_reason": EndReason.WITHDRAWN if current else None,
            "effective_date": today,
            "new_firm_id": None,
            "source": SOURCES[0],
        },
    }
    return templates.TemplateResponse(request, template, context, status_code=status_code)
