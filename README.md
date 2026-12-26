# Counsel Change Tracker

A small, runnable web demo of one feature for a lien and pre-settlement funding servicer.

When a plaintiff's attorney withdraws or is replaced, every open lien and funding on that case
is at risk until the new firm acknowledges it. This demo records the change once, moves every
account on the case into a work queue, sends the new firm one request, and returns the accounts
to Active when the signed acknowledgement is attached.

![The No Longer Represented queue](docs/queue.png)

All names, firms and balances are fake. No email is sent.

## Run it

You need `make` and either [uv](https://docs.astral.sh/uv/) or Python 3.12. If you have uv, it
downloads Python 3.12 for you. The pages load their styling and HTMX from a CDN, so stay online.

    make seed
    make run

Then open <http://127.0.0.1:8000>. Press Ctrl+C to stop. Run `make seed` again at any time to
reset the data; it also deletes any documents uploaded during a demo.

If port 8000 is busy, use another: `make run PORT=8001`. Run the tests with `make test`.

## Two-minute demo

Run `make seed` first, so the dates and the queue start fresh.

1. **Open the case.** On **Cases**, open **PI-1001**. It has one firm and three active accounts
   worth $95,650.
2. **Record the withdrawal.** Leave the form as it is (Withdrawn, today, no new firm) and click
   **Record change**. All three accounts move to No Longer Represented, and each timeline shows
   the event.
3. **See it in the queue.** Click **View the queue**. PI-1001 is at the top because it has the
   most money at risk. The next action is "Find new firm".
4. **Record the new firm.** Open PI-1001 again, choose any **New firm** and click
   **Record change**. The case keeps its one work item, and the next action becomes "Send
   acknowledgement request".
5. **Send one request.** Click **Acknowledgement request**. It is already filled in with every
   balance on the case. Click **Send request**.
6. **Attach the signed document.** Choose `samples/signed-acknowledgement.pdf`, leave
   **Received** selected and click **Record response**. All three accounts return to Active and
   the case leaves the queue.
7. **Close on the numbers.** Open **Weekly numbers**: cases entering the queue, median days to a
   new acknowledgement, and balance at risk now.

If there is time:

- On **Queue**, click **Advance clock 7 days**. PI-1005's unanswered request expires and its next
  action becomes "Follow up with new firm".
- Open **PI-1003** and its acknowledgement request. Sending is blocked because one balance is
  missing.
- Open **PI-1002** in two tabs and record the same withdrawal in both. The second is refused as a
  duplicate.

## API

The pages and the JSON endpoints call the same rules. Try them at <http://127.0.0.1:8000/docs>.

| Endpoint | What it does |
|---|---|
| `POST /cases/{case_id}/representation-changes` | Record a change. A duplicate returns 409 with the existing change id |
| `GET /work-queue/no-longer-represented` | The queue, by balance at risk, then days since change |
| `POST /cases/{case_id}/acknowledgement-requests` | Send the new firm one request listing every balance |
| `PATCH /acknowledgement-requests/{request_id}` | Record the response, with the signed PDF as a file upload |
| `GET /accounts/{account_id}/timeline` | Account events, newest first |

## How it is built

Python 3.12, FastAPI, SQLAlchemy 2 on SQLite, Jinja2 and HTMX. There is no JavaScript build step.
All the business rules are in [`app/services.py`](app/services.py); the pages and the API are thin
layers over it.

- **A change is all or nothing.** The firm, account statuses, events and work item are saved in
  one transaction.
- **The database backs up the rules.** Constraints block duplicate changes, a second current firm,
  a second open work item, and a Received acknowledgement with no document.
- **Logs hold ids only,** never plaintiff names or balances.

The folder layout and design decisions are in [`docs/PLAN.md`](docs/PLAN.md).

## Demo limits

- No sign-in, no real email and no deployment.
- "Advance clock 7 days" stands in for a daily scheduled job.
- A follow-up is the next action on the case's work item, not a separate task.
- A rejected response shows on the request page, not on the account timeline.
