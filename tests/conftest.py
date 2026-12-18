"""Shared test fixtures. Tests run on in-memory SQLite and need no API keys."""
import os

os.environ.setdefault("GOOGLE_API_KEY", "test-dummy-key")
os.environ.setdefault("TOKEN_ENCRYPTION_KEY", "")

import pytest  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from app.db import models  # noqa: E402,F401  (register tables)
from app.db.database import Base  # noqa: E402


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, autoflush=False)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()
