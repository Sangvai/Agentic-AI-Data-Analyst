import csv
from contextlib import closing
from datetime import datetime
from hashlib import sha256
from io import StringIO, TextIOWrapper
from itertools import islice
from pathlib import Path
import sqlite3
from collections import Counter

from analyst.demo_data import demo_csv
from analyst.profile import infer_links
from analyst.sqlite_tools import quote
import zipfile


BERKA = {
    "account": {"account_id": "number", "district_id": "number", "frequency": "text", "date": "date"},
    "loan": {"loan_id": "number", "account_id": "number", "date": "date", "amount": "number",
             "duration": "number", "payments": "number", "status": "text"},
    "trans_sample": {"trans_id": "number", "account_id": "number", "date": "date", "type": "text",
                     "operation": "text", "amount": "number", "balance": "number",
                     "k_symbol": "text", "bank": "text", "account": "text"},
}
CREDIT = {"DATE": "date", "RCCCBBALTOT": "number", "RCCCBBALDPD30P": "number", "RCCCBNCOPCT": "number"}
RETAIL = {"order_id": "number", "order_date": "date", "category": "text", "customer": "text",
          "sales": "number", "units": "number"}


def typed(reader, columns, berka=False):
    if reader.fieldnames != list(columns):
        raise ValueError(f"Unexpected benchmark input header: {reader.fieldnames}")
    for row in reader:
        values = []
        for name, kind in columns.items():
            value = row[name]
            if not value or value == ".":
                values.append(None)
            elif kind == "date" and berka:
                values.append(datetime.strptime(value, "%y%m%d").date().isoformat())
            elif kind == "number":
                values.append(float(value) if "." in value else int(value))
            else:
                values.append(value)
        yield tuple(values)


def create(path, tables):
    profiles = {}
    with closing(sqlite3.connect(path)) as conn:
        for name, (columns, rows) in tables.items():
            definition = ", ".join(f"{quote(column)} {'NUMERIC' if kind == 'number' else 'TEXT'}"
                                   for column, kind in columns.items())
            conn.execute(f"CREATE TABLE {quote(name)} ({definition})")
            placeholders = ", ".join("?" for _ in columns)
            conn.executemany(f"INSERT INTO {quote(name)} VALUES ({placeholders})", rows)
            profile = {}
            for index, (column, kind) in enumerate(columns.items()):
                values = [row[index] for row in rows if row[index] is not None]
                counts = Counter(values)
                profile[column] = {"type": kind, "missing": len(rows) - len(values), "distinct": len(counts)}
                if values and kind in ("number", "date"):
                    profile[column].update(min=min(values), max=max(values))
            profiles[name] = {"columns": profile, "rows": len(rows),
                              "duplicate_rows": len(rows) - len(set(rows)), "preview": rows[:8]}
        conn.commit()
    return path, {"tables": profiles, "links": infer_links(profiles)}


def prepare(work, berka_zip, credit_csv):
    with zipfile.ZipFile(berka_zip) as archive:
        tables = {}
        for name, columns in BERKA.items():
            filename = "trans.asc" if name == "trans_sample" else f"{name}.asc"
            internal = next(path for path in archive.namelist() if Path(path).name == filename)
            with TextIOWrapper(archive.open(internal), encoding="cp1250") as stream:
                rows = typed(csv.DictReader(stream, delimiter=";"), columns, berka=True)
                tables[name] = columns, list(islice(rows, 30000)) if name == "trans_sample" else list(rows)
    credit_bytes = credit_csv.read_bytes()
    retail_bytes = demo_csv()
    credit_rows = list(typed(csv.DictReader(StringIO(credit_bytes.decode("utf-8-sig"))), CREDIT))
    retail_rows = list(typed(csv.DictReader(StringIO(retail_bytes.decode())), RETAIL))
    datasets = {
        "berka": create(work / "berka.sqlite", tables),
        "credit": create(work / "credit.sqlite", {"credit_card": (CREDIT, credit_rows)}),
        "retail": create(work / "retail.sqlite", {"retail_sales": (RETAIL, retail_rows)}),
    }
    hashes = {"berka": sha256(berka_zip.read_bytes()).hexdigest(),
              "credit": sha256(credit_bytes).hexdigest(), "retail": sha256(retail_bytes).hexdigest()}
    return datasets, hashes

