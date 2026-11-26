import json
import os
from pathlib import Path
import sqlite3
from typing import Annotated
import zipfile

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from .demo_data import demo_csv
from .ingest import MAX_BYTES, MAX_FILES, load_dataset, members, publish
from .providers import ProviderError, provider_from_env
from .statistics import anomalies, describe
from .workflow import run_workflow

app = FastAPI(title="Agentic AI Data Analyst", version="1.0")


def root():
    return Path(os.getenv("ANALYST_DATA_DIR", "workspace_data"))


def dataset(dataset_id):
    try:
        return load_dataset(root(), dataset_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, "Dataset was not found.") from exc


async def uploaded(file, limit=MAX_BYTES):
    filename = file.filename or ""
    if not filename or len(filename) > 180 or any(c in filename for c in ('/', '\\', '\x00')):
        raise ValueError("The upload has an invalid file name.")
    content = await file.read(limit + 1)
    if not 0 < len(content) <= limit:
        raise ValueError("Upload nonempty files totaling at most 20 MiB.")
    return filename, content


def file_error(exc):
    if isinstance(exc, (sqlite3.Error, zipfile.BadZipFile, UnicodeError, OSError, KeyError)):
        return HTTPException(400, "Could not read the file. Check its format, encoding, and selected sheets or tables.")
    return HTTPException(400, str(exc)[:300])


FileErrors = (ValueError, sqlite3.Error, zipfile.BadZipFile, UnicodeError, OSError, KeyError, ImportError)


class Ask(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    confirmed_links: list[tuple[str, str, str, str]] = Field(default_factory=list, max_length=8)


class Stats(BaseModel):
    table: str
    field: str
    group: str | None = None
    minimum: int = Field(default=8, ge=4, le=1000)


@app.get("/health")
def health():
    return {"status": "ok", "provider": os.getenv("ANALYST_PROVIDER", "demo")}


@app.post("/file-members")
async def file_members(file: Annotated[UploadFile, File()]):
    try:
        return {"members": await run_in_threadpool(members, *(await uploaded(file)))}
    except FileErrors as exc:
        raise file_error(exc) from exc


@app.post("/datasets", status_code=201)
async def upload_dataset(files: Annotated[list[UploadFile], File()], selections: Annotated[str, Form()] = "[]"):
    try:
        if not 1 <= len(files) <= MAX_FILES or len(selections) > 20000:
            raise ValueError("Upload one to eight files with valid selections.")
        parsed = json.loads(selections) if selections != "[]" else [[] for _ in files]
        if not isinstance(parsed, list) or len(parsed) != len(files) or any(
            not isinstance(item, list) or any(not isinstance(member, str) for member in item) for item in parsed
        ):
            raise ValueError("Provide one list of selected sheets or tables for each file.")
        uploads, remaining = [], MAX_BYTES
        for file in files:
            entry = await uploaded(file, remaining)
            uploads.append(entry)
            remaining -= len(entry[1])
        return await run_in_threadpool(publish, root(), uploads, parsed)
    except FileErrors as exc:
        raise file_error(exc) from exc


@app.post("/demo", status_code=201)
def demo():
    return publish(root(), [("retail_sales.csv", demo_csv())], [[]])


@app.get("/datasets/{dataset_id}")
def get_dataset(dataset_id: str):
    return dataset(dataset_id)[1]


@app.post("/datasets/{dataset_id}/ask")
def ask(dataset_id: str, request: Ask):
    path, profile = dataset(dataset_id)
    if not request.question.strip():
        raise HTTPException(400, "Enter a question.")
    try:
        provider = provider_from_env()
    except ProviderError as exc:
        raise HTTPException(503, str(exc)) from exc
    try:
        return run_workflow(provider, path, profile, request.question,
                            [list(link) for link in request.confirmed_links],
                            engine=os.getenv("ANALYST_ENGINE", "langgraph"))
    except ModuleNotFoundError as exc:
        raise HTTPException(503, "An application dependency is missing. Install the requirements.") from exc


@app.post("/datasets/{dataset_id}/statistics")
def statistics(dataset_id: str, request: Stats):
    path, profile = dataset(dataset_id)
    try:
        return describe(path, profile, request.table, request.field)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/datasets/{dataset_id}/anomalies")
def find_anomalies(dataset_id: str, request: Stats):
    path, profile = dataset(dataset_id)
    try:
        return anomalies(path, profile, request.table, request.field, request.group, request.minimum)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

