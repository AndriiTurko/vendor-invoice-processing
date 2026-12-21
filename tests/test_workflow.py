import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest import TestCase as IsolatedTestCase

from django.db import IntegrityError, connection, connections

from django.test import TestCase

from receiving.invoices import WorkflowError, approve, reject, save, submit
from receiving.models import (
    CatalogItem, Certificate, Invoice, PurchaseOrder, PurchaseOrderLine, Receipt, ReceiptLine,
    VendorSkuMapping,
)
from receiving.seed import DATA_DIR, seed


class DjangoWorkflowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()
        fixture = DATA_DIR / "invoices" / "inv_04.json"
        cls.original = fixture.read_bytes()
        cls.invoice_id = submit(fixture.name, cls.original)

    def test_partial_approval_and_retry(self):
        invoice = Invoice.objects.get(pk=self.invoice_id)
        self.assertEqual(invoice.status, Invoice.Status.READY)
        self.assertEqual(invoice.issues, [])
        self.assertEqual(invoice.original_document["lines"][0]["uom"], "EA")
        self.assertEqual(invoice.document["lines"][0]["sku"], "FND-4003")
        self.assertEqual(invoice.document["lines"][0]["remaining"], "200")

        self.assertTrue(approve(invoice.pk, invoice.version))
        with self.assertRaises(WorkflowError):
            approve(invoice.pk, invoice.version)

        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.Status.RECEIVED)
        self.assertEqual(invoice.version, 1)
        self.assertEqual(invoice.original, self.original)
        self.assertNotIn("sku", invoice.original_document["lines"][0])
        self.assertEqual(Receipt.objects.count(), 1)
        self.assertEqual(
            list(ReceiptLine.objects.filter(receipt_id=invoice.pk).order_by("position")
                 .values_list("quantity", flat=True)),
            ["120", "20", "50"],
        )
        self.assertEqual(CatalogItem.objects.get(pk="FND-4003").on_hand, "370")
        order = PurchaseOrder.objects.get(pk="PO-2026-036")
        self.assertEqual(order.status, PurchaseOrder.Status.OPEN)
        balance = PurchaseOrderLine.objects.get(order=order, item_id="FND-4003")
        self.assertEqual(Decimal(balance.qty_ordered) - Decimal(balance.qty_received), Decimal("80"))

    def test_approval_rechecks_live_balance(self):
        PurchaseOrderLine.objects.filter(order_id="PO-2026-036", item_id="FND-4003").update(qty_received="81")
        self.assertFalse(approve(self.invoice_id, 0))

        invoice = Invoice.objects.get(pk=self.invoice_id)
        self.assertEqual(invoice.status, Invoice.Status.NEEDS_REVIEW)
        self.assertEqual(invoice.version, 1)
        self.assertIn("PO-2026-036 FND-4003 quantity 120 exceeds 119 remaining.", invoice.issues)
        self.assertFalse(Receipt.objects.exists())
        self.assertEqual(CatalogItem.objects.get(pk="FND-4003").on_hand, "250")

    def test_cross_format_repeat_vendor_scoping_and_conflicting_reissue(self):
        first = self.upload("inv_01.json")
        repeat = self.upload("inv_03.csv")
        other_vendor = Invoice.objects.get(pk=self.invoice_id)
        conflict = self.changed_upload("inv_01.json", total=2086)
        self.assertEqual(first.status, Invoice.Status.READY)
        self.assertEqual(repeat.status, Invoice.Status.DUPLICATE)
        self.assertEqual(repeat.duplicate_of_id, first.pk)
        self.assertEqual(other_vendor.status, Invoice.Status.READY)
        self.assertEqual(other_vendor.invoice_number, first.invoice_number)
        self.assertNotEqual(other_vendor.vendor_id, first.vendor_id)
        self.assertEqual(conflict.status, Invoice.Status.CONFLICT)
        self.assertEqual(conflict.duplicate_of_id, first.pk)
        self.assertEqual(first.original, self.source("inv_01.json"))
        self.assertEqual(self.stock("CHN-2001"), "4")
        for terminal in (repeat, conflict):
            with self.assertRaises(WorkflowError):
                approve(terminal.pk, terminal.version)

    def test_approval_updates_stock_and_closes_fulfilled_po_once(self):
        invoice = self.upload("inv_01.json")
        self.assertTrue(approve(invoice.pk, invoice.version))
        self.assertEqual(Invoice.objects.get(pk=invoice.pk).status, Invoice.Status.RECEIVED)
        for sku, expected in (("CHN-2001", "6"), ("CHN-2003", "8"), ("CHN-2004", "12")):
            self.assertEqual(self.stock(sku), expected)
        self.assertEqual(self.received("PO-2026-031", "CHN-2001"), "2")
        self.assertEqual(PurchaseOrder.objects.get(pk="PO-2026-031").status, PurchaseOrder.Status.CLOSED)
        lines = list(ReceiptLine.objects.filter(receipt_id=invoice.pk).order_by("position"))
        self.assertEqual(len(lines), 3)
        self.assertEqual(
            (lines[0].item_id, lines[0].quantity, lines[0].unit_cost, lines[0].currency),
            ("CHN-2001", "2", "420.00", "USD"),
        )
        with self.assertRaises(WorkflowError):
            approve(invoice.pk, invoice.version)
        self.assertEqual(self.stock("CHN-2001"), "6")
        self.assertEqual(self.upload("inv_03.csv").status, Invoice.Status.DUPLICATE)

    def test_eur_unit_cost_is_accepted_against_the_eur_po(self):
        invoice = self.upload("inv_12.csv")
        self.assertTrue(approve(invoice.pk, invoice.version))
        line = ReceiptLine.objects.get(receipt_id=invoice.pk, item_id="EAR-3001")
        self.assertEqual((line.unit, line.unit_cost, line.currency), ("each", "112.50", "EUR"))
        self.assertEqual(self.stock("EAR-3001"), "16")
        self.assertEqual(PurchaseOrder.objects.get(pk="PO-2026-041").status, PurchaseOrder.Status.CLOSED)

    def test_fractional_receipt_keeps_exact_quantity_and_unit_price(self):
        invoice_id = submit("metal.csv", (
            b"INVOICE,DATE,PO,CODE,DESCRIPTION,QTY,UM,PRICE,AMOUNT\n"
            b"METAL-TEST,2026-11-12,PO-2026-038,HS-WR10,Wire,0.00001,G,1.10,0.000011\n"
        ))
        self.assertTrue(approve(invoice_id, 0))
        line = ReceiptLine.objects.get(receipt_id=invoice_id)
        self.assertEqual((line.quantity, line.unit_cost, line.unit), ("0.00001", "1.10", "gram"))
        self.assertEqual(self.stock("MTL-6003"), "500.00001")
        self.assertEqual(self.received("PO-2026-038", "MTL-6003"), "0.00001")

    def test_live_mapping_removal_requires_an_explicit_sku_selection(self):
        invoice = self.upload("inv_01.json")
        self.assertEqual(invoice.status, Invoice.Status.READY)
        VendorSkuMapping.objects.filter(vendor_id="V01", item_code="TFC-RP25-18").delete()
        self.assertFalse(approve(invoice.pk, invoice.version))
        invoice.refresh_from_db()
        self.assertIn("unmapped code", " ".join(invoice.issues))
        self.assertEqual(self.stock("CHN-2001"), "4")
        self.assertEqual(invoice.document["lines"][0]["sku"], "")
        invoice.document["lines"][0]["sku"] = "CHN-2001"
        save(invoice.pk, invoice.version, invoice.document)
        invoice.refresh_from_db()
        self.assertTrue(approve(invoice.pk, invoice.version))
        self.assertEqual(self.stock("CHN-2001"), "6")

    def test_rejection_unsupported_and_invalid_inputs_cannot_receive(self):
        clean = self.upload("inv_01.json")
        reject(clean.pk, clean.version)
        clean.refresh_from_db()
        self.assertEqual(clean.status, Invoice.Status.REJECTED)
        self.assertEqual(clean.version, 1)
        self.assertTrue(clean.identity_claimed)
        self.assertEqual(self.upload("inv_03.csv").duplicate_of_id, clean.pk)
        bad = Invoice.objects.get(pk=submit("invoice.json", b"{bad JSON"))
        self.assertEqual(bad.status, Invoice.Status.INVALID)
        self.assertEqual(bad.original, b"{bad JSON")
        for filename in ("inv_05.json", "inv_11.json"):
            with self.subTest(filename=filename):
                chosen = self.upload(filename)
                self.assertEqual(chosen.status, Invoice.Status.UNSUPPORTED)
                with self.assertRaises(WorkflowError):
                    approve(chosen.pk, chosen.version)
        for chosen in (clean, bad):
            with self.assertRaises(WorkflowError):
                approve(chosen.pk, chosen.version)
            with self.assertRaises(WorkflowError):
                reject(chosen.pk, chosen.version)
        self.assertEqual(self.stock("CHN-2001"), "4")
        self.assertFalse(Receipt.objects.exists())

    def test_review_issues_are_actionable_and_source_is_preserved(self):
        invoice = self.upload("inv_02.json")
        self.assertEqual(invoice.status, Invoice.Status.NEEDS_REVIEW)
        self.assertIn("subtotal", " ".join(invoice.issues).lower())
        self.assertFalse(approve(invoice.pk, invoice.version))
        self.assertEqual(self.stock("RNG-1001"), "6")
        invoice.refresh_from_db()
        version = invoice.version

        # Use the same structure as the untouched parsed source and try changing protected values.
        document = invoice.original_document
        document.update(
            subtotal="2750.00", total="2775.00", document_type="CREDIT_MEMO",
            invoice_number="UNRELATED", format="csv_compact", notes="Edited free text",
        )
        save(invoice.pk, version, document)
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.Status.READY)
        self.assertEqual(invoice.original, self.source("inv_02.json"))
        self.assertEqual(invoice.original_document["subtotal"], "2800.00")
        for field in ("document_type", "invoice_number", "format"):
            self.assertEqual(invoice.document[field], invoice.original_document[field])
        self.assertNotIn("notes", invoice.document)
        for operation in (approve, reject):
            with self.assertRaises(WorkflowError):
                operation(invoice.pk, version)
        with self.assertRaises(WorkflowError):
            save(invoice.pk, version, document)
        self.assertTrue(approve(invoice.pk, invoice.version))
        self.assertEqual(self.stock("RNG-1001"), "10")

    def test_combined_lines_cannot_exceed_one_po_balance(self):
        line = json.loads(self.source("inv_01.json"))["lines"][0]
        invoice = self.changed_upload(
            "inv_01.json", lines=[line, {**line, "line_no": 2}], subtotal=1680, total=1715,
        )
        self.assertEqual(invoice.status, Invoice.Status.NEEDS_REVIEW)
        self.assertIn("PO-2026-031 CHN-2001 quantity 4 exceeds 2 remaining.", invoice.issues)
        self.assertFalse(approve(invoice.pk, invoice.version))
        self.assertEqual(self.stock("CHN-2001"), "4")
        self.assertEqual(self.received("PO-2026-031", "CHN-2001"), "0")

    def test_later_post_failure_rolls_back_stock_receipt_and_po(self):
        invoice = self.upload("inv_01.json")
        with connection.cursor() as cursor:
            cursor.execute("""
                CREATE TRIGGER reject_second_item BEFORE INSERT ON receipt_lines
                WHEN NEW.position = 2 BEGIN
                    SELECT RAISE(ABORT, 'test posting failure');
                END
            """)
        try:
            with self.assertRaisesRegex(IntegrityError, "test posting failure"):
                approve(invoice.pk, invoice.version)
            invoice.refresh_from_db()
            self.assertEqual(invoice.status, Invoice.Status.READY)
            self.assertEqual(invoice.version, 0)
            self.assertFalse(Receipt.objects.exists())
            self.assertFalse(ReceiptLine.objects.exists())
            self.assertEqual(self.stock("CHN-2001"), "4")
            self.assertEqual(self.received("PO-2026-031", "CHN-2001"), "0")
            self.assertEqual(PurchaseOrder.objects.get(pk="PO-2026-031").status, PurchaseOrder.Status.OPEN)
        finally:
            with connection.cursor() as cursor:
                cursor.execute("DROP TRIGGER reject_second_item")
        self.assertTrue(approve(invoice.pk, invoice.version))

    def test_posted_certificates_are_unique_across_invoices(self):
        first = self.upload("inv_09.json")
        first.document["lines"][0]["serial_numbers"].append("RPT-EXTRA-TEST")
        save(first.pk, first.version, first.document)
        first.refresh_from_db()
        self.assertTrue(approve(first.pk, first.version))
        self.assertEqual(Certificate.objects.count(), 3)
        second = self.upload("inv_08.json")
        second.document["lines"][0].update(
            unit_price="4200.00", amount="4200.00", serial_numbers=["rpt-extra-test"],
        )
        second.document.update(subtotal="4200.00", total="4245.00")
        save(second.pk, second.version, second.document)
        second.refresh_from_db()
        self.assertFalse(approve(second.pk, second.version))
        second.refresh_from_db()
        self.assertIn("Line 1 has a duplicate certificate RPT-EXTRA-TEST.", second.issues)
        self.assertEqual(self.stock("DIA-5003"), "1")

    def source(self, name):
        return (DATA_DIR / "invoices" / name).read_bytes()

    def upload(self, name):
        return Invoice.objects.get(pk=submit(name, self.source(name)))

    def changed_upload(self, name, **updates):
        source = json.loads(self.source(name))
        source.update(updates)
        return Invoice.objects.get(pk=submit(name, json.dumps(source).encode()))

    def stock(self, sku):
        return CatalogItem.objects.get(pk=sku).on_hand

    def received(self, po_number, sku):
        return PurchaseOrderLine.objects.get(order_id=po_number, item_id=sku).qty_received


