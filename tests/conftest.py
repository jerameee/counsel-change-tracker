from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import db
from app.db import get_session
from app.main import app
from app.models import Account, Base, Case, CaseRepresentation, LawFirm, Product


@pytest.fixture
def make_session(tmp_path):
    """Sessions on a throwaway database file, so tests never touch demo.db."""
    engine = create_engine(
        f"sqlite:///{tmp_path / 'test.db'}", connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    yield sessionmaker(engine, expire_on_commit=False)
    engine.dispose()


@pytest.fixture(autouse=True)
def upload_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "UPLOAD_DIR", tmp_path / "uploads")
    return db.UPLOAD_DIR


@pytest.fixture
def session(make_session):
    with make_session() as session:
        yield session


@pytest.fixture
def client(make_session):
    def override():
        with make_session() as session:
            yield session

    app.dependency_overrides[get_session] = override
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture
def case(session):
    """A case with two open accounts. Firm 1 is current; firms 2 and 3 are available."""
    session.add_all(LawFirm(id=i, name=f"Firm {i}", email=f"f{i}@firm.example") for i in (1, 2, 3))
    session.flush()
    case = Case(
        case_number="PI-1",
        plaintiff_name="Avery Example",
        accounts=[
            Account(account_number="A-1", product=Product.MOVEDOCS_LIEN, balance_cents=123_456),
            Account(account_number="A-2", product=Product.OASIS_FUNDING, balance_cents=654_321),
        ],
        representations=[
            CaseRepresentation(law_firm_id=1, start_date=date.today() - timedelta(days=100))
        ],
    )
    session.add(case)
    session.commit()
    return case
