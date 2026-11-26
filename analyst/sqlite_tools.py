import sqlite3
from contextlib import closing
from pathlib import Path
from time import monotonic

MAX_RESULT = 500
FUNCTIONS = frozenset("""
abs avg cast coalesce count date datetime glob ifnull instr julianday length
like lower ltrim max min nullif replace round rtrim strftime substr sum
time total trim typeof upper printf lag lead row_number rank dense_rank
""".split())


class QueryError(ValueError):
    pass


def quote(value):
    return '"' + value.replace('"', '""') + '"'


def readonly(path):
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro&immutable=1", uri=True)


def query(path, tables, sql, params=(), *, seconds=2.0, max_rows=MAX_RESULT):
    deadline = monotonic() + seconds
    if not isinstance(sql, str) or not sql.strip() or len(sql) > 16000:
        raise QueryError("A single SQL query of up to 16,000 characters is required.")

    def authorize(action, name, detail, database, source):
        if action == sqlite3.SQLITE_SELECT:
            return sqlite3.SQLITE_OK
        # SQLite omits the database and column for a bare COUNT(*) table read.
        if action == sqlite3.SQLITE_READ and name in tables and (
            database == "main" or (database is None and detail == "")
        ):
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_FUNCTION and (detail or "").lower() in FUNCTIONS:
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY

    try:
        with closing(readonly(path)) as conn:
            conn.execute("PRAGMA trusted_schema=OFF")
            conn.execute("PRAGMA query_only=ON")
            conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 262144)
            conn.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, 128)
            conn.setlimit(sqlite3.SQLITE_LIMIT_EXPR_DEPTH, 60)
            conn.set_authorizer(authorize)
            conn.set_progress_handler(lambda: monotonic() >= deadline, 1000)
            cursor = conn.execute(sql, params)
            if cursor.description is None:
                raise QueryError("Query must return a result table.")
            columns = [item[0] for item in cursor.description]
            rows = []
            size = 0
            for row in cursor:
                if len(rows) == max_rows:
                    raise QueryError(f"Query exceeded the {max_rows}-row result limit. Aggregate or narrow the question.")
                size += sum(len(repr(value)) for value in row)
                if size > 1_000_000 or monotonic() >= deadline:
                    raise QueryError("Query timed out or exceeded the result size limit.")
                rows.append(list(row))
            return {"columns": columns, "rows": rows}
    except OverflowError as exc:
        raise QueryError("A query parameter exceeds SQLite integer bounds.") from exc
    except sqlite3.Error as exc:
        if monotonic() >= deadline:
            raise QueryError("Query timed out. Narrow the date range, filters, or joins.") from exc
        raise QueryError(f"SQL was rejected or could not run: {exc}") from exc

