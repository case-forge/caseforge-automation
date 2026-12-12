
from __future__ import annotations

import contextlib
import os
import sys
from pathlib import Path
from typing import Any, Iterator

TOOLS_DIR = Path(__file__).resolve().parent.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import ops_db

ENV = "CASEFORGE_BILLING_STORE"
OPS, POSTGRES = "ops", "postgres"

MIGRATION_PATH = TOOLS_DIR / "sql" / "migrations" / "0062_matter_billing_items.sql"


def ddl() -> list[str]:
    text = "\n".join(line for line in MIGRATION_PATH.read_text(encoding="utf-8").splitlines() if not line.lstrip().startswith("--"))
    return [s.strip() for s in text.split(";") if s.strip().upper().startswith("CREATE")]


def store() -> str:
    return POSTGRES if os.environ.get(ENV, "").strip().lower() == POSTGRES else OPS


def uses_clientdb(db_path: str | Path | None = None) -> bool:
    return db_path is None and store() == POSTGRES


@contextlib.contextmanager
def connect(db_path: str | Path | None = None) -> Iterator[Any]:
    if not uses_clientdb(db_path):
        with ops_db.connect(db_path) as conn:
            yield conn
        return
    import clientdb_sql

    with clientdb_sql.get_connection() as conn:
        if clientdb_sql._using_sqlite():
            for statement in ddl():
                conn.execute(statement)
        yield conn


def as_dict(row: Any, columns: tuple[str, ...] = ()) -> dict[str, Any]:
    if hasattr(row, "_asdict"):
        return dict(row._asdict())
    if hasattr(row, "keys"):
        return {k: row[k] for k in row.keys()}
    return dict(zip(columns, row))
