from __future__ import annotations

import os
import uuid

import pytest

from tally.store import Store

PG_URL = os.environ.get("TALLY_TEST_POSTGRES_URL")

backends = ["sqlite"] + (["postgres"] if PG_URL else [])


@pytest.fixture(params=backends)
def store(request, tmp_path):
    if request.param == "sqlite":
        s = Store(f"sqlite://{tmp_path}/tally.db")
        s.migrate()
        yield s
        return
    import psycopg

    schema = "t_" + uuid.uuid4().hex[:10]
    with psycopg.connect(PG_URL, autocommit=True) as conn:
        conn.execute(f"CREATE SCHEMA {schema}")
    sep = "&" if "?" in PG_URL else "?"
    s = Store(f"{PG_URL}{sep}options=-csearch_path%3D{schema}")
    s.migrate()
    s.migrate()  # idempotent
    yield s
    with psycopg.connect(PG_URL, autocommit=True) as conn:
        conn.execute(f"DROP SCHEMA {schema} CASCADE")
