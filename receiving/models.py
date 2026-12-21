"""Django's model state for the receiving SQLite schema."""

from datetime import datetime, timezone

from django.db import models


def utc_timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class Vendor(models.Model):
    id = models.TextField(primary_key=True)
    name = models.TextField(unique=True)
    country = models.TextField()
    currency = models.TextField()
    ships_on_memo = models.BooleanField()

    class Meta:
        db_table = "vendors"


class CatalogItem(models.Model):
    sku = models.TextField(primary_key=True)
    name = models.TextField()
    category = models.TextField()
    unit = models.TextField()
    serialized = models.BooleanField()
    default_cost = models.TextField()
    on_hand = models.TextField()

    class Meta:
        db_table = "catalog"


class VendorSkuMapping(models.Model):
    pk = models.CompositePrimaryKey("vendor_id", "item_code")
    vendor = models.ForeignKey(Vendor, models.PROTECT, db_index=False)
    item_code = models.TextField()
    item = models.ForeignKey(CatalogItem, models.PROTECT, db_column="sku", db_index=False)

    class Meta:
        db_table = "vendor_sku_map"
        indexes = [models.Index(fields=["item_code"], name="vendor_item_codes")]


class PurchaseOrder(models.Model):
    class Status(models.TextChoices):
        OPEN = "open", "Open"
        CLOSED = "closed", "Closed"

    po_number = models.TextField(primary_key=True)
    vendor = models.ForeignKey(Vendor, models.PROTECT, db_index=False)
    order_date = models.TextField()
    currency = models.TextField()
    status = models.TextField(choices=Status.choices)

    class Meta:
        db_table = "purchase_orders"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(status__in=["open", "closed"]), name="purchase_order_status"
            ),
        ]


class PurchaseOrderLine(models.Model):
    pk = models.CompositePrimaryKey("order_id", "item_id")
    order = models.ForeignKey(PurchaseOrder, models.PROTECT, db_column="po_number", db_index=False)
    item = models.ForeignKey(CatalogItem, models.PROTECT, db_column="sku", db_index=False)
    qty_ordered = models.TextField()
    qty_received = models.TextField()
    unit_cost = models.TextField()

    class Meta:
        db_table = "po_lines"
        indexes = [models.Index(fields=["item"], name="po_lines_by_sku")]


class Invoice(models.Model):
    class Status(models.TextChoices):
        READY = "ready", "Ready"
        NEEDS_REVIEW = "needs_review", "Needs review"
        DUPLICATE = "duplicate", "Duplicate"
        CONFLICT = "conflict", "Conflict"
        INVALID = "invalid", "Invalid"
        UNSUPPORTED = "unsupported", "Unsupported"
        RECEIVED = "received", "Received"
        REJECTED = "rejected", "Rejected"

    id = models.AutoField(primary_key=True)
    filename = models.TextField()
    original = models.BinaryField()
    status = models.TextField(choices=Status.choices)
    issues = models.JSONField(default=list)
    original_document = models.JSONField(default=dict)
    document = models.JSONField(default=dict)
    vendor = models.ForeignKey(Vendor, models.PROTECT, null=True, db_index=False)
    invoice_number = models.TextField(default="")
    identity_claimed = models.BooleanField(default=False)
    duplicate_of = models.ForeignKey(
        "self", models.PROTECT, null=True, db_column="duplicate_of", db_index=False
    )
    version = models.IntegerField(default=0)
    created_at = models.TextField(default=utc_timestamp)

    class Meta:
        db_table = "invoices"
        constraints = [
            models.UniqueConstraint(
                fields=["vendor", "invoice_number"],
                condition=models.Q(identity_claimed=True),
                name="claimed_invoice_identity",
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=[
                    "ready", "needs_review", "duplicate", "conflict", "invalid",
                    "unsupported", "received", "rejected",
                ]),
                name="invoice_status",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(identity_claimed=False)
                    | (models.Q(vendor__isnull=False) & ~models.Q(invoice_number=""))
                ),
                name="claimed_invoice_requires_identity",
            ),
        ]


class Receipt(models.Model):
    invoice = models.OneToOneField(Invoice, models.PROTECT, primary_key=True)
    created_at = models.TextField(default=utc_timestamp)

    class Meta:
        db_table = "receipts"


class ReceiptLine(models.Model):
    id = models.AutoField(primary_key=True)
    receipt = models.ForeignKey(Receipt, models.PROTECT, db_column="invoice_id", db_index=False)
    position = models.IntegerField()
    item = models.ForeignKey(CatalogItem, models.PROTECT, db_column="sku", db_index=False)
    quantity = models.TextField()
    unit = models.TextField()
    unit_cost = models.TextField()
    currency = models.TextField()
    # SQLite enforces the composite foreign key to po_lines(po_number, sku).
    po_number = models.TextField(null=True)

    class Meta:
        db_table = "receipt_lines"
        constraints = [
            models.CheckConstraint(condition=models.Q(position__gt=0), name="receipt_line_position"),
            models.UniqueConstraint(fields=["receipt", "position"], name="receipt_line_unique_position"),
        ]


class Certificate(models.Model):
    number = models.TextField(primary_key=True, db_collation="nocase")
    receipt_line = models.ForeignKey(ReceiptLine, models.PROTECT, db_index=False)

    class Meta:
        db_table = "certificates"


class SeedState(models.Model):
    id = models.IntegerField(primary_key=True)

    class Meta:
        db_table = "seed_state"
        constraints = [
            models.CheckConstraint(condition=models.Q(id=1), name="seed_state_singleton"),
        ]
