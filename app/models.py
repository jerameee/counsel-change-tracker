from datetime import date, datetime
from enum import StrEnum

from sqlalchemy import JSON, CheckConstraint, Enum, ForeignKey, Index, UniqueConstraint, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Product(StrEnum):
    MOVEDOCS_LIEN = "MoveDocs lien"
    OASIS_FUNDING = "Oasis funding"
    PROBATE_ADVANCE = "Probate Advance"


class AccountStatus(StrEnum):
    ACTIVE = "Active"
    NO_LONGER_REPRESENTED = "NoLongerRepresented"


class EndReason(StrEnum):
    WITHDRAWN = "Withdrawn"
    SUBSTITUTED = "Substituted"
    CASE_CLOSED = "CaseClosed"


class AckStatus(StrEnum):
    REQUESTED = "Requested"
    RECEIVED = "Received"
    REJECTED = "Rejected"
    EXPIRED = "Expired"


class EventType(StrEnum):
    STATUS_CHANGED = "StatusChanged"
    ACK_REQUESTED = "AckRequested"
    ACK_RECEIVED = "AckReceived"


class WorkItemState(StrEnum):
    OPEN = "open"
    CLOSED = "closed"


def _enum(cls: type[StrEnum]) -> Enum:
    """Store the readable value ("Active"), with a CHECK constraint."""
    return Enum(
        cls,
        native_enum=False,
        create_constraint=True,
        name=cls.__name__.lower(),
        values_callable=lambda members: [m.value for m in members],
    )


class Base(DeclarativeBase):
    type_annotation_map = {
        cls: _enum(cls)
        for cls in (Product, AccountStatus, EndReason, AckStatus, EventType, WorkItemState)
    }


class LawFirm(Base):
    __tablename__ = "law_firm"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(unique=True)
    email: Mapped[str]


class Case(Base):
    __tablename__ = "case"

    id: Mapped[int] = mapped_column(primary_key=True)
    case_number: Mapped[str] = mapped_column(unique=True)
    plaintiff_name: Mapped[str]

    accounts: Mapped[list["Account"]] = relationship(back_populates="case", order_by="Account.id")
    representations: Mapped[list["CaseRepresentation"]] = relationship(
        back_populates="case", order_by="CaseRepresentation.start_date, CaseRepresentation.id"
    )
    ack_requests: Mapped[list["AcknowledgementRequest"]] = relationship(
        back_populates="case", order_by="AcknowledgementRequest.requested_at, AcknowledgementRequest.id"
    )
    work_items: Mapped[list["WorkItem"]] = relationship(
        back_populates="case", order_by="WorkItem.id"
    )

    @property
    def current_representation(self) -> "CaseRepresentation | None":
        return next((r for r in self.representations if r.end_date is None), None)

    @property
    def open_work_item(self) -> "WorkItem | None":
        return next((w for w in self.work_items if w.state is WorkItemState.OPEN), None)

    @property
    def total_cents(self) -> int:
        """Sum of the known balances. Check missing_balances before treating it as complete."""
        return sum(a.balance_cents or 0 for a in self.accounts)

    @property
    def missing_balances(self) -> int:
        return sum(a.balance_cents is None for a in self.accounts)


class Account(Base):
    __tablename__ = "account"

    id: Mapped[int] = mapped_column(primary_key=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("case.id"), index=True)
    account_number: Mapped[str] = mapped_column(unique=True)
    product: Mapped[Product]
    balance_cents: Mapped[int | None]  # NULL means the balance is missing, not zero
    status: Mapped[AccountStatus] = mapped_column(default=AccountStatus.ACTIVE)

    case: Mapped[Case] = relationship(back_populates="accounts")
    events: Mapped[list["AccountEvent"]] = relationship(
        back_populates="account",
        order_by="AccountEvent.occurred_at.desc(), AccountEvent.id.desc()",
    )


class CaseRepresentation(Base):
    """Which firm represents the plaintiff, and when. No end date means it is current."""

    __tablename__ = "case_representation"
    __table_args__ = (
        UniqueConstraint("case_id", "law_firm_id", "end_date", name="uq_representation_change"),
        # NULL end dates never collide in the constraint above, so guard the current firm here.
        Index(
            "uq_one_current_firm_per_case",
            "case_id",
            unique=True,
            sqlite_where=text("end_date IS NULL"),
        ),
        CheckConstraint(
            "(end_date IS NULL) = (end_reason IS NULL)", name="ck_end_date_and_reason_together"
        ),
        CheckConstraint("end_date IS NULL OR end_date >= start_date", name="ck_ends_after_start"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("case.id"))
    law_firm_id: Mapped[int] = mapped_column(ForeignKey("law_firm.id"))
    start_date: Mapped[date]
    end_date: Mapped[date | None]
    end_reason: Mapped[EndReason | None]
    source: Mapped[str | None]  # how we learned of the change, e.g. "Letter from firm"

    case: Mapped[Case] = relationship(back_populates="representations")
    law_firm: Mapped[LawFirm] = relationship()


class AcknowledgementRequest(Base):
    __tablename__ = "acknowledgement_request"
    __table_args__ = (
        CheckConstraint(
            "status != 'Received' OR document_path IS NOT NULL", name="ck_received_needs_document"
        ),
        Index(
            "uq_one_waiting_request_per_case",
            "case_id",
            unique=True,
            sqlite_where=text("status = 'Requested'"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("case.id"), index=True)
    law_firm_id: Mapped[int] = mapped_column(ForeignKey("law_firm.id"))
    status: Mapped[AckStatus] = mapped_column(default=AckStatus.REQUESTED)
    requested_at: Mapped[datetime]
    responded_at: Mapped[datetime | None]
    # Balances as sent: [{"account_id", "account_number", "product", "balance_cents"}]
    balances: Mapped[list[dict]] = mapped_column(JSON)
    document_name: Mapped[str | None]
    document_path: Mapped[str | None]  # file name inside UPLOAD_DIR

    case: Mapped[Case] = relationship(back_populates="ack_requests")
    law_firm: Mapped[LawFirm] = relationship()


class AccountEvent(Base):
    __tablename__ = "account_event"

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("account.id"), index=True)
    event_type: Mapped[EventType]
    detail: Mapped[str]
    occurred_at: Mapped[datetime]

    account: Mapped[Account] = relationship(back_populates="events")


class WorkItem(Base):
    """A case's place in the No Longer Represented queue."""

    __tablename__ = "work_item"
    __table_args__ = (
        Index(
            "uq_one_open_work_item_per_case",
            "case_id",
            unique=True,
            sqlite_where=text("state = 'open'"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("case.id"))
    representation_id: Mapped[int] = mapped_column(ForeignKey("case_representation.id"))
    state: Mapped[WorkItemState] = mapped_column(default=WorkItemState.OPEN)
    opened_at: Mapped[datetime]
    closed_at: Mapped[datetime | None]
    next_action: Mapped[str]
    next_action_date: Mapped[date]

    case: Mapped[Case] = relationship(back_populates="work_items")
    representation: Mapped[CaseRepresentation] = relationship()  # the change that opened it


class DemoClock(Base):
    """Demo only: one row holding how far "Advance clock 7 days" has moved time."""

    __tablename__ = "demo_clock"

    id: Mapped[int] = mapped_column(primary_key=True)
    offset_days: Mapped[int] = mapped_column(default=0)
