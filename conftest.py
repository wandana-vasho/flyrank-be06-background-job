import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest
from fastapi.testclient import TestClient

# Use a throwaway test DB, separate from jobs.db used by real runs.
os.environ.setdefault("TESTING", "1")

from app.models import Base, engine, SessionLocal
import main


@pytest.fixture(scope="function", autouse=True)
def clean_db():
    Base.metadata.create_all(bind=engine)
    yield
    Base.metadata.drop_all(bind=engine)


@pytest.fixture
def client():
    # Don't start the real background thread during API-level tests --
    # tests that need worker behavior call process_job directly instead,
    # deterministically, rather than sleeping and hoping the thread ran.
    main._worker_thread = None
    return TestClient(main.app)


@pytest.fixture
def db_session():
    session = SessionLocal()
    yield session
    session.close()
