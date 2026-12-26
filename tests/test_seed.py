from datetime import date, datetime

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.models import (
    AccountStatus,
    AckStatus,
    AcknowledgementRequest,
    Case,
    CaseRepresentation,
    LawFirm,
    Product,
    WorkItem,
    WorkItemState,
)
from app.seed import seed


@pytest.fixture
def seeded(session):
    seed(session)
    session.expire_all()
    return session


def open_items(session):
    return session.scalars(select(WorkItem).where(WorkItem.state == WorkItemState.OPEN)).all()


def total(case):
    return sum(a.balance_cents or 0 for a in case.accounts)


def test_seed_shape(seeded):
    cases = seeded.scalars(select(Case)).all()
    assert len(cases) == 12
    assert seeded.scalar(select(func.count()).select_from(LawFirm)) == 6
    assert all(2 <= len(c.accounts) <= 4 for c in cases)
    assert {a.product for c in cases for a in c.accounts} == set(Product)


def test_queue_ages_and_the_case_with_no_new_firm(seeded):
    items = open_items(seeded)
    ages = sorted((date.today() - i.representation.end_date).days for i in items)
    assert ages == [3, 9, 15, 30]
    no_firm = [i for i in items if all(r.end_date for r in i.case.representations)]
    assert len(no_firm) == 1


def test_account_status_matches_the_queue(seeded):
    queued = {i.case_id for i in open_items(seeded)}
    for case in seeded.scalars(select(Case)):
        expected = (
            AccountStatus.NO_LONGER_REPRESENTED if case.id in queued else AccountStatus.ACTIVE
        )
        assert {a.status for a in case.accounts} == {expected}


def test_demo_case_will_top_the_queue(seeded):
    demo = seeded.scalar(select(Case).where(Case.case_number == "PI-1001"))
    assert total(demo) > max(total(i.case) for i in open_items(seeded))


def test_database_allows_one_open_work_item_per_case(seeded):
    item = open_items(seeded)[0]
    seeded.add(
        WorkItem(
            case_id=item.case_id,
            representation_id=item.representation_id,
            opened_at=datetime.now(),
            next_action="Duplicate",
            next_action_date=date.today(),
        )
    )
    with pytest.raises(IntegrityError):
        seeded.flush()


def test_database_allows_one_current_firm_per_case(seeded):
    seeded.add(CaseRepresentation(case_id=1, law_firm_id=2, start_date=date.today()))
    with pytest.raises(IntegrityError):
        seeded.flush()


def test_database_refuses_received_without_a_document(seeded):
    request = seeded.scalar(
        select(AcknowledgementRequest).where(AcknowledgementRequest.status == AckStatus.REQUESTED)
    )
    request.status = AckStatus.RECEIVED
    with pytest.raises(IntegrityError):
        seeded.flush()


def test_foreign_keys_are_enforced(seeded):
    seeded.add(CaseRepresentation(case_id=999, law_firm_id=1, start_date=date.today()))
    with pytest.raises(IntegrityError):
        seeded.flush()
