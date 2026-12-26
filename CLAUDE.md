# Goal

Build a small, runnable web demo of one feature for a lien and pre-settlement funding servicer: when a plaintiff’s attorney withdraws or is replaced, record the change once on the case, move every open account on that case into a No Longer Represented work queue, send the new firm one acknowledgement request, and return the accounts to active once a signed acknowledgement is attached.

The audience is a hiring manager. It must start with one command, open in a browser, and tell the story in about two minutes. Favor clarity and a clean UI over completeness.

## Stack

- Python 3.12, FastAPI, SQLAlchemy 2 with SQLite (a single demo.db file).
- Server-rendered pages with Jinja2 templates and HTMX for in-page updates. No separate JavaScript build step.
- Simple CSS (Pico.css from a CDN is fine).
- pytest for tests, using FastAPI’s TestClient.
- A seed script that creates fake data. No real names, firms or balances.
- Run with make run (or uvicorn app.main:app --reload). Reset data with make seed.

## Domain terms

- Case: one plaintiff’s injury matter. Accounts hang off it.
- Account: a lien or a funding on a case, with a product (MoveDocs lien, Oasis funding, Probate Advance), a balance due and a status (Active or NoLongerRepresented).
- Law firm: a plaintiff’s attorney firm.
- Representation: which firm represents the plaintiff on a case, with a start date, an end date and an end reason (Withdrawn, Substituted, CaseClosed).
- Acknowledgement request: one request to the new firm listing every balance on the case. Status is Requested, Received, Rejected or Expired.

## Data model

Tables: LawFirm, Case, Account, CaseRepresentation, AcknowledgementRequest, AccountEvent, WorkItem.

- CaseRepresentation has a unique constraint on (case_id, law_firm_id, end_date).
- AccountEvent logs StatusChanged, AckRequested and AckReceived per account, newest first on the timeline.
- WorkItem is one per case in the queue, with next_action_date and an open or closed state.

## Seed data

About 12 fake cases, 2 to 4 accounts each across the three products, 6 fake firms. Put 4 cases already in the queue at different ages (3, 9, 15 and 30 days since the change) so the queue sorting shows. Include one case with a withdrawal and no new firm yet.

## Screens

1. Cases list, with search by case number and a status badge.
2. Case detail: current firm, accounts and balances, an account timeline, and a “Record attorney change” form (ending firm, end reason, effective date, new firm or none, source).
3. No Longer Represented queue: one row per case showing total balance at risk, days since change, last contact and next action date. Sorted by balance at risk, then days since change.
4. Acknowledgement request: pre-filled from current balances, a Send button, and a “Record response” step with a file upload (any PDF is fine) that marks it Received or Rejected.
5. Weekly numbers: cases entering the queue, median days to a new acknowledgement, balance at risk now. Simple numbers or a small bar chart.

## API

Keep JSON endpoints alongside the pages so the API sketch is real:

- POST /cases/{case_id}/representation-changes
- GET /work-queue/no-longer-represented
- POST /cases/{case_id}/acknowledgement-requests
- PATCH /acknowledgement-requests/{request_id}
- GET /accounts/{account_id}/timeline

FastAPI’s /docs page should show them.

## Rules

- Recording a change is one transaction: representation row, account status changes, events and work item, or nothing.
- A duplicate (same case, firm and end date) returns 409 with the existing change id, and the page shows a clear message.
- An acknowledgement request can’t be sent while any account balance is missing.
- A request with no response after 7 days creates a follow-up task. For the demo, add a “Advance clock 7 days” button on the queue page instead of a scheduler.
- Status can’t return to Active without an attached document.
- Never write plaintiff names or balances to logs.

## Out of scope

The AI story that reads withdrawal letters. If time allows at the end, add a stub: paste letter text, and a rule-based parser proposes case, old firm, new firm and effective date, shows the text it used, and waits for a person to confirm. Label it clearly as a stub. No sign-in, no real email, no deployment.

## Done when

- These pass as pytest tests: recording a change on a case with two open accounts moves both to NoLongerRepresented, logs one event per account and creates one work item; a duplicate returns 409; a request with a missing balance is refused; a response with no document is refused; a received acknowledgement returns every account to Active and closes the work item.
- `make seed` then `make run` works from a clean clone, and the README has the steps and a two-minute demo script.
- The demo script walks this path: open a case, record a withdrawal, see it appear at the top of the queue, record the new firm, send one acknowledgement request, attach the signed document, and watch the accounts return to Active.

## How to work

Start by writing a short plan and the folder layout, then build in this order: models and seed, story 1 with its tests, the queue, acknowledgement requests, weekly numbers, README.

Commit after each step is complete, once its tests pass.
