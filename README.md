# Agentic AI Data Analyst

Upload a dataset, ask a question in plain English, and review the result table, SQL, chart, and validation checks. The project compares direct question-to-SQL generation with a LangGraph workflow that validates a structured analysis plan.
### Streamlit demo
https://agentic-ai-data-analyst-yvoaiyjq6ljoycnfdtdzjd.streamlit.app/

## Run locally on Windows

Use Python 3.13 or 3.14. In PowerShell, open this project directory and prepare an isolated environment.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m streamlit run streamlit_app.py --server.address 127.0.0.1
```

Open [the Streamlit demo](http://127.0.0.1:8501) and click **Load synthetic retail demo**. Streamlit runs the FastAPI application in the same process by default. On macOS or Linux, replace `.\.venv\Scripts\python.exe` with `.venv/bin/python`.

To run the API as a separate service, start `python -m uvicorn analyst.api:app --host 127.0.0.1 --port 8000` with your virtual environment's Python, then set `ANALYST_API_URL=http://127.0.0.1:8000` in the environment that starts Streamlit. FastAPI exposes [interactive API documentation](http://127.0.0.1:8000/docs) in that mode.

| Demo question | What to inspect |
| --- | --- |
| Which category had the highest total sales last quarter? | Electronics, 201 in the demo. The previous calendar quarter runs from January 1 through March 31, 2026. |
| Monthly total sales | The chronological line chart and monthly grouping. |
| Total sales by category | The bar chart and treatment of missing sales. |
| Best customers? | Provide “order count” or “total sales” when the app asks how to rank customers. |
| Count rows in orders | On an upload named `orders.csv`, use the derived table name. |

### Configure a model

The default demo interpreter runs locally and supports the sample questions, basic counts, numeric aggregations and missing-value counts. For general natural-language questions, set these variables in the PowerShell that starts Streamlit or the standalone API. Enter the key through your shell or credential tooling. `.env.example` documents the variable names. The app reads process environment variables.

```powershell
$env:ANALYST_PROVIDER = 'openai'
$env:ANALYST_MODEL = 'gpt-4.1-mini'
# Set OPENAI_API_KEY in this session before starting the API.
```

The provider receives questions, table and column names, types, aggregate profiling statistics, and approved join mappings. Preview rows stay local. A compatible Chat Completions endpoint can be set with `ANALYST_API_BASE`. Choose the provider and data you are authorized to use together.

### Supported inputs

| Format | Import behavior |
| --- | --- |
| CSV | Upload multiple UTF-8 CSVs. The filename without its extension becomes the table name. |
| Excel | Select sheets from `.xlsx` files. |
| SQLite | Select ordinary tables from `.db`, `.sqlite`, or `.sqlite3` snapshots. Checkpoint databases before exporting. |

Uploads support eight files and eight selected tables, 20 MiB total, up to 250,000 rows per table and 80 columns per table. Dataset IDs address separate local snapshots. Keep both servers bound to localhost. This portfolio demo has no account authentication, automatic retention, or multi-tenant authorization.

### Architecture

```mermaid
flowchart TD
    UI["Streamlit"] --> API["FastAPI"]
    API --> Data["Ingest and profile"]
    Data --> Store["Dataset-specific SQLite"]
    API --> Schema["Retrieve schema"]
    Schema --> Plan["Interpret question"]
    Plan --> Clarify["Clarify or explain missing data"]
    Plan --> SQL["Compile and validate SQL"]
    SQL --> Exec["Execute with limits"]
    Store --> Exec
    Exec --> Verify["Validate result"]
    Verify --> Output["Answer, table and chart"]
    SQL --> Retry["One bounded retry"]
    Exec --> Retry
    Verify --> Retry
    Retry --> Plan
```

- **Execution** uses read-only SQLite connections, table and function authorization, a two-second query budget, and result limits. The generated statement uses quoted identifiers and bound values. The direct baseline uses the same executor.
- **Analytical checks** validate columns and numeric types, grouping, date bounds, missing values, ratio denominators, and many-to-one joins. A join audit compares total joined rows with source rows and counts unmatched keys. Proposed joins use shared unique `_id` keys or a confirmed mapping.
- **Results** show the plan's metric definition, date basis, group, filters, and validation findings. A chronological result uses a line chart, a category comparison uses bars, and a single value appears as a result metric.
- **Anomalies** use Tukey fences at Q1 − 1.5×IQR and Q3 + 1.5×IQR with linear quartiles. Non-null numeric values are evaluated within a selected group, with at least eight observations by default. Each flag includes its value, group, limits and sample size.

### Current scope

Each plan supports one aggregate, one grouping column, one optional many-to-one left join, and simple filters. Ratios divide sums of paired observed values. Dates use ISO calendar dates. “Last quarter” is anchored to the latest observed date in the relevant column. Other temporal phrasing may require explicit bounds. A plan can be internally valid yet misunderstand the requested metric, units or business definition. See [the interview guide](INTERVIEW_GUIDE.md) for an example. Generic joins require keys with compatible types; complex SQL, forecasting and arbitrary Python are outside the graph's supported plan.

## Verify and reproduce

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m benchmark.run --provider replay --berka ../berka-dataset-master.zip --out benchmark/local_results_replay.json
.\.venv\Scripts\python.exe -m benchmark.run --provider live --berka ../berka-dataset-master.zip --out benchmark/local_results_live.json
```

Keep your Berka archive next to the project or pass its path. The [Berka source](https://github.com/jlacko/berka-dataset) supplies the original data. The credit-card snapshot is pinned in `benchmark/fred_snapshot.csv`. The benchmark creates temporary databases and refuses to overwrite an existing output file. Use `--engine nodes` with replay to exercise the workflow's Python nodes on a machine without LangGraph. For the API diagnostic demo with the core web packages already present, set `$env:ANALYST_ENGINE = 'nodes'` before launching Uvicorn. Normal launch uses LangGraph.

See [the evaluation report](EVALUATION.md), [36 benchmark questions](benchmark/questions.json), and [executed LangGraph replay results](benchmark/replay_langgraph_results.json).

