"""Exercise the Django reviewer through browser-style requests."""

import json
import re
from urllib.parse import urlencode

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase

from receiving.models import CatalogItem, Invoice, PurchaseOrderLine, ReceiptLine
from receiving.parsing import MAX_UPLOAD_BYTES
from receiving.seed import DATA_DIR, seed


class DjangoReviewerTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()

    def setUp(self):
        self.client = Client(enforce_csrf_checks=True, HTTP_HOST="localhost")

    def get_page(self, path):
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        return response

    def hidden(self, name, response):
        match = re.search(
            rb'name="' + name.encode("ascii") + rb'" value="([^"]+)"', response.content,
        )
        self.assertIsNotNone(match, f"Missing form field {name}")
        return match.group(1).decode("ascii")

    def fixture(self, name):
        return (DATA_DIR / "invoices" / name).read_bytes()

    def upload(self, name, raw, *, token=None, extra_fields=None, **request_options):
        listing = self.get_page("/")
        self.assertContains(listing, 'action="/upload"')
        if token is None:
            token = self.hidden("csrfmiddlewaretoken", listing)
        return self.client.post("/upload", {
            "file": SimpleUploadedFile(name, raw),
            "csrfmiddlewaretoken": token,
            **(extra_fields or {}),
        }, **request_options)

    def submit(self, name, raw=None):
        response = self.upload(name, self.fixture(name) if raw is None else raw)
        self.assertEqual(response.status_code, 303, response.content)
        path = response["Location"]
        self.assertRegex(path, r"^/invoices/[0-9]+$")
        return path

    def action(self, path, action, detail, **fields):
        form = {
            "version": self.hidden("version", detail),
            "csrfmiddlewaretoken": self.hidden("csrfmiddlewaretoken", detail),
            **fields,
        }
        return self.client.post(
            f"{path}/{action}", urlencode(form, doseq=True),
            content_type="application/x-www-form-urlencoded",
        )

    def assert_inventory(self, sku, quantity):
        inventory = self.get_page("/inventory")
        self.assertRegex(
            inventory.content.decode(),
            rf"<td>{sku}</td><td>[^<]+</td><td>{re.escape(quantity)}</td>",
        )

    def test_partial_receipt_persists_and_is_visible(self):
        path = self.submit("inv_04.json")
        detail = self.get_page(path)
        for text in ("Vendor original", "Interpreted invoice", "Ready for review", "CFS-JR5-Y", "FND-4003"):
            self.assertContains(detail, text)
        self.assert_inventory("FND-4003", "250")

        # A browser submits every visible field from the same form that displays the invoice.
        form = detail.context["review_form"]
        visible_values = {name: form[name].value() for name in form.fields}
        approval = self.action(path, "approve", detail, **visible_values)
        self.assertEqual(approval.status_code, 303, approval.content)
        self.assertEqual(approval["Location"], path)
        posted = self.get_page(path)
        self.assertContains(posted, "Posted receipt")
        self.assertContains(posted, "<td>FND-4003</td><td>120</td>")
        invoice = Invoice.objects.get()
        self.assertEqual(invoice.status, Invoice.Status.RECEIVED)
        self.assertEqual(ReceiptLine.objects.filter(receipt_id=invoice.pk).count(), 3)

        self.assert_inventory("FND-4003", "370")
        purchase_orders = self.get_page("/purchase-orders")
        self.assertContains(purchase_orders, "<h2>PO-2026-036</h2>")
        self.assertRegex(
            purchase_orders.content.decode(),
            r"<td>FND-4003</td><td>each</td><td>200</td>\s+<td>120</td><td>80</td>",
        )

        stale = self.action(path, "approve", detail)
        self.assertContains(stale, "View current invoice", status_code=409)
        self.assertEqual(ReceiptLine.objects.count(), 3)
        self.assert_inventory("FND-4003", "370")
        line = PurchaseOrderLine.objects.get(pk=("PO-2026-036", "FND-4003"))
        self.assertEqual(line.qty_received, "120")

    def test_staff_can_correct_financial_discrepancy_and_then_approve(self):
        path = self.submit("inv_02.json")
        detail = self.get_page(path)
        self.assertContains(detail, "Needs correction")
        response = self.action(path, "approve", detail)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response["Location"], f"{path}?check")
        blocked = self.get_page(response["Location"])
        self.assertContains(blocked, "Receipt blocked")
        self.assert_inventory("RNG-1001", "6")

        response = self.action(path, "save", blocked, subtotal="2750.00", total="2775.00")
        self.assertEqual(response.status_code, 303, response.content)
        self.assertEqual(response["Location"], f"{path}?saved")
        corrected = self.get_page(response["Location"])
        self.assertContains(corrected, "Corrections saved")
        self.assertContains(corrected, "Ready for review")
        self.assertContains(corrected, "2800.00")
        self.assertContains(corrected, 'name="subtotal" value="2750.00"')
        response = self.action(path, "approve", corrected)
        self.assertEqual(response.status_code, 303)
        self.assertContains(self.get_page(response["Location"]), "Posted receipt")
        self.assert_inventory("RNG-1001", "10")

    def test_vendor_text_is_escaped_and_staff_can_reject_without_receiving(self):
        document = json.loads(self.fixture("inv_07.json"))
        document["notes"] += " <script>alert(1)</script>"
        document["lines"][0]["description"] = "<strong>Untrusted markup</strong>"
        raw = json.dumps(document).encode("utf-8")
        path = self.submit("<img>.json", raw)
        detail = self.get_page(path)
        for text in (
            "Needs correction", "RECEIVED_NGX", "&lt;script&gt;alert(1)&lt;/script&gt;",
            "&lt;strong&gt;Untrusted markup&lt;/strong&gt;", "&lt;img&gt;.json",
        ):
            self.assertContains(detail, text)
        for tag in ("<script>", "<strong>Untrusted markup</strong>", "<img>"):
            self.assertNotContains(detail, tag)
        self.assertEqual(Invoice.objects.get().original, raw)

        response = self.action(path, "reject", detail)
        self.assertEqual(response.status_code, 303, response.content)
        rejected = self.get_page(response["Location"])
        self.assertContains(rejected, "Rejected")
        self.assertNotContains(rejected, "Approve saved values and receive")
        self.assert_inventory("EAR-3002", "2")
        self.assertFalse(ReceiptLine.objects.exists())

    def test_approval_blocks_unsaved_edits_and_preserves_the_draft(self):
        path = self.submit("inv_04.json")
        detail = self.get_page(path)
        rejected = self.action(path, "approve", detail, line_0_quantity="119")
        self.assertContains(rejected, "Save your edits before approving", status_code=409)
        self.assertContains(rejected, 'name="line_0_quantity" value="119"', status_code=409)
        self.assertContains(self.get_page(path), 'name="line_0_quantity" value="120"')
        self.assertEqual(Invoice.objects.get().version, 0)
        self.assertFalse(ReceiptLine.objects.exists())
        self.assert_inventory("FND-4003", "250")

    def test_csv_upload_links_the_repeat_to_its_json_submission(self):
        first = self.submit("inv_01.json")
        repeat = self.submit("inv_03.csv")
        detail = self.get_page(repeat)
        self.assertContains(detail, "Duplicate")
        self.assertContains(detail, f'href="{first}">View the earlier submission')
        self.assertContains(detail, "Customer PO")
        self.assertNotContains(detail, "Approve saved values and receive")

    def test_upload_and_review_require_the_local_form_token(self):
        invalid = self.upload("inv_01.json", self.fixture("inv_01.json"), token="incorrect")
        self.assertEqual(invalid.status_code, 403)
        self.assertContains(self.get_page("/"), "No invoices submitted")
        path = self.submit("inv_01.json")
        detail = self.get_page(path)
        response = self.action(path, "approve", detail, csrfmiddlewaretoken="incorrect")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.action(path, "approve", detail, csrfmiddlewaretoken="").status_code, 403)
        for action in ("save", "approve", "reject"):
            self.assertEqual(self.client.get(f"{path}/{action}").status_code, 404)
        self.assertContains(self.get_page(path), "Ready for review")

    def test_listener_checks_local_browser_host_and_port(self):
        for host, expected in (
            ("127.0.0.1:8000", 200), ("localhost:8000", 200), ("unexpected.example:8000", 403),
            ("localhost:1234", 403), ("localhost", 403),
        ):
            with self.subTest(host=host):
                result = self.client.get("/", HTTP_HOST=host, SERVER_PORT="8000")
                self.assertEqual(result.status_code, expected, result.content)

    def test_cross_origin_post_requires_an_allowed_origin_even_with_valid_token(self):
        raw = self.fixture("inv_01.json")
        rejected = self.upload("inv_01.json", raw, HTTP_ORIGIN="https://unexpected.example")
        self.assertEqual(rejected.status_code, 403)
        self.assertFalse(Invoice.objects.exists())
        accepted = self.upload("inv_01.json", raw, HTTP_ORIGIN="http://localhost")
        self.assertEqual(accepted.status_code, 303)

    def test_oversized_upload_is_refused_and_zero_byte_file_is_preserved(self):
        for size in (MAX_UPLOAD_BYTES + 1, MAX_UPLOAD_BYTES + 16_384):
            with self.subTest(size=size):
                self.assertEqual(self.upload("large.json", b"x" * size).status_code, 413)
                self.assertFalse(Invoice.objects.exists())
        path = self.submit("empty.json", b"")
        self.assertContains(self.get_page(path), "Invalid file")
        self.assertEqual(Invoice.objects.get().original, b"")

    def test_rejects_duplicate_review_fields_and_unknown_multipart_fields(self):
        raw = self.fixture("inv_04.json")
        for extra_fields in (
            {"comment": "unrecognized"},
            {"other": SimpleUploadedFile("second.json", b"{}")},
            {"file": [SimpleUploadedFile("one.json", b"{}"), SimpleUploadedFile("two.json", b"{}")]},
        ):
            with self.subTest(extra_fields=extra_fields.keys()):
                self.assertEqual(self.upload("inv_04.json", raw, extra_fields=extra_fields).status_code, 400)
                self.assertFalse(Invoice.objects.exists())
        path = self.submit("inv_04.json")
        detail = self.get_page(path)
        result = self.action(path, "approve", detail, line_0_quantity=["120", "121"])
        self.assertEqual(result.status_code, 400)
        self.assertFalse(ReceiptLine.objects.exists())
