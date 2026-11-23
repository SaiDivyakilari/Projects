"""Create the database tables on RDS from infra/schema.sql.

Run from the project root:

    python scripts/init_db.py

Safe to re-run: schema.sql uses CREATE ... IF NOT EXISTS, so existing tables and
their data are left alone. New tables added to schema.sql are created.

Note: IF NOT EXISTS does not change a table that already exists. To add a column to
an existing table, use ALTER TABLE ... ADD COLUMN IF NOT EXISTS in schema.sql.
"""

"""

### What the script does
1. **Checks the connection first.** If RDS can't be reached, it prints which settings to check and points to SETUP.md step 6.
2. **Applies `infra/schema.sql`** through `run_sql_file` from `db.py`, in a single transaction, so either all tables are created or none are.
3. **Reports what's actually in the database:** each table with its column, index and row counts.
4. **Exits with an error** (code 1) if any expected table is missing, so CI or a script can detect the failure.

Run it from the project root with `python scripts/init_db.py`. It works when run directly because it adds the project root to Python's search path.

**Re-running is safe**, because existing tables and their data are left alone. But `CREATE TABLE IF NOT EXISTS` also **won't change a table that already exists**. If you later add a column to `schema.sql`, you'll need an `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` line for it. I've noted this at the top of the script.

The tables are empty. Next, `scripts/seed_s3.py` will upload the 7 PDFs to S3 and fill in `documents` and `document_supersessions`.


"""
import sys
from pathlib import Path

# Make `app` importable when this file is run directly (python scripts/init_db.py)
PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from app.db import check_connection, close_pool, fetch_all, fetch_one, run_sql_file  # noqa: E402

SCHEMA_FILE = PROJECT_ROOT / "infra" / "schema.sql"

EXPECTED_TABLES = {
    "documents",
    "document_supersessions",
    "chat_messages",
    "approvals",
    "feedback",
    "audit_events",
}


def main() -> int:
    # 1. Can we reach the database at all?
    print("Connecting to the database...")
    if not check_connection():
        print(
            "ERROR: could not connect. Check DATABASE_URL in .env, that RDS is "
            "'Publicly accessible', and that the security group allows your IP "
            "(docs/SETUP.md step 6)."
        )
        return 1

    info = fetch_one("SELECT current_database() AS db, current_user AS usr, version() AS ver")
    print(f"Connected to database '{info['db']}' as '{info['usr']}'")
    print(f"  {info['ver'].split(' on ')[0]}")

    # 2. Apply the schema (one transaction: all tables are created, or none are)
    print(f"\nApplying {SCHEMA_FILE.relative_to(PROJECT_ROOT)} ...")
    run_sql_file(SCHEMA_FILE)

    # 3. Verify what is actually there
    rows = fetch_all(
        """
        SELECT t.table_name,
               (SELECT count(*) FROM information_schema.columns c
                 WHERE c.table_schema = t.table_schema AND c.table_name = t.table_name) AS columns,
               (SELECT count(*) FROM pg_indexes i
                 WHERE i.schemaname = t.table_schema AND i.tablename = t.table_name)   AS indexes
          FROM information_schema.tables t
         WHERE t.table_schema = 'public' AND t.table_type = 'BASE TABLE'
         ORDER BY t.table_name
        """
    )

    print(f"\n{'table':<24}{'columns':>8}{'indexes':>9}{'rows':>8}")
    print("-" * 49)
    for r in rows:
        # table names come from the database itself, so formatting them into SQL is safe here
        count = fetch_one(f'SELECT count(*) AS n FROM "{r["table_name"]}"')["n"]
        print(f"{r['table_name']:<24}{r['columns']:>8}{r['indexes']:>9}{count:>8}")

    missing = EXPECTED_TABLES - {r["table_name"] for r in rows}
    if missing:
        print(f"\nERROR: missing tables: {', '.join(sorted(missing))}")
        return 1

    print(f"\nOK: all {len(EXPECTED_TABLES)} tables exist.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    finally:
        close_pool()
