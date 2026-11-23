"""PostgreSQL (Amazon RDS) access.

One connection pool for the whole app, created on first use from settings.database_url.

    from app.db import fetch_one, fetch_all, execute

    doc = fetch_one("SELECT * FROM documents WHERE doc_id = %s", ("NB-POL-001",))
    docs = fetch_all("SELECT doc_id, title FROM documents WHERE status = %s", ("ready",))
    execute("UPDATE documents SET status = %s WHERE doc_id = %s", ("ready", "NB-POL-001"))

Always pass values as parameters (%s), never with f-strings — that is what prevents SQL injection.

"""
"""
`db.py` doesn't create any tables. It only lets the rest of your code **talk to** the database. Building the tables is a separate step that we haven't done yet.

### What `db.py` does

Think of RDS as a building. `db.py` is the **door and the hallway**, and the rooms (tables) haven't been built yet.

| Function | What it does in plain words |
|---|---|
| `get_pool()` | Opens a few connections to RDS once, using your `DATABASE_URL`, and keeps them ready so each query doesn't have to log in again |
| `fetch_one(sql)` | Runs a query and gives back **one row** |
| `fetch_all(sql)` | Runs a query and gives back **all rows** |
| `execute(sql)` | Runs an INSERT, UPDATE or DELETE and tells you how many rows changed |
| `get_connection()` | Borrows one connection for several steps that must succeed or fail together |
| `run_sql_file(path)` | Runs a whole `.sql` file. `init_db.py` will use it to build the tables |
| `check_connection()` | Asks "is the database alive?" and returns True or False |
| `close_pool()` | Hangs up all connections when the app stops |

Later, files like `memory.py` and `main.py` will import these functions. They won't connect to Postgres themselves.


infra/schema.sql    →  the blueprint (what the tables look like)     
app/db.py           →  the connection (how code talks to RDS)         
scripts/init_db.py  →  runs the blueprint for real, creating tables   
```



"""

from functools import lru_cache
from pathlib import Path
from typing import Any

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from app.config import get_settings


@lru_cache # once we extablish the connection we do not need to run this function again, we can just get the connection from the saved cache
def get_pool() -> ConnectionPool:
    """Create the pool once and reuse it everywhere."""
    settings = get_settings()
    if not settings.database_url:
        raise RuntimeError("DATABASE_URL is not set in .env")

    return ConnectionPool(
        conninfo=settings.database_url,          # includes ?sslmode=require
        min_size=1,
        max_size=5,                              # db.t4g.micro has a small connection limit
        kwargs={"row_factory": dict_row, "connect_timeout": 10},  # rows come back as dicts
        check=ConnectionPool.check_connection,   # replace connections RDS has dropped while idle
        open=True,
        name="northwind",
    )


def get_connection():
    """Borrow a connection: `with get_connection() as conn: ...`

    Commits when the block finishes, rolls back if it raises, then returns the
    connection to the pool. Use this when several statements must succeed or fail together.
    """
    return get_pool().connection()


def fetch_one(sql: str, params: tuple | dict | None = None) -> dict[str, Any] | None:
    """Run a query and return the first row as a dict, or None."""
    with get_connection() as conn:
        return conn.execute(sql, params).fetchone()


def fetch_all(sql: str, params: tuple | dict | None = None) -> list[dict[str, Any]]:
    """Run a query and return every row as a list of dicts."""
    with get_connection() as conn:
        return conn.execute(sql, params).fetchall()


def execute(sql: str, params: tuple | dict | None = None) -> int:
    """Run INSERT / UPDATE / DELETE and return the number of rows affected.

    For `INSERT ... RETURNING id`, use fetch_one instead to get the new row back.
    """
    with get_connection() as conn:
        return conn.execute(sql, params).rowcount


def run_sql_file(path: str | Path) -> None:
    """Run a whole .sql file (e.g. infra/schema.sql) in one transaction."""
    sql = Path(path).read_text(encoding="utf-8")
    with get_connection() as conn:
        conn.execute(sql)


# Allowed values for audit_events.event_type — catches typos like 'gaurdrail_block'
AUDIT_EVENT_TYPES = {
    "chat",               # a question was answered
    "guardrail_block",    # input or output guardrail stopped a request
    "approval_request",   # an answer was held for human review
    "approval_decision",  # a reviewer approved or rejected it
    "upload",             # a document was uploaded to S3
    "ingest",             # a document was chunked, embedded and indexed
    "feedback",           # a user rated an answer
}


def audit_event(
    event_type: str,
    actor: str,
    *,
    actor_role: str | None = None,
    conversation_id: str | None = None,
    doc_id: str | None = None,
    details: dict[str, Any] | None = None,
    conn: Connection | None = None,
) -> int:
    """Add one row to audit_events and return its id.

        audit_event("chat", "u123", actor_role="teller", conversation_id=conv_id,
                    details={"chunk_ids": ["NB-POL-001#4"], "latency_ms": 820})

    Pass `conn` to write the audit row in the same transaction as other changes,
    so both are saved or neither is:

        with get_connection() as conn:
            conn.execute("UPDATE approvals SET status = 'approved' ...")
            audit_event("approval_decision", reviewer, conn=conn, details={...})

    Errors are not swallowed: in a bank, an action that can't be audited should fail.
    """
    if event_type not in AUDIT_EVENT_TYPES:
        raise ValueError(f"Unknown audit event_type {event_type!r}; add it to AUDIT_EVENT_TYPES")

    sql = """
        INSERT INTO audit_events (event_type, actor, actor_role, conversation_id, doc_id, details)
        VALUES (%s, %s, %s, %s, %s, %s)
        RETURNING id
    """
    params = (event_type, actor, actor_role, conversation_id, doc_id, Jsonb(details or {}))

    if conn is not None:
        return conn.execute(sql, params).fetchone()["id"]
    return fetch_one(sql, params)["id"]


def check_connection() -> bool:
    """True if the database answers. Used by /health/ready."""
    try:
        return fetch_one("SELECT 1 AS ok")["ok"] == 1
    except Exception:
        return False


def close_pool() -> None:
    """Close all connections. Call on app shutdown."""
    if get_pool.cache_info().currsize:
        get_pool().close()
        get_pool.cache_clear()
