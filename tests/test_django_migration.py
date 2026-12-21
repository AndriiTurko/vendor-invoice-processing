"""Fresh database and pre-Django database migration regression tests."""

import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from unittest import TestCase

from django.db import IntegrityError, connections
from django.db.migrations.exceptions import IrreversibleError, MigrationSchemaMissing
from django.db.migrations.executor import MigrationExecutor

from receiving.migrations._legacy_schema import SCHEMA
from receiving.models import (
    Certificate, Invoice, PurchaseOrderLine, Receipt, ReceiptLine, VendorSkuMapping,
)
from receiving.seed import seed


TARGET = ("receiving", "0001_initial")


class InitialMigrationTests(TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(directory) / "migration.sqlite3"
        self.alias = "receiving_migration_test"
        connections.databases[self.alias] = {
            **connections.databases["default"],
            "NAME": self.path,
        }
        self.addCleanup(connections.databases.pop, self.alias)
        self.connection = connections[self.alias]
        self.addCleanup(connections.__delitem__, self.alias)
        self.addCleanup(self.connection.close)

    def migrate(self, target=TARGET):
        return MigrationExecutor(self.connection).migrate([target])

    def make_legacy_database(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript(SCHEMA)
            db.execute("PRAGMA foreign_keys = ON")
            db.executescript("""
                INSERT INTO vendors VALUES ('vendor', 'Jewelry Vendor', 'US', 'USD', 0);
                INSERT INTO catalog VALUES ('sku', 'Ring', 'jewelry', 'each', 1, '12.30', '12');
                INSERT INTO vendor_sku_map VALUES ('vendor', 'ring', 'sku');
                INSERT INTO purchase_orders VALUES ('po', 'vendor', '2026-03-01', 'USD', 'open');
                INSERT INTO po_lines VALUES ('po', 'sku', '10', '2', '12.30');
                INSERT INTO purchase_orders VALUES ('other-po', 'vendor', '2026-03-02', 'USD', 'open');
                INSERT INTO invoices (
                    id, filename, original, status, issues, original_document, document,
                    vendor_id, invoice_number, identity_claimed, version
                ) VALUES (
                    8, 'original.csv', X'0080FF0A', 'received', '[]',
                    '{"quantity":"3"}', '{"quantity":"2"}', 'vendor', 'IN-8', 1, 4
                );
                INSERT INTO invoices (
                    id, filename, original, status, vendor_id, invoice_number, duplicate_of
                ) VALUES (9, 'repeat.json', X'7B7D', 'duplicate', 'vendor', 'IN-8', 8);
                INSERT INTO receipts (invoice_id) VALUES (8);
                INSERT INTO receipt_lines VALUES (2, 8, 1, 'sku', '2', 'each', '12.30', 'USD', 'po');
                INSERT INTO certificates VALUES ('Cert-1', 2);
                INSERT INTO seed_state VALUES (1);
                CREATE TABLE unrelated_data (id INTEGER PRIMARY KEY);
                INSERT INTO unrelated_data VALUES (42);
            """)

    def snapshot(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            schema = db.execute(
                "SELECT type, name, tbl_name, sql FROM sqlite_schema "
                "WHERE tbl_name <> 'django_migrations' AND name <> 'sqlite_sequence' "
                "ORDER BY type, name"
            ).fetchall()
            rows = {
                name: db.execute(f'SELECT * FROM "{name}" ORDER BY 1').fetchall()
                for kind, name, _, _ in schema if kind == "table"
            }
        return schema, rows

    def test_adopts_populated_legacy_database_without_rewriting(self):
        self.make_legacy_database()
        before = self.snapshot()
        self.migrate()
        seed(using=self.alias)
        self.migrate()
        self.assertEqual(self.snapshot(), before)

        invoice = Invoice.objects.using(self.alias).get(pk=8)
        self.assertEqual((invoice.original, invoice.version), (b"\x00\x80\xff\n", 4))
        self.assertEqual(invoice.original_document, {"quantity": "3"})
        self.assertEqual(invoice.document, {"quantity": "2"})
        self.assertEqual(invoice.vendor.name, "Jewelry Vendor")
        self.assertEqual(Invoice.objects.using(self.alias).get(pk=9).duplicate_of_id, 8)
        self.assertEqual(Receipt.objects.using(self.alias).get(pk=8).invoice_id, 8)
        received = ReceiptLine.objects.using(self.alias).get(pk=2)
        self.assertEqual((received.receipt_id, received.item_id, received.po_number), (8, "sku", "po"))
        self.assertEqual(received.unit_cost, "12.30")
        self.assertEqual(Certificate.objects.using(self.alias).get(pk="cert-1").receipt_line_id, 2)
        self.assertEqual(VendorSkuMapping.objects.using(self.alias).get(pk=("vendor", "ring")).item_id, "sku")
        self.assertEqual(PurchaseOrderLine.objects.using(self.alias).get(pk=("po", "sku")).qty_received, "2")

    def test_legacy_protections_survive_adoption(self):
        self.make_legacy_database()
        self.migrate()
        for change in (
            lambda: Invoice.objects.using(self.alias).filter(pk=8).update(filename="changed.json"),
            lambda: Invoice.objects.using(self.alias).filter(pk=8).update(status="unknown"),
            lambda: Invoice.objects.using(self.alias).filter(pk=9).update(identity_claimed=True),
            lambda: Certificate.objects.using(self.alias).create(number="cert-1", receipt_line_id=2),
            lambda: ReceiptLine.objects.using(self.alias).filter(pk=2).update(po_number="other-po"),
        ):
            with self.subTest(change=change), self.assertRaises(IntegrityError):
                change()

        before = self.snapshot()
        with self.assertRaises(IrreversibleError):
            self.migrate(("receiving", None))
        self.assertEqual(self.snapshot(), before)

    def test_rejects_partial_or_changed_schema_before_domain_writes(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE vendors (id TEXT PRIMARY KEY NOT NULL)")
        before = self.snapshot()
        with self.assertRaisesRegex(RuntimeError, "Schema differs"):
            self.migrate()
        self.assertEqual(self.snapshot(), before)
        self.connection.close()
        self.path.unlink()

        self.make_legacy_database()
        for ddl in (
            "DROP TRIGGER preserve_invoice_source",
            "CREATE INDEX unexpected_domain_index ON invoices(filename)",
        ):
            with self.subTest(ddl=ddl):
                with closing(sqlite3.connect(self.path)) as db, db:
                    db.execute(ddl)
                before = self.snapshot()
                with self.assertRaisesRegex(RuntimeError, "Schema differs"):
                    self.migrate()
                self.assertEqual(self.snapshot(), before)
                self.connection.close()
                self.path.unlink()
                self.make_legacy_database()

    def test_rejects_legacy_foreign_key_violations_before_domain_writes(self):
        self.make_legacy_database()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("PRAGMA foreign_keys = OFF")
            db.execute("UPDATE receipt_lines SET po_number = 'unknown' WHERE id = 2")
        before = self.snapshot()
        with self.assertRaisesRegex(MigrationSchemaMissing, "receipt_lines.*invalid foreign key"):
            self.migrate()
        self.assertEqual(self.snapshot(), before)

    def test_fresh_migration_builds_exact_legacy_schema(self):
        self.migrate()
        fresh_schema, fresh_rows = self.snapshot()
        self.assertTrue(all(not rows for rows in fresh_rows.values()))
        self.connection.close()
        self.path.unlink()

        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript(SCHEMA)
        legacy_schema, _ = self.snapshot()
        self.assertEqual(fresh_schema, legacy_schema)
