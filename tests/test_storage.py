import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from django.test import TestCase

from receiving.models import CatalogItem, PurchaseOrder, PurchaseOrderLine, Vendor, VendorSkuMapping
from receiving.seed import DATA_DIR, seed


class StorageTests(TestCase):
    def test_seed_loads_reference_data_once_without_resetting_balances(self):
        seed()
        self.assertEqual(Vendor.objects.count(), 7)
        self.assertEqual(CatalogItem.objects.count(), 40)
        self.assertEqual(VendorSkuMapping.objects.count(), 36)
        self.assertEqual(PurchaseOrder.objects.count(), 10)
        self.assertEqual(PurchaseOrderLine.objects.count(), 21)

        CatalogItem.objects.filter(pk="MTL-6001").update(on_hand="5.125")
        po_lines = PurchaseOrderLine.objects.filter(item_id="MTL-6001")
        po_lines.update(qty_received="3.625")
        seed()
        self.assertEqual(CatalogItem.objects.get(pk="MTL-6001").on_hand, "5.125")
        self.assertEqual(po_lines.get().qty_received, "3.625")

    def test_bad_reference_file_rolls_back_seed_and_allows_retry(self):
        with TemporaryDirectory() as temporary:
            fixtures = Path(temporary)
            for name in ("vendors.csv", "catalog.csv", "vendor_sku_map.csv", "purchase_orders.json"):
                shutil.copyfile(DATA_DIR / name, fixtures / name)
            with (fixtures / "vendor_sku_map.csv").open("a", encoding="utf-8") as source:
                source.write("V01,TFC-INVALID,MISSING-SKU\n")
            with self.assertRaisesRegex(ValueError, "Cannot load reference data"):
                seed(data_dir=fixtures)

        self.assertFalse(Vendor.objects.exists())
        self.assertFalse(CatalogItem.objects.exists())
        seed()
        self.assertEqual(Vendor.objects.count(), 7)
