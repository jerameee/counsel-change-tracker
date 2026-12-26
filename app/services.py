"""Business rules. Pages and the JSON API both call these functions."""

import logging
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from statistics import median

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app import clock, db
from app.models import (
    AccountEvent,
    AccountStatus,
    AckStatus,
    AcknowledgementRequest,
    Case,
    CaseRepresentation,
    DemoClock,
    EndReason,
    EventType,
    LawFirm,
    WorkItem,
    WorkItemState,
)

# Log ids only. Never plaintiff names or balances.
log = logging.getLogger("app")

FIND_NEW_FIRM = "Find new firm"
SEND_REQUEST = "Send acknowledgement request"
CONFIRM_CLOSURE = "Confirm case closure"
AWAIT_RESPONSE = "Await acknowledgement"
FOLLOW_UP = "Follow up with new firm"
RESOLVE_REJECTION = "Resolve rejection with new firm"

RESPONSE_DAYS = 7
MAX_DOCUMENT_BYTES = 10 * 1024 * 1024


class ServiceError(Exception):
    """A rule said no. The message is safe to show to the user."""

    status_code = 422


class NotFound(ServiceError):
    status_code = 404


class Conflict(ServiceError):
    status_code = 409


class DuplicateChange(ServiceError):
    status_code = 409

    def __init__(self, existing_change_id: int):
        super().__init__(
            f"This change is already recorded (change #{existing_change_id}). Nothing was updated."
        )
        self.existing_change_id = existing_change_id


@dataclass
class ChangeResult:
    change_id: int
    new_representation_id: int | None
    work_item_id: int | None
    accounts_moved: int


@dataclass
class QueueRow:
    case: Case
    balance_at_risk_cents: int  # known balances only; see missing_balances
    missing_balances: int
    days_since_change: int
    last_contact: datetime | None
    next_action: str
    next_action_date: date
    overdue: bool


def get_case(session: Session, case_id: int) -> Case:
    case = session.get(Case, case_id)
    if case is None:
        raise NotFound("Case not found.")
    return case


def record_change(
    session: Session,
    case_id: int,
    *,
    effective_date: date | None,
    ending_firm_id: int | None = None,
    end_reason: EndReason | None = None,
    new_firm_id: int | None = None,
    source: str | None = None,
) -> ChangeResult:
    """Record an attorney change in one transaction: everything below is saved, or nothing.

    With an ending firm, this ends that firm and moves every account into the queue. With no
    ending firm, it adds the new firm to a case whose previous firm has already left.
    """
    case = get_case(session, case_id)
    try:
        _check_date_and_firms(session, effective_date, ending_firm_id, new_firm_id)
        if ending_firm_id is None:
            result = _add_new_firm(session, case, effective_date, new_firm_id, source)
        else:
            result = _end_current_firm(
                session, case, effective_date, ending_firm_id, end_reason, new_firm_id, source
            )
        session.commit()
        session.expire_all()  # so callers re-read events and firms in their proper order
    except IntegrityError:
        # Someone recorded the same change between our check and our write.
        session.rollback()
        existing = _find_change(session, case_id, ending_firm_id, new_firm_id, effective_date)
        if existing is None:
            raise
        raise DuplicateChange(existing.id) from None
    except Exception:
        session.rollback()
        raise
    log.info("Representation change recorded case_id=%s change_id=%s", case_id, result.change_id)
    return result


def _check_date_and_firms(session, effective_date, ending_firm_id, new_firm_id) -> None:
    if effective_date is None:
        raise ServiceError("Enter an effective date.")
    if effective_date > clock.today(session):
        raise ServiceError("The effective date can't be in the future.")
    for firm_id in (ending_firm_id, new_firm_id):
        if firm_id is not None and session.get(LawFirm, firm_id) is None:
            raise ServiceError("Choose a law firm from the list.")


def _find_change(session, case_id, ending_firm_id, new_firm_id, effective_date):
    """The already-recorded row this submission would repeat, if any."""
    query = select(CaseRepresentation).where(CaseRepresentation.case_id == case_id)
    if ending_firm_id is not None:
        query = query.where(
            CaseRepresentation.law_firm_id == ending_firm_id,
            CaseRepresentation.end_date == effective_date,
        )
    else:
        query = query.where(
            CaseRepresentation.law_firm_id == new_firm_id,
            CaseRepresentation.start_date == effective_date,
            CaseRepresentation.end_date.is_(None),
        )
    return session.scalar(query)


