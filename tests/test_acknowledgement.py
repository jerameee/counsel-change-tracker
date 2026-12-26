from datetime import date, timedelta

import pytest
from sqlalchemy import select

from app import services
from app.models import (
    AccountStatus,
    AckStatus,
    AcknowledgementRequest,
    EndReason,
    EventType,
    WorkItemState,
)

PDF = ("signed.pdf", b"%PDF-1.4 fake", "application/pdf")


def change(session, case, **values):
    services.record_change(session, case.id, effective_date=date.today(), **values)


@pytest.fixture
def queued(session, case):
    """Firm 1 was replaced by firm 2, so the case is in the queue."""
    change(
        session, case, ending_firm_id=1, end_reason=EndReason.SUBSTITUTED, new_firm_id=2
    )
    return case


def send(client, case):
    return client.post(f"/cases/{case.id}/acknowledgement-requests")


def respond(client, request_id, status="Received", document=PDF):
    files = {"document": document} if document else None
    return client.patch(
        f"/acknowledgement-requests/{request_id}", data={"status": status}, files=files
    )


def reload(session, case):
    session.expire_all()
    return case


def assert_still_queued(session, case):
    reload(session, case)
    assert {a.status for a in case.accounts} == {AccountStatus.NO_LONGER_REPRESENTED}
    assert case.open_work_item is not None


def test_one_request_lists_every_balance(client, session, queued):
    response = send(client, queued)
    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "Requested"
    assert body["law_firm_id"] == 2
    assert [b["balance_cents"] for b in body["balances"]] == [123_456, 654_321]
    reload(session, queued)
    for account in queued.accounts:
        assert account.events[0].event_type is EventType.ACK_REQUESTED
    assert queued.open_work_item.next_action == services.AWAIT_RESPONSE
    assert queued.open_work_item.next_action_date == date.today() + timedelta(days=7)


def test_missing_balance_is_refused(client, session, queued):
    queued.accounts[0].balance_cents = None
    session.commit()
    response = send(client, queued)
    assert response.status_code == 422
    assert "A-1" in response.json()["detail"]
    assert session.scalars(select(AcknowledgementRequest)).all() == []
    assert "disabled" in client.get(f"/cases/{queued.id}/acknowledgement").text


def test_second_request_while_one_is_waiting_is_refused(client, session, queued):
    send(client, queued)
    assert send(client, queued).status_code == 409


def test_request_needs_a_queued_case_with_a_firm(client, session, case):
    assert send(client, case).status_code == 422
    change(session, case, ending_firm_id=1, end_reason=EndReason.WITHDRAWN)
    assert send(client, case).status_code == 422


def test_received_returns_accounts_to_active_and_closes_the_work_item(
    client, session, queued, upload_dir
):
    request_id = send(client, queued).json()["id"]
    response = respond(client, request_id)

    assert response.status_code == 200
    assert response.json()["status"] == "Received"
    reload(session, queued)
    assert {a.status for a in queued.accounts} == {AccountStatus.ACTIVE}
    assert [w.state for w in queued.work_items] == [WorkItemState.CLOSED]
    for account in queued.accounts:
        assert [e.event_type for e in account.events] == [
            EventType.STATUS_CHANGED,
            EventType.ACK_RECEIVED,
            EventType.ACK_REQUESTED,
            EventType.STATUS_CHANGED,
        ]
    assert len(list(upload_dir.iterdir())) == 1
    document = client.get(f"/acknowledgement-requests/{request_id}/document")
    assert document.content == PDF[1]
    assert client.get("/work-queue/no-longer-represented").json() == []


@pytest.mark.parametrize("status", ["Received", "Rejected"])
@pytest.mark.parametrize(
    "document",
    [None, ("empty.pdf", b"", "application/pdf"), ("note.pdf", b"hello", "application/pdf")],
)
def test_response_without_a_pdf_is_refused(client, session, queued, status, document):
    request_id = send(client, queued).json()["id"]
    assert respond(client, request_id, status, document).status_code == 422
    assert_still_queued(session, queued)
    assert queued.ack_requests[0].status is AckStatus.REQUESTED


def test_rejected_keeps_the_case_queued_and_allows_a_new_request(client, session, queued):
    request_id = send(client, queued).json()["id"]
    assert respond(client, request_id, "Rejected").status_code == 200
    assert_still_queued(session, queued)
    assert queued.open_work_item.next_action == services.RESOLVE_REJECTION
    assert respond(client, request_id).status_code == 409
    assert send(client, queued).status_code == 201


def test_a_failed_save_changes_nothing_and_leaves_no_file(
    client, session, queued, upload_dir, monkeypatch
):
    request_id = send(client, queued).json()["id"]

    def fail(*_args):
        raise RuntimeError("boom")

    monkeypatch.setattr(services, "_return_to_active", fail)
    with pytest.raises(RuntimeError):
        services.record_response(
            session, request_id, AckStatus.RECEIVED, services.Document("a.pdf", b"%PDF-")
        )
    assert_still_queued(session, queued)
    assert list(upload_dir.iterdir()) == []


def test_seven_days_without_a_response_creates_a_follow_up(client, session, queued):
    request_id = send(client, queued).json()["id"]
    assert services.advance_clock(session, days=6) == 0
    assert services.advance_clock(session, days=1) == 1
    reload(session, queued)
    assert queued.ack_requests[0].status is AckStatus.EXPIRED
    assert queued.open_work_item.next_action == services.FOLLOW_UP
    # A late signed response still counts.
    assert respond(client, request_id).status_code == 200
    assert reload(session, queued).open_work_item is None


def test_a_firm_that_has_left_cannot_answer(client, session, queued):
    request_id = send(client, queued).json()["id"]
    change(
        session, queued, ending_firm_id=2, end_reason=EndReason.SUBSTITUTED, new_firm_id=3
    )
    assert respond(client, request_id).status_code == 409
    assert_still_queued(session, queued)


def test_pages_walk_the_whole_story(client, session, queued):
    url = f"/cases/{queued.id}/acknowledgement"
    assert "Send request" in client.get(url).text
    sent = client.post(url)
    assert "One request sent to Firm 2, listing 2 balances." in sent.text
    request_id = reload(session, queued).ack_requests[0].id
    answer = f"/acknowledgement-requests/{request_id}/response"
    refused = client.post(answer, data={"status": "Received"})
    assert refused.status_code == 422
    assert "Attach the signed document" in refused.text
    done = client.post(answer, data={"status": "Received"}, files={"document": PDF})
    assert "2 accounts returned to Active" in done.text
    moved = client.post("/queue/advance-clock")
    assert "Clock moved forward 7 days" in moved.text


def test_case_page_shows_the_newest_event_first_right_after_a_change(client, session, queued):
    respond(client, send(client, queued).json()["id"])
    form = {
        "ending_firm_id": 2,
        "end_reason": "Withdrawn",
        "effective_date": date.today().isoformat(),
    }
    page = client.post(f"/cases/{queued.id}/attorney-change", data=form).text
    assert page.index("Firm 2, Withdrawn") < page.index("Signed by Firm 2")