def concurrent_receiving_result():
    """Exercise production transaction handling on a freshly migrated database."""
    from django.core.management import call_command

    call_command("migrate", verbosity=0)
    seed()
    filename = "inv_01.json"
    original = (DATA_DIR / "invoices" / filename).read_bytes()
    alternate = json.loads(original)
    alternate["invoice_number"] = "10482-ALTERNATE"
    invoices = [submit(filename, original), submit(filename, json.dumps(alternate).encode())]
    initial_states = list(Invoice.objects.order_by("pk").values_list("status", flat=True))
    barrier = Barrier(2, timeout=5)

    def attempt(invoice_id):
        # Django keeps each worker's connection in thread-local storage.
        try:
            barrier.wait()
            return approve(invoice_id, 0)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as workers:
        approvals = list(workers.map(attempt, invoices))
    return {
        "initial_states": initial_states,
        "approvals": sorted(approvals),
        "stock": CatalogItem.objects.get(pk="CHN-2001").on_hand,
        "receipts": Receipt.objects.count(),
        "final_states": list(Invoice.objects.order_by("status").values_list("status", flat=True)),
    }


class ConcurrentWorkflowTests(IsolatedTestCase):
    def test_concurrent_different_invoices_for_one_balance_allow_one_receipt(self):
        temporary = Path(self.enterContext(TemporaryDirectory()))
        project_root = Path(__file__).resolve().parents[1]
        run = subprocess.run(
            [sys.executable, "manage.py", "shell", "--no-imports", "-c",
             "import json; from tests.test_workflow import concurrent_receiving_result; "
             "print(json.dumps(concurrent_receiving_result()))"],
            cwd=project_root,
            env={**os.environ, "RECEIVING_DB": str(temporary / "concurrent.sqlite3")},
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(run.stdout), {
            "initial_states": ["ready", "ready"],
            "approvals": [False, True],
            "stock": "6",
            "receipts": 1,
            "final_states": ["needs_review", "received"],
        })
