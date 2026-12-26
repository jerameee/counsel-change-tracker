from datetime import date

import pytest
from sqlalchemy import select

from app import services
from app.models import Account, Case
from app.seed import seed

URL = "/work-queue/no-longer-represented"


@pytest.fixture
def seeded(session):
    seed(session)
    return session


def numbers(client):
    return [row["case_number"] for row in client.get(URL).json()]


def test_sorted_by_balance_at_risk(client, seeded):
    rows = client.get(URL).json()
    assert [r["case_number"] for r in rows] == ["PI-1006", "PI-1004", "PI-1005", "PI-1003"]
    assert [r["days_since_change"] for r in rows] == [30, 9, 15, 3]
    assert rows[0]["balance_at_risk_cents"] == 7_945_000


def test_equal_balances_sort_by_days_since_change(client, seeded):
    for account in seeded.scalars(select(Account)):
        account.balance_cents = 0
    seeded.commit()
    assert numbers(client) == ["PI-1006", "PI-1005", "PI-1004", "PI-1003"]


def test_rows_show_contact_next_action_and_gaps(client, seeded):
    rows = {r["case_number"]: r for r in client.get(URL).json()}
    no_firm = rows["PI-1004"]
    assert no_firm["current_firm"] is None
    assert no_firm["last_contact"] is None
    assert no_firm["next_action"] == services.FIND_NEW_FIRM
    assert no_firm["overdue"] is True
    assert rows["PI-1005"]["last_contact"] is not None
    assert rows["PI-1005"]["overdue"] is False
    assert rows["PI-1003"]["missing_balances"] == 1


def test_demo_case_goes_to_the_top_when_a_withdrawal_is_recorded(client, seeded):
    demo = seeded.scalar(select(Case).where(Case.case_number == "PI-1001"))
    services.record_change(
        seeded,
        demo.id,
        effective_date=date.today(),
        ending_firm_id=demo.current_representation.law_firm_id,
        end_reason=services.EndReason.WITHDRAWN,
    )
    assert numbers(client)[0] == "PI-1001"
    page = client.get("/queue").text
    assert page.index("PI-1001") < page.index("PI-1006")


def test_empty_queue(client, session):
    assert client.get(URL).json() == []
    assert "The queue is empty" in client.get("/queue").text
