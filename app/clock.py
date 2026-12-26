"""The app's idea of "now". Use this instead of datetime.now() so the demo can move time."""

from datetime import date, datetime, timedelta

from sqlalchemy.orm import Session

from app.models import DemoClock


def now(session: Session) -> datetime:
    clock = session.get(DemoClock, 1)
    return datetime.now() + timedelta(days=clock.offset_days if clock else 0)


def today(session: Session) -> date:
    return now(session).date()
