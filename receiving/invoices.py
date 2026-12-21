"""One intake path and one explicit, atomic transition into inventory."""

from collections import defaultdict
from copy import deepcopy
from datetime import date
from decimal import Decimal
import re

from django.db import transaction

from .models import (
    CatalogItem, Certificate, Invoice, PurchaseOrder, PurchaseOrderLine, Receipt, ReceiptLine,
    Vendor, VendorSkuMapping,
)
from .parsing import MAX_UPLOAD_BYTES, ParseError, parse_invoice


class WorkflowError(ValueError):
    """The requested action cannot be applied to this version of the invoice."""


UNITS = {"EA": "each", "EACH": "each", "PZ": "each", "G": "gram", "GRAM": "gram", "DWT": "dwt"}


def _vendor(source, po):
    if source["format"] == "json":
        name = " ".join(source["vendor"].casefold().split())
        for vendor in Vendor.objects.all():
            registered = vendor.name.casefold()
            if name == registered:
                return vendor.pk
            if name == registered + " llc" and po and po.vendor_id == vendor.pk:
                return vendor.pk
    elif po:
        # The CSVs omit the vendor. Corroborate the PO with at least one known code.
        item_codes = [line["item_code"] for line in source["lines"]]
        if VendorSkuMapping.objects.filter(vendor_id=po.vendor_id, item_code__in=item_codes).exists():
            return po.vendor_id
    return ""


def _interpret(source):
    document = deepcopy(source)
    po = PurchaseOrder.objects.filter(pk=source["po_reference"]).first()
    vendor_id = document["vendor_id"] = _vendor(source, po)
    if vendor_id and source["format"] in ("csv_us", "csv_compact"):
        document["currency"] = po.currency
    for line in document["lines"]:
        line["po_number"] = document["po_reference"]
        if vendor_id and source["format"] == "csv_us":
            mapping = VendorSkuMapping.objects.select_related("item").filter(
                vendor_id=vendor_id, item_code=line["item_code"],
            ).first()
            if mapping:
                line["uom"] = mapping.item.unit
    return document


def _material(document):
    """Compare original business fields across layouts, ignoring prose and styling."""
    lines = []
    subtotal = Decimal(0)
    for line in document["lines"]:
        uom = line["uom"].upper()
        subtotal += Decimal(line["amount"] or 0)
        lines.append((
            line["item_code"], UNITS.get(uom, uom), Decimal(line["quantity_backordered"] or 0),
            tuple(Decimal(line[key]) if line[key] else None for key in ("quantity", "unit_price", "amount")),
            sorted(line["serial_numbers"]),
        ))
    charges = [(charge["type"], Decimal(charge["amount"] or 0)) for charge in document["charges"]]
    return (
        document["invoice_date"], document["po_reference"], document["currency"], lines, charges,
        Decimal(document["subtotal"]) if document["subtotal"] else subtotal,
        Decimal(document["tax"] or 0), Decimal(document["total"]) if document["total"] else None,
    )


def _number(value, label, issues, *, positive=False):
    # Recheck edited values before Decimal construction, bounding both magnitude and scale.
    if not re.fullmatch(r"[0-9]{1,10}(?:\.[0-9]{1,6})?", value) or Decimal(value) > 10**9:
        issues.append(f"{label} must be a nonnegative decimal up to 1 billion with at most 6 decimal places.")
        return Decimal(0)
    result = Decimal(value)
    if positive and not result:
        issues.append(f"{label} must be positive.")
    return result


def _check_totals(document, merchandise, issues):
    charges = sum(
        _number(charge["amount"], f"Charge {index}", issues)
        for index, charge in enumerate(document["charges"], 1)
    )
    if document["subtotal"] or document["format"] == "json":
        subtotal = _number(document["subtotal"], "Subtotal", issues)
        if subtotal != merchandise:
            issues.append(f"Subtotal {subtotal} differs from line amounts totaling {merchandise}.")
    tax = document["tax"] if document["format"] == "json" else document["tax"] or "0"
    expected = merchandise + charges + _number(tax, "Tax", issues)
    if document["total"] or document["format"] != "csv_compact":
        total = _number(document["total"], "Total", issues, positive=True)
        if total != expected:
            issues.append(f"Total {total} differs from merchandise, charges and tax totaling {expected}.")


