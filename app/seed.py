"""Reset the database and fill it with fake data. Run with `make seed`.

Every name, firm, email and balance here is invented. Dates are relative to today, so the
queue always shows cases 3, 9, 15 and 30 days old.
"""

import shutil
from dataclasses import dataclass
from datetime import datetime, time, timedelta

from sqlalchemy.orm import Session

from app.db import ROOT, UPLOAD_DIR, SessionLocal, engine
from app.models import (
    Account,
    AccountEvent,
    AccountStatus,
    AckStatus,
    AcknowledgementRequest,
    Base,
    Case,
    CaseRepresentation,
    DemoClock,
    EndReason,
    EventType,
    LawFirm,
    Product,
    WorkItem,
    WorkItemState,
)
from app.services import (
    AWAIT_RESPONSE,
    FIND_NEW_FIRM,
    FOLLOW_UP,
    SEND_REQUEST,
    balance_lines,
)

SAMPLE_PDF = ROOT / "samples" / "signed-acknowledgement.pdf"

FIRMS = ["Alderbrook", "Birchwater", "Cedarmoor", "Dunefield", "Elmhollow", "Fernridge"]

LIEN, FUNDING, PROBATE = Product.MOVEDOCS_LIEN, Product.OASIS_FUNDING, Product.PROBATE_ADVANCE


@dataclass
class Change:
    """A past attorney change. All values are days before today."""

    days_ago: int
    reason: EndReason
    new_firm: int | None = None
    requested: int | None = None
    status: AckStatus | None = None
    responded: int | None = None
    next_action: str = ""
    due: int = 0  # negative means in the future


# (plaintiff, firm index, [(product, balance in dollars or None if missing)], change)
CASES = [
    # The demo case. Its total is the largest, so it lands at the top of the queue.
    ("Avery Example", 0, [(LIEN, 48_250), (FUNDING, 35_000), (PROBATE, 12_400)], None),
    ("Blake Sample", 1, [(LIEN, 9_800), (FUNDING, 15_000)], None),
    # In the queue
    (
        "Casey Example", 2, [(LIEN, 22_600), (FUNDING, None), (FUNDING, 7_500)],
        Change(3, EndReason.SUBSTITUTED, new_firm=3,
               next_action=SEND_REQUEST, due=0),
    ),
    (
        "Drew Sample", 3, [(LIEN, 31_900), (FUNDING, 20_000)],
        Change(9, EndReason.WITHDRAWN, next_action=FIND_NEW_FIRM, due=2),
    ),
    (
        "Emery Example", 4, [(LIEN, 14_300), (PROBATE, 18_000), (FUNDING, 5_250)],
        Change(15, EndReason.SUBSTITUTED, new_firm=5, requested=5, status=AckStatus.REQUESTED,
               next_action=AWAIT_RESPONSE, due=-2),
    ),
    (
        "Finley Sample", 5, [(LIEN, 41_700), (FUNDING, 25_000), (PROBATE, 9_600), (LIEN, 3_150)],
        Change(30, EndReason.SUBSTITUTED, new_firm=0, requested=26, status=AckStatus.EXPIRED,
               next_action=FOLLOW_UP, due=19),
    ),
    # Already resolved, so the weekly numbers have some history
    (
        "Gray Example", 0, [(LIEN, 17_450), (FUNDING, 10_000)],
        Change(24, EndReason.SUBSTITUTED, new_firm=2, requested=22, status=AckStatus.RECEIVED,
               responded=16),
    ),
    (
        "Harper Sample", 1, [(FUNDING, 12_500), (PROBATE, 21_000)],
        Change(38, EndReason.WITHDRAWN, new_firm=4, requested=33, status=AckStatus.RECEIVED,
               responded=27),
    ),
    (
        "Indigo Example", 2, [(LIEN, 6_900), (LIEN, 13_200), (FUNDING, 8_000)],
        Change(45, EndReason.SUBSTITUTED, new_firm=1, requested=43, status=AckStatus.RECEIVED,
               responded=36),
    ),
    # Never changed
    ("Jordan Sample", 3, [(LIEN, 27_300), (FUNDING, 18_500)], None),
    ("Kendall Example", 4, [(PROBATE, 16_750), (LIEN, 5_400)], None),
    ("Logan Sample", 5, [(LIEN, 11_100), (FUNDING, 9_000), (PROBATE, 7_800)], None),
]