def _end_current_firm(
    session, case, effective_date, ending_firm_id, end_reason, new_firm_id, source
) -> ChangeResult:
    existing = _find_change(session, case.id, ending_firm_id, None, effective_date)
    if existing:
        raise DuplicateChange(existing.id)

    current = case.current_representation
    if current is None or current.law_firm_id != ending_firm_id:
        raise ServiceError("The ending firm is not the current firm on this case.")
    if end_reason is None:
        raise ServiceError("Choose an end reason.")
    if effective_date < current.start_date:
        raise ServiceError("The effective date is before this firm's start date.")
    if new_firm_id == ending_firm_id:
        raise ServiceError("The new firm must be different from the ending firm.")
    if end_reason is EndReason.SUBSTITUTED and new_firm_id is None:
        raise ServiceError("A substitution needs a new firm. If there isn't one, use Withdrawn.")
    if end_reason is EndReason.CASE_CLOSED and new_firm_id is not None:
        raise ServiceError("A closed case can't have a new firm.")

    now = clock.now(session)
    current.end_date = effective_date
    current.end_reason = end_reason
    current.source = source
    session.flush()  # end the old firm first: the database allows one current firm per case

    replacement = None
    if new_firm_id is not None:
        replacement = CaseRepresentation(
            law_firm_id=new_firm_id, start_date=effective_date, source=source
        )
        case.representations.append(replacement)

    # A request still waiting on the firm that just left can't be answered any more.
    for request in case.ack_requests:
        if request.status is AckStatus.REQUESTED:
            request.status = AckStatus.EXPIRED

    moved = [a for a in case.accounts if a.status is AccountStatus.ACTIVE]
    for account in moved:
        account.status = AccountStatus.NO_LONGER_REPRESENTED
        account.events.append(
            AccountEvent(
                event_type=EventType.STATUS_CHANGED,
                detail=f"Active to NoLongerRepresented: {current.law_firm.name}, "
                f"{end_reason.value}, effective {effective_date.isoformat()}",
                occurred_at=now,
            )
        )

    # One open work item per case: a second change while queued updates the first item.
    item = case.open_work_item
    if item is None:
        item = WorkItem(opened_at=now)
        case.work_items.append(item)
    item.representation = current
    if replacement:
        _set_next_action(item, SEND_REQUEST, now.date())
    elif end_reason is EndReason.CASE_CLOSED:
        _set_next_action(item, CONFIRM_CLOSURE, now.date() + timedelta(days=7))
    else:
        _set_next_action(item, FIND_NEW_FIRM, now.date() + timedelta(days=7))

    session.flush()
    return ChangeResult(
        change_id=current.id,
        new_representation_id=replacement.id if replacement else None,
        work_item_id=item.id,
        accounts_moved=len(moved),
    )


def _add_new_firm(session, case, effective_date, new_firm_id, source) -> ChangeResult:
    if new_firm_id is None:
        raise ServiceError("Choose the ending firm, the new firm, or both.")
    existing = _find_change(session, case.id, None, new_firm_id, effective_date)
    if existing:
        raise DuplicateChange(existing.id)
    if case.current_representation:
        raise ServiceError("This case has a current firm. Choose it as the ending firm.")
    last_end = max((r.end_date for r in case.representations), default=None)
    if last_end and effective_date < last_end:
        raise ServiceError("The effective date is before the previous firm's end date.")

    representation = CaseRepresentation(
        law_firm_id=new_firm_id, start_date=effective_date, source=source
    )
    case.representations.append(representation)
    item = case.open_work_item
    if item:
        _set_next_action(item, SEND_REQUEST, clock.today(session))
    session.flush()
    return ChangeResult(
        change_id=representation.id,
        new_representation_id=representation.id,
        work_item_id=item.id if item else None,
        accounts_moved=0,
    )


def _set_next_action(item: WorkItem, action: str, due: date) -> None:
    item.next_action = action
    item.next_action_date = due