def _check_certificates(line, item, quantity, label, seen, issues):
    numbers = line["serial_numbers"]
    if not item.serialized:
        if numbers:
            issues.append(f"{label} has certificates for a non-serialized SKU.")
        return
    if len(numbers) != quantity:
        issues.append(f"{label} needs one certificate per item. Found {len(numbers)} for {quantity}.")
    for raw in numbers:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,127}", raw.strip()):
            issues.append(f"{label} has an invalid certificate number.")
            return
        number = raw.strip().upper()
        if number in seen or Certificate.objects.filter(pk=number).exists():
            issues.append(f"{label} has a duplicate certificate {number}.")
            return
        seen.add(number)


def _match_item(vendor_id, line, label, issues):
    code = line["item_code"]
    line.setdefault("sku", "")
    if not vendor_id:
        return None
    mapped = VendorSkuMapping.objects.filter(vendor_id=vendor_id, item_code=code).first()
    if not code:
        issues.append(f"{label} needs an item code.")
    if mapped:
        if line["sku"] and line["sku"] != mapped.item_id:
            issues.append(f"{label} code {code} maps to {mapped.item_id}, conflicting with the selected SKU.")
        else:
            line["sku"] = mapped.item_id
            line.pop("manual_sku", None)
    elif VendorSkuMapping.objects.filter(item_code=code).exists():
        issues.append(f"{label} code {code} belongs to another vendor.")
    elif not line.get("manual_sku"):
        # A previously inferred SKU is not confirmation if the mapping disappears.
        line["sku"] = ""
        issues.append(f"{label} has unmapped code {code}. Verify and select a SKU on the vendor's PO.")
    item = CatalogItem.objects.filter(pk=line["sku"]).first()
    if line["sku"] and not item:
        issues.append(f"{label} has an unknown SKU.")
    return item


def _check_po(document, line, label, price, issues):
    rows = PurchaseOrderLine.objects.select_related("order").filter(
        item_id=line["sku"], order__vendor_id=document["vendor_id"],
        order__status=PurchaseOrder.Status.OPEN,
    ).order_by("order_id")
    selected = None
    for row in rows:
        remaining = Decimal(row.qty_ordered) - Decimal(row.qty_received)
        if remaining > 0:
            line["po_candidates"].append(row.order_id)
        if row.order_id == line["po_number"]:
            selected = row
            line["remaining"] = str(remaining)
            line["expected_cost"] = row.unit_cost
    if not selected:
        issues.append(
            f"{label} needs an open PO for this vendor and SKU. "
            f"Check {line['po_number'] or 'the missing reference'}."
        )
    else:
        if selected.order.currency != document["currency"]:
            issues.append(f"{label} PO currency is {selected.order.currency}.")
        if Decimal(selected.unit_cost) != price:
            issues.append(f"{label} unit price {price} differs from PO cost {selected.unit_cost}.")


def _validate(document):
    """Refresh matches and all editing/approval checks against the current database."""
    issues = []
    vendor_id = document["vendor_id"]
    vendor = Vendor.objects.filter(pk=vendor_id).first()
    if not vendor:
        issues.append("Vendor could not be verified. Select the vendor after checking the source.")
    elif document["currency"] != vendor.currency:
        issues.append(f"Expected vendor currency {vendor.currency}.")
    try:
        date.fromisoformat(document["invoice_date"])
    except ValueError:
        issues.append("Enter a valid invoice date.")
    if not document["lines"]:
        issues.append("Invoice has no merchandise lines.")

    merchandise = Decimal(0)
    seen = set()
    shipped = defaultdict(Decimal)
    backordered = defaultdict(Decimal)
    balances = {}
    for position, line in enumerate(document["lines"], 1):
        label = f"Line {position}"
        quantity = _number(line["quantity"], f"{label} quantity", issues, positive=True)
        backlog = _number(line["quantity_backordered"] or "0", f"{label} backorder", issues)
        price = _number(line["unit_price"], f"{label} unit price", issues, positive=True)
        amount = _number(line["amount"], f"{label} amount", issues, positive=True)
        merchandise += amount
        if quantity * price != amount:
            issues.append(f"{label} amount {amount} differs from quantity × price ({quantity * price}).")

        line.update(unit="", expected_cost="", remaining="", po_candidates=[])
        item = _match_item(vendor_id, line, label, issues)
        if not item:
            continue
        line["unit"] = item.unit
        if UNITS.get(line["uom"].upper()) != item.unit:
            issues.append(f"{label} unit {line['uom'] or '(missing)'} needs verification. Catalog expects {item.unit}.")
        if item.unit == "each" and (quantity % 1 or backlog % 1):
            issues.append(f"{label} requires whole units.")
        _check_certificates(line, item, quantity, label, seen, issues)
        _check_po(document, line, label, price, issues)
        if line["remaining"]:
            key = line["po_number"], line["sku"]
            shipped[key] += quantity
            backordered[key] += backlog
            balances[key] = Decimal(line["remaining"])

    for key, remaining in balances.items():
        po_number, sku = key
        if shipped[key] > remaining:
            issues.append(f"{po_number} {sku} quantity {shipped[key]} exceeds {remaining} remaining.")
        elif shipped[key] + backordered[key] > remaining:
            issues.append(f"{po_number} {sku} shipped and backordered quantities exceed {remaining} remaining.")
    _check_totals(document, merchandise, issues)
    return issues


