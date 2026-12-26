from datetime import date, datetime, timedelta

from sqlalchemy import select

from app import services
from app.models import Case, EndReason
from app.seed import seed


def test_seeded_numbers(client, session):
    seed(session)
    numbers = services.weekly_numbers(session)
    assert len(numbers.weeks) == 8
    assert sum(w.entered for w in numbers.weeks) == 7
    assert all(w.start.weekday() == 0 for w in numbers.weeks)
    assert numbers.median_days == 9  # 8, 9 and 11 days
    assert numbers.acknowledged == 3
    assert numbers.cases_at_risk == 4
    assert numbers.missing_balances == 1
    queue = services.list_queue(session)
    assert numbers.balance_at_risk_cents == sum(r.balance_at_risk_cents for r in queue)
    assert "$199,000.00" in client.get("/weekly").text


def test_a_new_change_counts_this_week_and_its_response_moves_the_median(session, case):
    left = date.today() - timedelta(days=20)
    services.record_change(
        session, case.id, effective_date=left, ending_firm_id=1,
        end_reason=EndReason.SUBSTITUTED, new_firm_id=2,
    )
    numbers = services.weekly_numbers(session)
    assert numbers.weeks[-1].entered == 1
    assert numbers.median_days is None

    request = services.send_request(session, case.id)
    services.record_response(
        session, request.id, services.AckStatus.RECEIVED, services.Document("a.pdf", b"%PDF-1")
    )
    numbers = services.weekly_numbers(session)
    assert numbers.median_days == 20
    assert numbers.balance_at_risk_cents == 0


def test_changes_older_than_the_chart_are_left_out(session):
    seed(session)
    item = session.scalars(select(Case)).all()[5].open_work_item
    item.opened_at = datetime.now() - timedelta(weeks=9)
    session.commit()
    assert sum(w.entered for w in services.weekly_numbers(session).weeks) == 6


def test_empty_database(client, session):
    page = client.get("/weekly")
    assert page.status_code == 200
    assert "None yet" in page.text