def seed(session: Session) -> None:
    today = datetime.now().date()

    def at(days_ago: int, hour: int) -> datetime:
        return datetime.combine(today - timedelta(days=days_ago), time(hour))

    session.add(DemoClock(id=1, offset_days=0))
    firms = [
        LawFirm(name=f"{name} Example Law", email=f"intake@{name.lower()}.example")
        for name in FIRMS
    ]
    session.add_all(firms)

    account_number = 5001
    for index, (plaintiff, firm, accounts, change) in enumerate(CASES):
        case = Case(case_number=f"PI-{1001 + index}", plaintiff_name=plaintiff)
        for product, dollars in accounts:
            case.accounts.append(
                Account(
                    account_number=f"A-{account_number}",
                    product=product,
                    balance_cents=None if dollars is None else dollars * 100,
                )
            )
            account_number += 1
        original = CaseRepresentation(
            law_firm=firms[firm], start_date=today - timedelta(days=200 + index * 11)
        )
        case.representations.append(original)
        session.add(case)
        session.flush()
        if change:
            _apply_change(session, case, original, change, firms, today, at)

    session.commit()


def _apply_change(session, case, original, change, firms, today, at) -> None:
    def log(event_type: EventType, detail: str, when: datetime) -> None:
        for account in case.accounts:
            account.events.append(
                AccountEvent(event_type=event_type, detail=detail, occurred_at=when)
            )

    original.end_date = today - timedelta(days=change.days_ago)
    original.end_reason = change.reason
    original.source = "Letter from firm"
    session.flush()  # end the old firm before the new one starts: one current firm per case

    item = WorkItem(
        representation=original,
        opened_at=at(change.days_ago, 9),
        next_action=change.next_action or "None",
        next_action_date=today - timedelta(days=change.due),
    )
    case.work_items.append(item)
    for account in case.accounts:
        account.status = AccountStatus.NO_LONGER_REPRESENTED
    log(
        EventType.STATUS_CHANGED,
        f"Active to NoLongerRepresented: {original.law_firm.name} {change.reason.value.lower()}",
        item.opened_at,
    )

    if change.new_firm is None:
        return
    new_firm = firms[change.new_firm]
    # A withdrawal leaves a gap before the next firm; a substitution does not.
    gap = 3 if change.reason is EndReason.WITHDRAWN else 0
    case.representations.append(
        CaseRepresentation(law_firm=new_firm, start_date=original.end_date + timedelta(days=gap))
    )

    if change.requested is None:
        return
    request = AcknowledgementRequest(
        law_firm=new_firm,
        status=change.status,
        requested_at=at(change.requested, 10),
        balances=balance_lines(case),
    )
    case.ack_requests.append(request)
    log(EventType.ACK_REQUESTED, f"Request sent to {new_firm.name}", request.requested_at)

    if change.status is not AckStatus.RECEIVED:
        return
    request.responded_at = at(change.responded, 14)
    request.document_name = SAMPLE_PDF.name
    request.document_path = SAMPLE_PDF.name
    log(EventType.ACK_RECEIVED, f"Signed by {new_firm.name}", request.responded_at)
    for account in case.accounts:
        account.status = AccountStatus.ACTIVE
    log(
        EventType.STATUS_CHANGED,
        "NoLongerRepresented to Active: acknowledgement received",
        request.responded_at,
    )
    item.state = WorkItemState.CLOSED
    item.closed_at = request.responded_at
    item.next_action_date = request.responded_at.date()


def reset_uploads() -> None:
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    for old in UPLOAD_DIR.glob("*.pdf"):
        old.unlink()
    shutil.copy(SAMPLE_PDF, UPLOAD_DIR)  # the document behind the already-resolved cases


def main() -> None:
    reset_uploads()
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    with SessionLocal() as session:
        seed(session)
    in_queue = sum(1 for *_, c in CASES if c and c.status is not AckStatus.RECEIVED)
    print(f"Seeded {len(CASES)} cases and {len(FIRMS)} firms; {in_queue} cases in the queue.")


if __name__ == "__main__":
    main()