def _claimed_invoice(vendor_id, number):
    return Invoice.objects.filter(vendor_id=vendor_id, invoice_number=number, identity_claimed=True).first()


def submit(filename: str, contents: bytes) -> int:
    if len(contents) > MAX_UPLOAD_BYTES:
        raise WorkflowError("Invoice exceeds the upload size limit.")
    try:
        source = parse_invoice(contents)
    except ParseError as error:
        return Invoice.objects.create(
            filename=filename, original=contents, status=Invoice.Status.INVALID, issues=[str(error)],
        ).pk

    with transaction.atomic():
        document = _interpret(source)
        vendor_id = document.get("vendor_id") or None
        number = document["invoice_number"].upper()
        duplicate_of = None
        if source["document_type"] != "INVOICE":
            status = Invoice.Status.UNSUPPORTED
            issues = [f"{source['document_type']} requires separate handling outside purchase receiving."]
        elif not number:
            status = Invoice.Status.INVALID
            issues = ["Invoice number is missing. Request a corrected document."]
        else:
            issues = _validate(document)
            status = Invoice.Status.NEEDS_REVIEW if issues else Invoice.Status.READY
            prior = _claimed_invoice(vendor_id, number)
            if prior:
                duplicate_of = prior
                previous = _interpret(prior.original_document)
                if _material(previous) == _material(document):
                    status = Invoice.Status.DUPLICATE
                    issues = [f"Duplicate of submission #{prior.pk} for the same vendor and invoice number."]
                else:
                    status = Invoice.Status.CONFLICT
                    issues = [
                        f"Changed content for the same vendor and invoice number. Review submission #{prior.pk}."
                    ]
        claimed = bool(vendor_id and status in (Invoice.Status.READY, Invoice.Status.NEEDS_REVIEW))
        return Invoice.objects.create(
            filename=filename, original=contents, status=status, issues=issues, original_document=source,
            document=document, vendor_id=vendor_id, invoice_number=number, identity_claimed=claimed,
            duplicate_of=duplicate_of,
        ).pk


def _current(invoice_id, version):
    invoice = Invoice.objects.filter(
        pk=invoice_id, version=version, status__in=(Invoice.Status.READY, Invoice.Status.NEEDS_REVIEW),
    ).first()
    if not invoice:
        raise WorkflowError("Invoice is unavailable, already processed or changed. Reload before continuing.")
    return invoice


def _copy_fields(target, edited, fields):
    if not isinstance(edited, dict):
        raise WorkflowError("Invalid invoice fields.")
    for field in fields:
        value = edited.get(field, target[field])
        if not isinstance(value, str) or len(value) > 160 or "\x00" in value:
            raise WorkflowError(f"Invalid value for {field}.")
        target[field] = value.strip()


