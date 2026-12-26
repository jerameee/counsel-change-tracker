import os
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parent.parent
DATABASE_URL = os.environ.get("DATABASE_URL", f"sqlite:///{ROOT / 'demo.db'}")

UPLOAD_DIR = Path(os.environ.get("UPLOAD_DIR", ROOT / "uploads"))


@event.listens_for(Engine, "connect")
def _enable_foreign_keys(dbapi_connection, _record):
    # SQLite ignores foreign keys unless each connection asks for them.
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


# hide_parameters keeps names and balances out of any logged database error.
engine = create_engine(
    DATABASE_URL, connect_args={"check_same_thread": False}, hide_parameters=True
)
SessionLocal = sessionmaker(engine, expire_on_commit=False)


def get_session():
    with SessionLocal() as session:
        yield session
