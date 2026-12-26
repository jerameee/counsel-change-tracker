"""HTML pages and the HTMX partials that update them."""

from datetime import date, datetime
from pathlib import Path

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app import clock, services
from app.db import get_session
from app.models import Account, Case, CaseRepresentation, EndReason, LawFirm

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
    rows = services.list_queue(session)
    context = {
        "rows": rows,
        "total_cents": sum(r.balance_at_risk_cents for r in rows),
        "missing": sum(r.missing_balances for r in rows),
        "overdue": sum(r.overdue for r in rows),
    }
    return templates.TemplateResponse(request, "queue.html", context)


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
