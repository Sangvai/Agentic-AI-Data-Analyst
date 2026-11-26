from contextlib import closing
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import uuid
import zipfile

from .profile import infer_links, profile_frames
from .sqlite_tools import quote, readonly

MAX_BYTES = 20 * 1024 * 1024
MAX_ROWS = 250_000
MAX_COLUMNS = 80
MAX_FILES = 8
SUFFIXES = {".csv", ".xlsx", ".db", ".sqlite", ".sqlite3"}


def _validate_file(name, content):
    suffix = Path(name).suffix.lower()
    if suffix not in SUFFIXES or not content or len(content) > MAX_BYTES:
        raise ValueError("Upload a supported nonempty file of up to 20 MiB.")
    if suffix == ".xlsx":
        with zipfile.ZipFile(io.BytesIO(content)) as book:
            if sum(item.file_size for item in book.infolist()) > 80 * 1024 * 1024:
                raise ValueError("Expanded Excel workbook exceeds 80 MiB.")
    return suffix


def _sqlite_source(content):
    if not content.startswith(b"SQLite format 3\x00"):
        raise ValueError("Invalid SQLite file.")
    return content


def _table_names(conn):
    conn.execute("PRAGMA trusted_schema=OFF")
    return [row[1] for row in conn.execute("PRAGMA main.table_list")
            if row[0] == "main" and row[2] == "table" and not row[1].startswith("sqlite_")]


def members(name, content):
    import pandas as pd

    suffix = _validate_file(name, content)
    if suffix == ".csv":
        return []
    if suffix == ".xlsx":
        with pd.ExcelFile(io.BytesIO(content), engine="openpyxl") as book:
            return book.sheet_names
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "source.sqlite"
        path.write_bytes(_sqlite_source(content))
        with closing(readonly(path)) as conn:
            return sorted(_table_names(conn))


def read_frames(name, content, selected):
    import numpy as np
    import pandas as pd

    suffix = _validate_file(name, content)
    if suffix == ".csv":
        if selected:
            raise ValueError("CSV files do not have selectable tables.")
        pairs = [(Path(name).stem, pd.read_csv(io.BytesIO(content), nrows=MAX_ROWS + 1))]
    else:
        if not selected or len(selected) > MAX_FILES or len(set(selected)) != len(selected):
            raise ValueError("Select between one and eight different sheets or tables.")
        if suffix == ".xlsx":
            with pd.ExcelFile(io.BytesIO(content), engine="openpyxl") as book:
                pairs = [(sheet, book.parse(sheet, nrows=MAX_ROWS + 1)) for sheet in selected]
        else:
            with tempfile.TemporaryDirectory() as temp:
                path = Path(temp) / "source.sqlite"
                path.write_bytes(_sqlite_source(content))
                with closing(readonly(path)) as conn:
                    if set(selected) - set(_table_names(conn)):
                        raise ValueError("Select ordinary tables from this SQLite file.")
                    pairs = [(table, pd.read_sql_query(
                        f"SELECT * FROM {quote(table)} LIMIT {MAX_ROWS + 1}", conn)) for table in selected]
    for table, frame in pairs:
        if frame.empty or len(frame) > MAX_ROWS or len(frame.columns) > MAX_COLUMNS:
            raise ValueError(f"{table}: expected 1 to {MAX_ROWS:,} rows and at most {MAX_COLUMNS} columns.")
        frame.columns = frame.columns.map(str)
        names = [column.casefold() for column in frame.columns]
        if len(names) != len(set(names)) or any(not column or "\x00" in column for column in names):
            raise ValueError(f"{table}: use valid, unique column names (ignoring case).")
        for col in frame:
            if frame[col].dtype.kind == "M":
                values = frame[col]
                frame[col] = values.dt.strftime("%Y-%m-%d") if values.dropna().eq(values.dropna().dt.normalize()).all() else values.astype(str).where(values.notna())
            if frame[col].dtype.kind == "f":
                frame[col] = frame[col].replace([np.inf, -np.inf], np.nan)
            if frame[col].dtype.kind in "OU":
                frame[col] = frame[col].map(lambda value: str(value) if pd.notna(value) else None)
        yield table, frame


def dataset_folder(root, dataset_id):
    try:
        valid = uuid.UUID(dataset_id).hex
    except (ValueError, AttributeError) as exc:
        raise FileNotFoundError("Dataset was not found.") from exc
    if valid != dataset_id:
        raise FileNotFoundError("Dataset was not found.")
    return Path(root) / valid


def publish(root, files, selections):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    if not 1 <= len(files) <= MAX_FILES or sum(len(content) for _, content in files) > MAX_BYTES:
        raise ValueError("Upload one to eight files totaling at most 20 MiB.")
    frames = {}
    for (filename, content), selection in zip(files, selections, strict=True):
        for name, frame in read_frames(filename, content, selection):
            existing = {table.casefold() for table in frames}
            if name.casefold() in existing or name.lower().startswith("sqlite_"):
                raise ValueError(f"Duplicate or reserved table name: {name}.")
            frames[name] = frame
    if len(frames) > MAX_FILES:
        raise ValueError("Select up to eight tables across all files.")
    dataset_id = uuid.uuid4().hex
    profile = {"dataset_id": dataset_id, "tables": profile_frames(frames)}
    profile["links"] = infer_links(profile["tables"])
    with tempfile.TemporaryDirectory(dir=root) as temp:
        staging = Path(temp) / "dataset"
        staging.mkdir()
        with closing(sqlite3.connect(staging / "data.sqlite")) as conn:
            for name, frame in frames.items():
                frame.to_sql(name, conn, index=False, chunksize=5000)
        (staging / "profile.json").write_text(json.dumps(profile, allow_nan=False), encoding="utf-8")
        staging.rename(dataset_folder(root, dataset_id))
    return profile


def load_dataset(root, dataset_id):
    folder = dataset_folder(root, dataset_id)
    if not folder.is_dir():
        raise FileNotFoundError("Dataset was not found.")
    return folder / "data.sqlite", json.loads((folder / "profile.json").read_text(encoding="utf-8"))

