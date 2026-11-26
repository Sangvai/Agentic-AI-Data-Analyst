from contextlib import closing
from pathlib import Path
import importlib.util
import os
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

HAS_WEB = all(importlib.util.find_spec(module) for module in
              ("fastapi", "httpx", "pandas", "multipart", "plotly"))


@unittest.skipUnless(HAS_WEB, "Application dependencies are unavailable.")
class TestApplication(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        from analyst.api import app

        self.temp = Path(self.enterContext(TemporaryDirectory()))
        self.engine = "langgraph" if importlib.util.find_spec("langgraph") else "nodes"
        self.enterContext(patch.dict(os.environ, {"ANALYST_PROVIDER": "demo", "ANALYST_ENGINE": self.engine,
                                                 "ANALYST_DATA_DIR": str(self.temp / "uploads")}))
        self.client = self.enterContext(TestClient(app))

    def test_demo_answers_charts_clarifications_and_anomalies(self):
        response = self.client.post("/demo")
        self.assertEqual(response.status_code, 201, response.text)
        profile = response.json()
        self.assertEqual(profile["tables"]["retail_sales"]["rows"], 36)
        self.assertEqual(profile["tables"]["retail_sales"]["columns"]["sales"]["missing"], 1)
        prefix = "/datasets/" + profile["dataset_id"]
        ask = lambda question: self.client.post(prefix + "/ask", json={"question": question}).json()
        ranked = ask("Which category had the highest total sales last quarter?")
        self.assertEqual(ranked["status"], "answer", ranked)
        self.assertEqual(ranked["result"]["rows"], [["Electronics", 201.0]])
        self.assertEqual(ranked["applied"]["date_range"]["end_exclusive"], "2026-04-01")
        trend = ask("Monthly total sales")
        self.assertEqual(trend["chart"]["data"][0]["type"], "scatter")
        bars = ask("Total sales by category")
        self.assertEqual(bars["chart"]["data"][0]["type"], "bar")
        self.assertEqual(ask("Best customers?")["status"], "clarify")
        self.assertEqual(ask("Best customers? Clarification: order count")["status"], "answer")
        self.assertEqual(ask("Forecast market share")["status"], "unanswerable")
        statistics = self.client.post(prefix + "/statistics", json={"table": "retail_sales", "field": "sales"}).json()
        self.assertEqual(statistics["maximum"], 475)
        anomaly = self.client.post(prefix + "/anomalies",
                                   json={"table": "retail_sales", "field": "sales", "group": "category"}).json()
        self.assertTrue(any(row["value"] == 475 and row["sample_size"] == 12 for row in anomaly["flags"]), anomaly)

    def test_csv_upload_and_dataset_scope(self):
        response = self.client.post("/datasets", files=[
            ("files", ("orders.csv", b"customer_id,amount\n1,10\n1,11\n2,\n")),
            ("files", ("customers.csv", b"customer_id,region\n1,West\n2,East\n")),
        ])
        self.assertEqual(response.status_code, 201, response.text)
        profile = response.json()
        self.assertIn(["orders", "customer_id", "customers", "customer_id"], profile["links"])
        response = self.client.post("/datasets/" + profile["dataset_id"] + "/ask",
                                    json={"question": "Count rows in orders"})
        self.assertEqual(response.json()["result"]["rows"], [[3]])
        self.assertEqual(self.client.get("/datasets/" + "a" * 32).status_code, 404)
        invalid = self.client.post("/datasets", files={"files": ("empty.csv", b"x,y\n")})
        self.assertEqual(invalid.status_code, 400)

    def test_sqlite_table_selection_imports_only_requested_tables(self):
        raw = self.temp / "source.sqlite"
        with closing(sqlite3.connect(raw)) as conn:
            conn.executescript("CREATE TABLE records (id int); INSERT INTO records VALUES(1); "
                               "CREATE TABLE unused (id int); CREATE VIEW hidden AS SELECT * FROM records;")
        file = ("warehouse.db", raw.read_bytes())
        listing = self.client.post("/file-members", files={"file": file})
        self.assertEqual(listing.json()["members"], ["records", "unused"])
        response = self.client.post("/datasets", files={"files": file}, data={"selections": '[["records"]]'})
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(list(response.json()["tables"]), ["records"])

    @unittest.skipUnless(importlib.util.find_spec("openpyxl"), "openpyxl is unavailable.")
    def test_excel_sheet_selection(self):
        from openpyxl import Workbook
        workbook = Workbook()
        workbook.active.title = "Orders"
        workbook.active.append(["order_id", "sales"])
        workbook.active.append([1, 23])
        workbook.create_sheet("Other")
        path = self.temp / "example.xlsx"
        workbook.save(path)
        file = ("example.xlsx", path.read_bytes())
        self.assertEqual(self.client.post("/file-members", files={"file": file}).json()["members"], ["Orders", "Other"])
        response = self.client.post("/datasets", files={"files": file}, data={"selections": '[["Orders"]]'})
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(response.json()["tables"]["Orders"]["preview"], [[1, 23]])

    @unittest.skipUnless(importlib.util.find_spec("streamlit"), "Streamlit is unavailable.")
    def test_streamlit_upload_to_answer(self):
        from streamlit.testing.v1 import AppTest

        with patch.dict(os.environ, {"ANALYST_API_URL": ""}):
            script = Path(__file__).resolve().parents[1] / "streamlit_app.py"
            ui = AppTest.from_file(str(script), default_timeout=20).run()
            self.assertEqual(len(ui.exception), 0)
            next(button for button in ui.button if button.label == "Load synthetic retail demo").click().run()
            self.assertEqual(len(ui.exception), 0)
            ui.text_input[0].input("Monthly total sales")
            next(button for button in ui.button if button.label == "Analyze").click().run()
            self.assertEqual(len(ui.exception), 0)
            self.assertEqual(ui.session_state["answer"]["status"], "answer")
            self.assertEqual(ui.session_state["answer"]["chart"]["data"][0]["type"], "scatter")