def list_queue(session: Session) -> list[QueueRow]:
    """Cases waiting in the No Longer Represented queue: most at risk first, then oldest."""
    items = session.scalars(
        select(WorkItem)
        .where(WorkItem.state == WorkItemState.OPEN)
        .options(
            selectinload(WorkItem.representation),
            selectinload(WorkItem.case).options(
                selectinload(Case.accounts),
                selectinload(Case.ack_requests),
                selectinload(Case.representations).selectinload(CaseRepresentation.law_firm),
            ),
        )
    ).all()
    today = clock.today(session)
    rows = [
        QueueRow(
            case=item.case,
            balance_at_risk_cents=item.case.total_cents,
            missing_balances=item.case.missing_balances,
            days_since_change=(today - item.representation.end_date).days,
            last_contact=_last_contact(item.case),
            next_action=item.next_action,
            next_action_date=item.next_action_date,
            overdue=item.next_action_date < today,
        )
        for item in items
    ]
    return sorted(
        rows, key=lambda r: (-r.balance_at_risk_cents, -r.days_since_change, r.case.case_number)
    )


def _last_contact(case: Case) -> datetime | None:
    """The latest time we wrote to a firm about this case, or a firm answered."""
    times = [t for r in case.ack_requests for t in (r.requested_at, r.responded_at) if t]
    return max(times, default=None)


# Acknowledgement requests


@dataclass
class Document:
    name: str
    content: bytes


def send_blocker(case: Case) -> str | None:
    """Why a request can't be sent for this case right now, or None if it can."""
    if case.open_work_item is None:
        return "This case is not in the No Longer Represented queue."
    if case.current_representation is None:
        return "Record the new firm before sending a request."
    if case.missing_balances:
        numbers = ", ".join(a.account_number for a in case.accounts if a.balance_cents is None)
        return f"Can't send while a balance is missing: {numbers}."
    return None


def send_request(session: Session, case_id: int) -> AcknowledgementRequest:
    """Send the new firm one request that lists every balance on the case."""
    case = get_case(session, case_id)
    already_waiting = Conflict("A request is already waiting for this firm's response.")
    if any(r.status is AckStatus.REQUESTED for r in case.ack_requests):
        raise already_waiting
    if blocker := send_blocker(case):
        raise ServiceError(blocker)

    now = clock.now(session)
    firm = case.current_representation.law_firm
    request = AcknowledgementRequest(
        law_firm=firm,
        status=AckStatus.REQUESTED,
        requested_at=now,
        balances=balance_lines(case),
    )
    case.ack_requests.append(request)
    _log_event(case, EventType.ACK_REQUESTED, f"Request sent to {firm.name}", now)
    _set_next_action(
        case.open_work_item, AWAIT_RESPONSE, now.date() + timedelta(days=RESPONSE_DAYS)
    )
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise already_waiting from None
    session.expire_all()
    log.info("Acknowledgement requested case_id=%s request_id=%s", case_id, request.id)
    return request


def balance_lines(case: Case) -> list[dict]:
    return [
        {
            "account_id": a.id,
            "account_number": a.account_number,
            "product": a.product.value,
            "balance_cents": a.balance_cents,
        }
        for a in case.accounts
    ]


def can_answer(case: Case, request: AcknowledgementRequest) -> bool:
    """Only the latest request, to the firm still on the case. A late answer is fine."""
    current = case.current_representation
    return (
        request.status in (AckStatus.REQUESTED, AckStatus.EXPIRED)
        and case.open_work_item is not None
        and request is case.ack_requests[-1]
        and current is not None
        and current.law_firm_id == request.law_firm_id
        and current.start_date <= request.requested_at.date()
    )


def record_response(
    session: Session, request_id: int, status: AckStatus | None, document: Document | None
) -> AcknowledgementRequest:
    """Record the firm's answer. Received returns every account to Active."""
    request = session.get(AcknowledgementRequest, request_id)
    if request is None:
        raise NotFound("Acknowledgement request not found.")
    if status not in (AckStatus.RECEIVED, AckStatus.REJECTED):
        raise ServiceError("Mark the response Received or Rejected.")
    case = request.case
    if not can_answer(case, request):
        raise Conflict("This request is closed and can't take a response.")
    _check_document(document)

    now = clock.now(session)
    db.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    path = db.UPLOAD_DIR / f"{uuid.uuid4().hex}.pdf"
    try:
        path.write_bytes(document.content)
        request.status = status
        request.responded_at = now
        request.document_name = Path(document.name).name[:200]
        request.document_path = path.name
        if status is AckStatus.RECEIVED:
            _return_to_active(case, request, now)
        else:
            _set_next_action(case.open_work_item, RESOLVE_REJECTION, now.date())
        session.commit()
    except Exception:
        session.rollback()
        path.unlink(missing_ok=True)
        raise
    session.expire_all()
    log.info("Response recorded request_id=%s status=%s", request_id, status.value)
    return request


