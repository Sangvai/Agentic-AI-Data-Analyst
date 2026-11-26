import argparse
from collections import Counter
from dataclasses import dataclass
import json
import math
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

from analyst.providers import OpenAIProvider, ProviderError, provider_from_env
from analyst.sqlite_tools import query
from analyst.workflow import run_baseline, run_workflow
from .datasets import prepare

HERE = Path(__file__).resolve().parent
WORKSPACE = HERE.parent.parent


@dataclass
class ReplayProvider:
    """Fixed fault-injection inputs. Does not call or emulate a live model."""
    case: dict

    def ask(self, mode, payload):
        case = self.case
        if mode == "direct" and (sql := case.get("direct_sql", case.get("reference_sql"))):
            return {"action": "answer", "sql": sql}
        if mode == "plan" and "validation_feedback" not in payload and "first_plan" in case:
            return {"action": "answer", "plan": case["first_plan"]}
        if mode == "plan" and case["expected_action"] == "answer":
            return {"action": "answer", "plan": case["plan"]}
        return {"action": case["expected_action"], "message": case["message"]}


def equivalent(expected, actual, ordered):
    if len(expected) != len(actual):
        return False

    def same(left, right):
        return len(left) == len(right) and all(
            math.isclose(a, b, rel_tol=1e-8, abs_tol=1e-9)
            if type(a) in (int, float) and type(b) in (int, float) else a == b
            for a, b in zip(left, right)
        )

    if ordered:
        return all(same(a, b) for a, b in zip(expected, actual, strict=True))
    remaining = list(actual)
    for ref in expected:
        for index, row in enumerate(remaining):
            if same(ref, row):
                remaining.pop(index)
                break
        else:
            return False
    return True


def measure(call, provider, path, profile, case, expected, **options):
    start = perf_counter()
    response = call(provider, path, profile, case["question"], case.get("confirmed", []), **options)
    took = round((perf_counter() - start) * 1000, 3)
    correct = response["status"] == case["expected_action"]
    if correct and expected is not None:
        correct = equivalent(expected, response["result"]["rows"], case.get("ordered", False)) and len(
            response["result"]["columns"]) == (len(expected[0]) if expected else len(response["result"]["columns"]))
    return {"correct": correct, "latency_ms": took, **response}


def summarize(rows, key):
    runs = [row[key] for row in rows]
    return {"correct": sum(run["correct"] for run in runs), "total": len(runs),
            "accuracy": round(sum(run["correct"] for run in runs) / len(runs), 6),
            "outcomes": dict(Counter(run["status"] for run in runs)),
            "correct_clarifications": sum(run["correct"] and run["status"] == "clarify" for run in runs),
            "correct_unanswerable": sum(run["correct"] and run["status"] == "unanswerable" for run in runs),
            "query_failures": sum(run["status"] in {"query_error", "validation_error"} for run in runs),
            "provider_errors": sum(run["status"] == "provider_error" for run in runs),
            "attempts": sum(run["attempts"] for run in runs),
            "retried_cases": sum(run["attempts"] > 1 for run in runs),
            "correct_after_retry": sum(run["attempts"] > 1 and run["correct"] for run in runs),
            "median_latency_ms": round(median(run["latency_ms"] for run in runs), 3)}


def compare(rows):
    pairs = Counter((row["baseline"]["correct"], row["workflow"]["correct"]) for row in rows)
    complete = sum(
        row["baseline"]["status"] != "provider_error" and row["workflow"]["status"] != "provider_error"
        for row in rows
    )
    return {
        "both_correct": pairs[True, True],
        "workflow_only_correct": pairs[False, True],
        "baseline_only_correct": pairs[True, False],
        "neither_correct": pairs[False, False],
        "pairs_without_provider_errors": complete,
        "accuracy_delta_percentage_points": round(
            100 * (pairs[False, True] - pairs[True, False]) / len(rows), 2
        ),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=["replay", "live"], required=True)
    parser.add_argument("--engine", choices=["langgraph", "nodes"], default="langgraph")
    parser.add_argument("--berka", type=Path, default=WORKSPACE / "berka-dataset-master.zip")
    parser.add_argument("--credit", type=Path, default=HERE / "fred_snapshot.csv")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--smoke", action="store_true", help="Run the first question from each dataset.")
    args = parser.parse_args()
    if args.provider == "live" and args.engine != "langgraph":
        parser.error("Live evaluation uses the LangGraph engine.")
    if args.out.exists():
        parser.error(f"Output already exists: {args.out}")
    try:
        live = provider_from_env() if args.provider == "live" else None
    except ProviderError as exc:
        parser.error(str(exc))
    if args.provider == "live" and not isinstance(live, OpenAIProvider):
        parser.error("Live evaluation requires ANALYST_PROVIDER=openai and a configured API key.")
    cases = json.loads((HERE / "questions.json").read_text(encoding="utf-8"))
    if args.smoke:
        first_per_dataset = {}
        for case in cases:
            first_per_dataset.setdefault(case["dataset"], case)
        cases = list(first_per_dataset.values())
    rows = []
    with TemporaryDirectory() as temp:
        datasets, hashes = prepare(Path(temp), args.berka, args.credit)
        for case in cases:
            path, profile = datasets[case["dataset"]]
            expected = query(path, profile["tables"], case["reference_sql"])["rows"] if "reference_sql" in case else None
            provider = live or ReplayProvider(case)
            direct = measure(run_baseline, provider, path, profile, case, expected)
            workflow = measure(run_workflow, provider, path, profile, case, expected,
                               with_chart=False, engine=args.engine)
            rows.append({"id": case["id"], "dataset": case["dataset"], "question": case["question"],
                         "expected_action": case["expected_action"], "expected_rows": expected,
                         "baseline": direct, "workflow": workflow})
    sides = ("baseline", "workflow")
    summary = {key: summarize(rows, key) for key in sides}
    summary["paired"] = compare(rows)
    by_dataset = {}
    for name in datasets:
        subset = [row for row in rows if row["dataset"] == name]
        if subset:
            by_dataset[name] = {**{key: summarize(subset, key) for key in sides}, "paired": compare(subset)}
    result = {"provider": args.provider, "model": live.model if live else None, "engine": args.engine,
              "scope": "smoke" if args.smoke else "full",
              "datasets": {name: {"sha256": hashes[name],
                                   "tables": {table: item["rows"] for table, item in profile["tables"].items()}}
                           for name, (_, profile) in datasets.items()},
              "summary": summary, "by_dataset": by_dataset, "cases": rows}
    with args.out.open("x", encoding="utf-8") as output:
        json.dump(result, output, indent=2, allow_nan=False)
        output.write("\n")
    print(json.dumps(result["summary"], indent=2))


if __name__ == "__main__":
    main()

