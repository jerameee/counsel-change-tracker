import logging
from datetime import date, timedelta

import pytest
from sqlalchemy import select

from app import services
from app.main import DropQueryString
from app.models import (
    AccountEvent,
    AccountStatus,
    AckStatus,
    AcknowledgementRequest,
    CaseRepresentation,
    EndReason,
    EventType,
    WorkItem,
)

TODAY = date.today()


def withdrawal(**overrides):
    body = {
        "ending_firm_id": 1,
        "end_reason": "Withdrawn",
        "effective_date": TODAY.isoformat(),
        "source": "Letter from firm",
    }
    return body | overrides


def post(client, case, body):
    return client.post(f"/cases/{case.id}/representation-changes", json=body)


def statuses(session, case):
    session.expire_all()
    return {a.status for a in case.accounts}


def test_change_moves_accounts_logs_events_and_opens_one_work_item(client, session, case):
    response = post(client, case, withdrawal())

    assert response.status_code == 201
    assert response.json()["accounts_moved"] == 2
    assert statuses(session, case) == {AccountStatus.NO_LONGER_REPRESENTED}
    for account in case.accounts:
        assert [e.event_type for e in account.events] == [EventType.STATUS_CHANGED]
    items = session.scalars(select(WorkItem)).all()
    assert [i.id for i in items] == [response.json()["work_item_id"]]
    assert items[0].next_action == services.FIND_NEW_FIRM


def test_duplicate_returns_409_with_the_existing_change_id(client, session, case):
    first = post(client, case, withdrawal()).json()
    response = post(client, case, withdrawal())

    assert response.status_code == 409
    assert response.json()["existing_change_id"] == first["change_id"]
    assert len(session.scalars(select(AccountEvent)).all()) == 2
    assert len(session.scalars(select(WorkItem)).all()) == 1


def test_duplicate_caught_by_the_database_is_also_a_409(client, session, case, monkeypatch):
    """Two people submit at once: the check misses it and the constraint does not."""
    earlier = CaseRepresentation(
        case_id=case.id, law_firm_id=1, start_date=TODAY - timedelta(days=200),
        end_date=TODAY, end_reason="Withdrawn",
    )
    session.add(earlier)
    session.commit()
    real, calls = services._find_change, []

    def miss_the_first_time(*args):
        calls.append(args)
        return None if len(calls) == 1 else real(*args)

    monkeypatch.setattr(services, "_find_change", miss_the_first_time)
    response = post(client, case, withdrawal())

    assert response.status_code == 409
    assert response.json()["existing_change_id"] == earlier.id
    assert statuses(session, case) == {AccountStatus.ACTIVE}


def test_a_failure_part_way_saves_nothing(session, case, monkeypatch):
    def fail(*_args):
        raise RuntimeError("boom")

    monkeypatch.setattr(services, "_set_next_action", fail)
    with pytest.raises(RuntimeError):
        services.record_change(
            session,
            case.id,
            effective_date=TODAY,
            ending_firm_id=1,
            end_reason=EndReason.WITHDRAWN,
        )

    assert statuses(session, case) == {AccountStatus.ACTIVE}
    assert case.current_representation.law_firm_id == 1
    assert session.scalars(select(AccountEvent)).all() == []
    assert session.scalars(select(WorkItem)).all() == []


def test_new_firm_after_a_withdrawal_updates_the_same_work_item(client, session, case):
    withdrawn = post(client, case, withdrawal()).json()
    new_firm = {"new_firm_id": 2, "effective_date": TODAY.isoformat()}
    response = post(client, case, new_firm)

    assert response.status_code == 201
    assert response.json()["work_item_id"] == withdrawn["work_item_id"]
    assert statuses(session, case) == {AccountStatus.NO_LONGER_REPRESENTED}
    assert case.current_representation.law_firm_id == 2
    assert case.open_work_item.next_action == services.SEND_REQUEST
    assert post(client, case, new_firm).status_code == 409


def test_substitution_ends_one_firm_and_starts_the_next(client, session, case):
    response = post(client, case, withdrawal(end_reason="Substituted", new_firm_id=2))

    assert response.status_code == 201
    assert statuses(session, case) == {AccountStatus.NO_LONGER_REPRESENTED}
    assert case.current_representation.law_firm_id == 2
    assert case.open_work_item.next_action == services.SEND_REQUEST


def test_second_change_while_queued_keeps_one_item_and_expires_the_request(client, session, case):
    post(client, case, withdrawal(end_reason="Substituted", new_firm_id=2))
    session.add(
        AcknowledgementRequest(
            case_id=case.id, law_firm_id=2, requested_at=services.clock.now(session), balances=[]
        )
    )
    session.commit()
    response = post(client, case, withdrawal(ending_firm_id=2))

    assert response.status_code == 201
    assert response.json()["accounts_moved"] == 0
    assert len(session.scalars(select(WorkItem)).all()) == 1
    session.expire_all()
    assert case.ack_requests[0].status is AckStatus.EXPIRED


@pytest.mark.parametrize(
    "overrides",
    [
        {"ending_firm_id": 2},
        {"ending_firm_id": 99},
        {"end_reason": None},
        {"end_reason": "Substituted"},
        {"end_reason": "CaseClosed", "new_firm_id": 2},
        {"new_firm_id": 1},
        {"effective_date": (TODAY + timedelta(days=1)).isoformat()},
        {"effective_date": (TODAY - timedelta(days=101)).isoformat()},
        {"ending_firm_id": None, "new_firm_id": 2},
        {"ending_firm_id": None},
    ],
)
def test_invalid_changes_are_refused(client, session, case, overrides):
    assert post(client, case, withdrawal(**overrides)).status_code == 422
    assert statuses(session, case) == {AccountStatus.ACTIVE}


def test_unknown_case_is_404(client, session):
    response = client.post("/cases/99/representation-changes", json=withdrawal())
    assert response.status_code == 404


def test_timeline_is_newest_first(client, session, case):
    account = case.accounts[0]
    now = services.clock.now(session)
    for days, detail in [(2, "older"), (1, "newer")]:
        account.events.append(
            AccountEvent(
                event_type=EventType.STATUS_CHANGED,
                detail=detail,
                occurred_at=now - timedelta(days=days),
            )
        )
    session.commit()
    events = client.get(f"/accounts/{account.id}/timeline").json()["events"]
    assert [e["detail"] for e in events] == ["newer", "older"]


def test_pages_show_the_change_and_the_duplicate_message(client, case):
    assert "PI-1" in client.get("/cases").text
    assert "No cases match" in client.get("/cases?q=zzz", headers={"HX-Request": "true"}).text
    assert "Record attorney change" in client.get(f"/cases/{case.id}").text

    form = withdrawal(new_firm_id="")
    url = f"/cases/{case.id}/attorney-change"
    first = client.post(url, data=form)
    assert first.status_code == 200
    assert "2 accounts moved to No Longer Represented" in first.text
    assert "Record new firm" in first.text

    again = client.post(url, data=form)
    assert again.status_code == 409
    assert "already recorded (change #" in again.text


def test_logs_leave_out_names_balances_and_search_text(client, case, caplog):
    caplog.set_level(logging.DEBUG)
    post(client, case, withdrawal())
    ours = " ".join(r.getMessage() for r in caplog.records if r.name == "app")
    assert "change_id=" in ours
    for private in ("Avery", "1234", "6543"):
        assert private not in caplog.text

    record = logging.LogRecord(
        "uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1", "GET", "/cases?q=Avery", "1.1", 200), None,
    )
    DropQueryString().filter(record)
    assert "Avery" not in record.getMessage()
