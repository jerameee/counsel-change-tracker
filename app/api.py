"""JSON endpoints. See /docs."""

from datetime import date, datetime

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app import services
from app.db import get_session
from app.models import Account, AccountStatus, EndReason, EventType

router = APIRouter(tags=["API"])


class ChangeIn(BaseModel):
    ending_firm_id: int | None = Field(
        None, description="The current firm. Leave out to add a new firm after a withdrawal."
    )
    end_reason: EndReason | None = Field(None, description="Required with an ending firm.")
    effective_date: date
    new_firm_id: int | None = Field(None, description="Leave out if there is no new firm yet.")
    source: str | None = Field(None, max_length=200, examples=["Letter from firm"])


class ChangeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    change_id: int
    new_representation_id: int | None
    work_item_id: int | None
    accounts_moved: int


class ErrorOut(BaseModel):
    detail: str


class DuplicateOut(ErrorOut):
    existing_change_id: int


class EventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    event_type: EventType
    detail: str
    occurred_at: datetime


class TimelineOut(BaseModel):
    account_id: int
    account_number: str
    status: AccountStatus
    events: list[EventOut]


class QueueRowOut(BaseModel):
    case_id: int
    case_number: str
    current_firm: str | None = Field(description="Null when there is no new firm yet.")
    balance_at_risk_cents: int = Field(description="Known balances only.")
    missing_balances: int = Field(description="Accounts whose balance is missing.")
    days_since_change: int
    last_contact: datetime | None
    next_action: str
    next_action_date: date
    overdue: bool


@router.get(
    "/work-queue/no-longer-represented",
    response_model=list[QueueRowOut],
    summary="The queue, by balance at risk, then days since change",
)
def get_queue(session: Session = Depends(get_session)):
    rows = []
    for row in services.list_queue(session):
        current = row.case.current_representation
        rows.append(
            QueueRowOut(
                case_id=row.case.id,
                case_number=row.case.case_number,
                current_firm=current.law_firm.name if current else None,
                balance_at_risk_cents=row.balance_at_risk_cents,
                missing_balances=row.missing_balances,
                days_since_change=row.days_since_change,
                last_contact=row.last_contact,
                next_action=row.next_action,
                next_action_date=row.next_action_date,
                overdue=row.overdue,
            )
        )
    return rows


@router.post(
    "/cases/{case_id}/representation-changes",
    status_code=201,
    response_model=ChangeOut,
    responses={404: {"model": ErrorOut}, 409: {"model": DuplicateOut}},
    summary="Record an attorney change",
)
def create_representation_change(
    case_id: int, change: ChangeIn, session: Session = Depends(get_session)
):
    return services.record_change(session, case_id, **change.model_dump())


@router.get(
    "/accounts/{account_id}/timeline",
    response_model=TimelineOut,
    responses={404: {"model": ErrorOut}},
    summary="Account events, newest first",
)
def get_timeline(account_id: int, session: Session = Depends(get_session)):
    account = session.get(Account, account_id)
    if account is None:
        raise services.NotFound("Account not found.")
    return TimelineOut(
        account_id=account.id,
        account_number=account.account_number,
        status=account.status,
        events=account.events,
    )
