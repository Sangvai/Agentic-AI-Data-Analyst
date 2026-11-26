from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from analyst.planning import PlanError, compile_plan
from analyst.providers import DemoProvider
from analyst.sqlite_tools import QueryError, query
from analyst.workflow import run_baseline, run_workflow
from benchmark.datasets import create


def field(table, column):
    return {"table": table, "column": column}


class TestValidation(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(TemporaryDirectory())
        self.path, self.profile = create(Path(temp) / "test.sqlite", {
            "loan": ({"loan_id": "number", "account_id": "number", "sales": "number", "units": "number",
                      "order_date": "date", "category": "text"},
                     [(1, 5, 10, 0, "2026-03-31", "Books"), (2, 5, 5, 0, "2026-04-01", "Home"),
                      (3, 6, None, 4, "2026-01-01", "Books")]),
            "lookup": ({"account_id": "number", "group_name": "text"},
                       [(5, "X"), (5, "Y"), (6, "Z")]),
            "target": ({"target_key": "number", "group_name": "text"}, [(5, "X"), (6, "Z")]),
        })

    def test_duplicate_join_is_rejected_even_when_confirmed(self):
        link = ["loan", "account_id", "lookup", "account_id"]
        plan = {"table": "loan", "metric": {"op": "count"}, "join": link}
        with self.assertRaisesRegex(PlanError, "duplicate base rows"):
            compile_plan(self.path, self.profile, plan, [link])

    def test_confirmed_unique_join_preserves_loan_grain(self):
        link = ["loan", "account_id", "target", "target_key"]
        plan = {"table": "loan", "metric": {"op": "count"}, "join": link,
                "group": field("target", "group_name")}
        with self.assertRaisesRegex(PlanError, "unconfirmed"):
            compile_plan(self.path, self.profile, plan)
        statement = compile_plan(self.path, self.profile, plan, [link])
        data = query(self.path, self.profile["tables"], statement["sql"], statement["params"])
        self.assertEqual(data["rows"], [["X", 2], ["Z", 1]])

    def test_missing_column_rejected(self):
        with self.assertRaisesRegex(PlanError, "column is missing"):
            compile_plan(self.path, self.profile, {"table": "loan", "metric": {"op": "sum", "field": field("loan", "income")}})

    def test_zero_denominator_stays_null(self):
        plan = {"table": "loan", "metric": {"op": "ratio", "field": field("loan", "sales"),
                                            "denominator": field("loan", "units")}}
        statement = compile_plan(self.path, self.profile, plan)
        self.assertEqual(query(self.path, self.profile["tables"], statement["sql"], statement["params"])["rows"], [[None]])

    def test_quarter_bounds_exclude_first_day_of_next_quarter(self):
        plan = {"table": "loan", "metric": {"op": "count"},
                "period": {"field": field("loan", "order_date"), "preset": "last_quarter"}}
        statement = compile_plan(self.path, self.profile, plan)
        self.assertEqual(statement["params"], ["2026-01-01", "2026-04-01"])
        self.assertEqual(query(self.path, self.profile["tables"], statement["sql"], statement["params"])["rows"], [[2]])

    def test_ambiguous_question_stops_before_sql(self):
        result = run_workflow(DemoProvider(), self.path, self.profile, "Best customers?", engine="nodes")
        self.assertEqual(result["status"], "clarify")
        self.assertNotIn("sql", result)

    def test_readonly_and_scope_apply_to_baseline(self):
        class Direct:
            def ask(self, mode, payload):
                return {"action": "answer", "sql": "DELETE FROM loan"}

        self.assertEqual(run_baseline(Direct(), self.path, self.profile, "delete")["status"], "query_error")
        with self.assertRaises(QueryError):
            query(self.path, ["loan"], "SELECT * FROM lookup")
        with self.assertRaises(QueryError):
            query(self.path, ["loan"], "SELECT 1; SELECT 2")
        self.assertEqual(query(self.path, ["loan"], "SELECT COUNT(*) FROM loan")["rows"], [[3]])

    def test_expensive_query_is_interrupted(self):
        sql = "SELECT COUNT(*) FROM loan a, loan b, loan c, loan d, loan e, loan f, loan g, loan h"
        with self.assertRaisesRegex(QueryError, "timed out"):
            query(self.path, ["loan"], sql, seconds=0)

    def test_retry_is_bounded_and_explained(self):
        attempts = []

        class Planner:
            def ask(self, mode, payload):
                attempts.append(payload)
                return {"action": "answer", "plan": {"table": "missing"}}

        response = run_workflow(Planner(), self.path, self.profile, "Count", engine="nodes")
        self.assertEqual(response["status"], "validation_error")
        self.assertEqual(response["attempts"], 2)
        self.assertIn("validation_feedback", attempts[1])

    def test_langgraph_matches_nodes_when_installed(self):
        try:
            import langgraph.graph
        except ImportError:
            self.skipTest("LangGraph is unavailable.")
        options = {"with_chart": False}
        for question in ("Count rows in loan", "Best customers?"):
            actual = run_workflow(DemoProvider(), self.path, self.profile, question, **options)
            expected = run_workflow(DemoProvider(), self.path, self.profile, question, engine="nodes", **options)
            self.assertEqual(actual, expected)