def _apply_edits(document, edited):
    # Keep identity, type, layout and line structure under server control.
    if not isinstance(edited, dict):
        raise WorkflowError("Invalid invoice fields.")
    previous_vendor = document["vendor_id"]
    _copy_fields(document, edited, ("vendor_id", "invoice_date", "currency", "subtotal", "tax", "total"))
    for key in ("lines", "charges"):
        if not isinstance(edited.get(key), list) or len(edited[key]) != len(document[key]):
            raise WorkflowError("Corrections must keep the original lines and charges.")
    for charge, updated in zip(document["charges"], edited["charges"]):
        _copy_fields(charge, updated, ("amount",))
    for line, updated in zip(document["lines"], edited["lines"]):
        previous_sku, previous_code = line["sku"], line["item_code"]
        _copy_fields(line, updated, (
            "item_code", "sku", "po_number", "quantity", "quantity_backordered", "uom", "unit_price", "amount",
        ))
        if line["sku"] != previous_sku:
            line["manual_sku"] = bool(line["sku"])
        elif previous_code != line["item_code"] or previous_vendor != document["vendor_id"]:
            line.pop("manual_sku", None)
        numbers = updated.get("serial_numbers", line["serial_numbers"])
        if not isinstance(numbers, list) or len(numbers) > 500 or any(
            not isinstance(number, str) or len(number) > 160 for number in numbers
        ):
            raise WorkflowError("Invalid certificate list.")
        line["serial_numbers"] = numbers


def _store_review(invoice, document, issues):
    invoice.document = document
    invoice.issues = issues
    invoice.status = Invoice.Status.NEEDS_REVIEW if issues else Invoice.Status.READY
    invoice.vendor_id = document["vendor_id"] or None
    invoice.identity_claimed = bool(invoice.vendor_id)
    invoice.version += 1
    invoice.save(update_fields=["document", "issues", "status", "vendor", "identity_claimed", "version"])


def save(invoice_id: int, version: int, document: dict) -> None:
    with transaction.atomic():
        invoice = _current(invoice_id, version)
        current = invoice.document
        _apply_edits(current, document)
        vendor_id = current["vendor_id"]
        if vendor_id and not Vendor.objects.filter(pk=vendor_id).exists():
            raise WorkflowError("Select an existing vendor.")
        previous = _claimed_invoice(vendor_id, invoice.invoice_number)
        if previous and previous.pk != invoice_id:
            raise WorkflowError(f"This vendor and invoice number already belong to submission #{previous.pk}.")
        issues = _validate(current)
        _store_review(invoice, current, issues)


def _receive_line(receipt, position, line, currency):
    sku, po = line["sku"], line["po_number"]
    receipt_line = ReceiptLine.objects.create(
        receipt=receipt, position=position, item_id=sku, quantity=line["quantity"], unit=line["unit"],
        unit_cost=line["unit_price"], currency=currency, po_number=po,
    )
    Certificate.objects.bulk_create([
        Certificate(number=number.strip().upper(), receipt_line=receipt_line)
        for number in line["serial_numbers"]
    ])
    # SQLite's numeric operators can convert decimal strings to binary floats.
    quantity = Decimal(line["quantity"])
    stock = CatalogItem.objects.get(pk=sku)
    balance = PurchaseOrderLine.objects.get(order_id=po, item_id=sku)
    stock.on_hand = str(Decimal(stock.on_hand) + quantity)
    balance.qty_received = str(Decimal(balance.qty_received) + quantity)
    stock.save(update_fields=["on_hand"])
    balance.save(update_fields=["qty_received"])


def approve(invoice_id: int, version: int) -> bool:
    # SQLite's IMMEDIATE transaction serializes validation and posting across writers.
    with transaction.atomic():
        invoice = _current(invoice_id, version)
        document = invoice.document
        issues = _validate(document)
        if issues:
            _store_review(invoice, document, issues)
            return False
        if not invoice.identity_claimed or invoice.vendor_id != document["vendor_id"]:
            raise WorkflowError("Verify the invoice identity before posting.")

        receipt = Receipt.objects.create(invoice=invoice)
        for position, line in enumerate(document["lines"], 1):
            _receive_line(receipt, position, line, document["currency"])
        for po in {line["po_number"] for line in document["lines"]}:
            balances = PurchaseOrderLine.objects.filter(order_id=po)
            if all(Decimal(line.qty_ordered) == Decimal(line.qty_received) for line in balances):
                PurchaseOrder.objects.filter(pk=po).update(status=PurchaseOrder.Status.CLOSED)
        invoice.status = Invoice.Status.RECEIVED
        invoice.issues = []
        invoice.document = document
        invoice.version += 1
        invoice.save(update_fields=["status", "issues", "document", "version"])
        return True


def reject(invoice_id: int, version: int) -> None:
    with transaction.atomic():
        invoice = _current(invoice_id, version)
        invoice.status = Invoice.Status.REJECTED
        invoice.version += 1
        invoice.save(update_fields=["status", "version"])
