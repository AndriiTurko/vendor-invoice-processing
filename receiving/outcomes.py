"""Reproduce the assignment's unattended run in a separate database."""

import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
OUTCOMES_PATH = ROOT / "results" / "outcomes.json"
SAMPLE_FILES = tuple(
    f"inv_{number:02d}.{'csv' if number in {3, 6, 12} else 'json'}"
    for number in range(1, 13)
)


def _invoice_result(invoice):
    from .models import Invoice, ReceiptLine

    notes = " ".join(invoice.issues)
    if not notes and invoice.status == Invoice.Status.READY:
        notes = "Matched and validated. Waiting for staff approval."
    lines = ReceiptLine.objects.filter(receipt_id=invoice.pk).order_by("position")
    return {
        "file": invoice.filename,
        "status": invoice.status,
        "notes": notes,
        "received_lines": [
            {"sku": line.item_id, "quantity": line.quantity, "unit": line.unit, "po_number": line.po_number}
            for line in lines
        ],
    }


def _collect_fresh():
    """Initialize the child process with its own default database before importing ORM code."""
    import django
    from django.core.management import call_command
    from django.db import connections

    with TemporaryDirectory(prefix="invoice-outcomes-") as temporary:
        os.environ["RECEIVING_DB"] = str(Path(temporary) / "outcomes.sqlite3")
        os.environ["DJANGO_SETTINGS_MODULE"] = "receiving.settings"
        django.setup()

        from .invoices import submit
        from .models import CatalogItem, Invoice, PurchaseOrderLine
        from .seed import DATA_DIR, seed

        try:
            call_command("migrate", interactive=False, verbosity=0)
            seed()
            invoice_ids = [
                submit(filename, (DATA_DIR / "invoices" / filename).read_bytes())
                for filename in SAMPLE_FILES
            ]
            invoices = Invoice.objects.in_bulk(invoice_ids)
            inventory = dict(CatalogItem.objects.order_by("sku").values_list("sku", "on_hand"))
            purchase_orders = {}
            for line in PurchaseOrderLine.objects.order_by("order_id", "item_id"):
                purchase_orders.setdefault(line.order_id, {})[line.item_id] = line.qty_received
            return {
                "invoices": [_invoice_result(invoices[invoice_id]) for invoice_id in invoice_ids],
                "inventory": inventory,
                "purchase_orders": purchase_orders,
            }
        finally:
            connections.close_all()


def collect():
    child = subprocess.run(
        [
            sys.executable, "-c",
            "import json; from receiving.outcomes import _collect_fresh; print(json.dumps(_collect_fresh()))",
        ],
        cwd=ROOT, capture_output=True, encoding="utf-8",
    )
    if child.returncode:
        raise RuntimeError(child.stderr.strip() or "Unable to collect fixture outcomes.")
    return json.loads(child.stdout)


def write(path=OUTCOMES_PATH):
    result = collect()
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = None
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete=False
        ) as output:
            pending = Path(output.name)
            json.dump(result, output, ensure_ascii=False, indent=2)
            output.write("\n")
        pending.replace(path)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)
    return path