def _check_document(document: Document | None) -> None:
    if document is None or not document.content:
        raise ServiceError("Attach the signed document as a PDF.")
    if len(document.content) > MAX_DOCUMENT_BYTES:
        raise ServiceError("The document is larger than 10 MB.")
    if not document.content.startswith(b"%PDF-"):
        raise ServiceError("The document must be a PDF.")


def _return_to_active(case: Case, request: AcknowledgementRequest, now: datetime) -> None:
    _log_event(case, EventType.ACK_RECEIVED, f"Signed by {request.law_firm.name}", now)
    for account in case.accounts:
        account.status = AccountStatus.ACTIVE
    _log_event(
        case,
        EventType.STATUS_CHANGED,
        "NoLongerRepresented to Active: acknowledgement received",
        now,
    )
    item = case.open_work_item
    item.state = WorkItemState.CLOSED
    item.closed_at = now
    _set_next_action(item, "None", now.date())


def _log_event(case: Case, event_type: EventType, detail: str, when: datetime) -> None:
    for account in case.accounts:
        account.events.append(
            AccountEvent(event_type=event_type, detail=detail, occurred_at=when)
        )


def advance_clock(session: Session, days: int = 7) -> int:
    """Demo only: move time forward, then do what a daily scheduler would do."""
    demo_clock = session.get(DemoClock, 1)
    if demo_clock is None:
        demo_clock = DemoClock(id=1, offset_days=0)
        session.add(demo_clock)
    demo_clock.offset_days += days
    session.flush()
    expired = expire_unanswered_requests(session)
    session.commit()
    session.expire_all()
    return expired


def expire_unanswered_requests(session: Session) -> int:
    """After 7 days with no response, expire the request and make following up the next action."""
    today = clock.today(session)
    waiting = session.scalars(
        select(AcknowledgementRequest).where(AcknowledgementRequest.status == AckStatus.REQUESTED)
    )
    expired = 0
    for request in waiting:
        if (today - request.requested_at.date()).days >= RESPONSE_DAYS:
            request.status = AckStatus.EXPIRED
            _set_next_action(request.case.open_work_item, FOLLOW_UP, today)
            expired += 1
    return expired


# Weekly numbers


@dataclass
class Week:
    start: date  # Monday
    entered: int


@dataclass
class WeeklyNumbers:
    weeks: list[Week]  # oldest first; the last one is this week
    median_days: float | None
    acknowledged: int
    balance_at_risk_cents: int
    missing_balances: int
    cases_at_risk: int


def weekly_numbers(session: Session, weeks: int = 8) -> WeeklyNumbers:
    today = clock.today(session)
    this_monday = today - timedelta(days=today.weekday())
    entered = {this_monday - timedelta(weeks=n): 0 for n in reversed(range(weeks))}

    items = session.scalars(
        select(WorkItem).options(
            selectinload(WorkItem.representation),
            selectinload(WorkItem.case).selectinload(Case.accounts),
        )
    ).all()
    for item in items:
        opened = item.opened_at.date()
        monday = opened - timedelta(days=opened.weekday())
        if monday in entered:
            entered[monday] += 1

    # A work item closes only when a signed acknowledgement is received.
    days = [
        (item.closed_at.date() - item.representation.end_date).days
        for item in items
        if item.state is WorkItemState.CLOSED
    ]
    waiting = [item.case for item in items if item.state is WorkItemState.OPEN]
    return WeeklyNumbers(
        weeks=[Week(start, count) for start, count in entered.items()],
        median_days=median(days) if days else None,
        acknowledged=len(days),
        balance_at_risk_cents=sum(case.total_cents for case in waiting),
        missing_balances=sum(case.missing_balances for case in waiting),
        cases_at_risk=len(waiting),
    )
