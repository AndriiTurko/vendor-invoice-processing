import csv
import json
import os
import subprocess
import sys
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from receiving.outcomes import OUTCOMES_PATH, ROOT, write


DATA_DIR = ROOT / "data"


class OutcomesTests(TestCase):
    def test_unattended_export_covers_all_fixtures_and_is_reproducible(self):
        expected_names = sorted(path.name for path in (DATA_DIR / "invoices").iterdir())
        self.assertEqual(len(expected_names), 12)
        with TemporaryDirectory() as temporary:
            first = write(Path(temporary) / "first.json")
            second = write(Path(temporary) / "second.json")
            exported = first.read_bytes()
            self.assertEqual(exported, second.read_bytes())
            self.assertEqual(exported, OUTCOMES_PATH.read_bytes())
            self.assertEqual(
                sha256(exported).hexdigest(),
                "0da5ccb3f52e5d6de79f675a630bcd2750f064037d321c67c2359ad1d78d5332",
            )
            result = json.loads(exported)
        self.assertEqual(set(result), {"invoices", "inventory", "purchase_orders"})
        self.assertEqual([invoice["file"] for invoice in result["invoices"]], expected_names)
        expected_statuses = [
            "ready", "needs_review", "duplicate", "ready", "unsupported", "needs_review",
            "needs_review", "needs_review", "needs_review", "needs_review", "unsupported", "ready",
        ]
        for invoice, status in zip(result["invoices"], expected_statuses):
            with self.subTest(file=invoice["file"]):
                self.assertEqual(set(invoice), {"file", "status", "notes", "received_lines"})
                self.assertEqual(invoice["status"], status)
                self.assertIsInstance(invoice["notes"], str)
                self.assertTrue(invoice["notes"])
                self.assertEqual(invoice["received_lines"], [])
                self.assertNotIn("RECEIVED_NGX", invoice["notes"])
        with (DATA_DIR / "catalog.csv").open(encoding="utf-8", newline="") as source:
            expected_inventory = {row["sku"]: row["on_hand"] for row in csv.DictReader(source)}
        orders = json.loads((DATA_DIR / "purchase_orders.json").read_bytes())
        expected_pos = {
            order["po_number"]: {line["sku"]: line["qty_received"] for line in order["lines"]}
            for order in orders
        }
        self.assertEqual(result["inventory"], expected_inventory)
        self.assertEqual(result["purchase_orders"], expected_pos)

    def test_export_preserves_an_existing_application_database(self):
        with TemporaryDirectory() as temporary:
            db_path = Path(temporary) / "app.sqlite3"
            environment = {
                "RECEIVING_DB": str(db_path),
                "DJANGO_SETTINGS_MODULE": "receiving.settings",
            }
            setup = subprocess.run(
                [sys.executable, "manage.py", "shell", "--no-imports", "-c", """
from django.core.management import call_command
from receiving.invoices import approve, submit
from receiving.seed import DATA_DIR, seed

call_command("migrate", verbosity=0)
seed()
fixture = DATA_DIR / "invoices" / "inv_04.json"
assert approve(submit(fixture.name, fixture.read_bytes()), 0)
"""],
                cwd=ROOT, env={**os.environ, **environment}, text=True, capture_output=True, timeout=30,
            )
            self.assertEqual(setup.returncode, 0, setup.stderr)
            before = db_path.read_bytes()
            with patch.dict(os.environ, environment):
                exported = write(Path(temporary) / "fresh.json")
            self.assertEqual(exported.read_bytes(), OUTCOMES_PATH.read_bytes())
            self.assertEqual(db_path.read_bytes(), before)
