# Plan

One feature, end to end: a plaintiff's attorney changes, the change is recorded once,
every account on the case moves into the No Longer Represented queue, the new firm gets
one acknowledgement request, and a signed acknowledgement returns the accounts to Active.

## Build order

1. Models and seed
2. Record a change: service, JSON endpoint, cases list, case detail, tests
3. No Longer Represented queue
4. Acknowledgement requests, file upload, "Advance clock 7 days"
5. Weekly numbers
6. README and two-minute demo script

## Folder layout

    app/
      main.py        FastAPI app
      db.py          engine, session, foreign keys on
      models.py      the seven tables, plus the demo clock
      clock.py       "now" for the whole app, so the demo can move time
      services.py    all business rules; pages and JSON API both call these
      api.py         JSON endpoints
      pages.py       HTML pages and HTMX partials
      seed.py        fake data
      templates/     Jinja2
      static/        a little CSS on top of Pico
    samples/         a fake signed PDF to upload during the demo
    tests/
    docs/PLAN.md
    Makefile

## Design decisions

- **Rules live in one place.** Pages and the JSON API are thin callers of `services.py`.
- **Money is integer cents.** SQLite has no decimal type. A missing balance is NULL, never 0.
- **The database backs up the rules.** Partial unique indexes allow only one current firm
  and one open work item per case. The specified unique constraint on
  (case, firm, end date) cannot do this alone: SQLite treats NULL end dates as distinct.
- **One extra table, `demo_clock`.** It holds the day offset for "Advance clock 7 days".
- **A request keeps a snapshot of the balances it listed**, so later balance changes
  do not rewrite what the firm was asked to acknowledge.
- **All accounts are open.** The spec has two statuses and no "closed", so a change
  moves every account on the case.
