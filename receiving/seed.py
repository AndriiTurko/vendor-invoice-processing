"""Validate and load the shipped reference data through the Django ORM."""

import csv
import json
import re
from datetime import date
from decimal import Decimal
from pathlib import Path

from django.db import IntegrityError, transaction

from .models import CatalogItem, PurchaseOrder, PurchaseOrderLine, SeedState, Vendor, VendorSkuMapping


DATA_DIR = Path(__file__).resolve().parents[1] / "data"


def _csv_rows(path, columns):
    with path.open(encoding="utf-8-sig", newline="") as source:
        rows = csv.DictReader(source, strict=True)
        if rows.fieldnames != columns.split():
            raise ValueError(f"{path.name}: unexpected header")
        found = False
        for row in rows:
            found = True
            if None in row or any(not value or not value.strip() for value in row.values()):
                raise ValueError(f"{path.name}:{rows.line_num}: incomplete row")
            yield row
        if not found:
            raise ValueError(f"{path.name}: no reference rows")


def _flag(raw):
    if raw not in {"true", "false"}:
        raise ValueError(f"Expected true or false, got {raw!r}")
    return raw == "true"


def _decimal(raw):
    if not isinstance(raw, str) or not re.fullmatch(r"[0-9]{1,10}(?:\.[0-9]{1,6})?", raw):
        raise ValueError(f"Invalid reference-data decimal {raw!r}")
    return Decimal(raw)


def _code(raw, length):
    if not isinstance(raw, str) or not re.fullmatch(rf"[A-Z]{{{length}}}", raw):
        raise ValueError(f"Invalid reference-data code {raw!r}")
    return raw


def _seed_order(using, order):
    number = order["po_number"]
    order_date = date.fromisoformat(order["order_date"])
    if not isinstance(number, str) or not number.strip():
        raise ValueError("Purchase order number is missing")
    PurchaseOrder.objects.using(using).create(
        po_number=number, vendor_id=order["vendor_id"], order_date=order_date.isoformat(),
        currency=_code(order["currency"], 3), status=order["status"],
    )
    if not isinstance(order["lines"], list) or not order["lines"]:
        raise ValueError(f"{number}: no purchase order lines")
    outstanding = False
    for line in order["lines"]:
        ordered = _decimal(line["qty_ordered"])
        received = _decimal(line["qty_received"])
        if ordered <= 0 or received > ordered:
            raise ValueError(f"{number}/{line['sku']}: invalid ordered or received quantity")
        outstanding |= received < ordered
        PurchaseOrderLine.objects.using(using).create(
            order_id=number, item_id=line["sku"], qty_ordered=str(ordered),
            qty_received=str(received), unit_cost=str(_decimal(line["unit_cost"])),
        )
    if outstanding != (order["status"] == PurchaseOrder.Status.OPEN):
        raise ValueError(f"{number}: status disagrees with PO balances")


def _load_reference_data(using, data_dir):
    for vendor in _csv_rows(data_dir / "vendors.csv", "vendor_id name country currency ships_on_memo"):
        Vendor.objects.using(using).create(
            id=vendor["vendor_id"], name=vendor["name"],
            country=_code(vendor["country"], 2), currency=_code(vendor["currency"], 3),
            ships_on_memo=_flag(vendor["ships_on_memo"]),
        )
    catalog_columns = "sku name category unit serialized default_cost on_hand"
    for item in _csv_rows(data_dir / "catalog.csv", catalog_columns):
        on_hand = _decimal(item["on_hand"])
        if item["unit"] not in {"each", "gram", "dwt"}:
            raise ValueError(f"{item['sku']}: unrecognized catalog unit")
        if item["unit"] == "each" and on_hand != on_hand.to_integral_value():
            raise ValueError(f"{item['sku']}: fractional stock for an each item")
        CatalogItem.objects.using(using).create(
            sku=item["sku"], name=item["name"], category=item["category"], unit=item["unit"],
            serialized=_flag(item["serialized"]), default_cost=str(_decimal(item["default_cost"])),
            on_hand=str(on_hand),
        )
    for mapping in _csv_rows(data_dir / "vendor_sku_map.csv", "vendor_id vendor_item_code sku"):
        VendorSkuMapping.objects.using(using).create(
            vendor_id=mapping["vendor_id"], item_code=mapping["vendor_item_code"], item_id=mapping["sku"],
        )
    orders = json.loads((data_dir / "purchase_orders.json").read_text(encoding="utf-8"))
    if not isinstance(orders, list) or not orders:
        raise ValueError("purchase_orders.json: expected a list of orders")
    for order in orders:
        _seed_order(using, order)


def seed(using="default", data_dir=DATA_DIR):
    """Seed migrated tables once, preserving any live balances."""
    try:
        with transaction.atomic(using=using):
            if SeedState.objects.using(using).filter(pk=1).exists():
                return
            _load_reference_data(using, data_dir)
            SeedState.objects.using(using).create(pk=1)
    except (OSError, IntegrityError, csv.Error, KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"Cannot load reference data: {exc}") from exc
