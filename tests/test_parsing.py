import json
from decimal import Decimal
from pathlib import Path
from unittest import TestCase

from receiving.parsing import MAX_UPLOAD_BYTES, ParseError, parse_invoice


INVOICES = Path(__file__).resolve().parents[1] / "data" / "invoices"


class ParsingTests(TestCase):
    def fixture(self, name):
        return (INVOICES / name).read_bytes()

    def test_all_originals_are_supported_and_produce_serializable_values(self):
        expected = [
            ("json", "INVOICE", 3), ("json", "INVOICE", 3),
            ("csv_us", "INVOICE", 3), ("json", "INVOICE", 3),
            ("json", "MEMO", 2), ("csv_compact", "INVOICE", 3),
            ("json", "INVOICE", 2), ("json", "INVOICE", 1),
            ("json", "INVOICE", 1), ("json", "INVOICE", 1),
            ("json", "CREDIT_MEMO", 1), ("csv_eu", "INVOICE", 3),
        ]
        files = sorted(INVOICES.iterdir())
        self.assertEqual(len(files), len(expected))
        for path, result in zip(files, expected):
            with self.subTest(path=path.name):
                document = parse_invoice(path.read_bytes())
                self.assertEqual((document["format"], document["document_type"], len(document["lines"])), result)
                self.assertTrue(document["invoice_number"])
                self.assertTrue(document["invoice_date"])
                self.assertEqual(json.loads(json.dumps(document)), document)

    def test_us_csv_keeps_one_freight_and_total_and_omits_unsupplied_values(self):
        document = parse_invoice(self.fixture("inv_03.csv"))
        self.assertEqual(document["invoice_date"], "2026-11-03")
        self.assertEqual(Decimal(document["total"]), Decimal("2085.00"))
        self.assertEqual(document["charges"], [{"type": "FREIGHT", "amount": "35.00"}])
        self.assertEqual(document["lines"][0]["description"], '14K Yellow Rope Chain 2.5mm 18"')
        self.assertEqual(document["vendor"], "")
        self.assertEqual(document["currency"], "")
        self.assertEqual(document["lines"][0]["uom"], "")

    def test_compact_csv_separates_freight_from_merchandise(self):
        document = parse_invoice(self.fixture("inv_06.csv"))
        self.assertEqual(document["charges"], [{"type": "FREIGHT", "amount": "22.50"}])
        self.assertEqual(document["lines"][0]["uom"], "G")
        self.assertEqual(document["subtotal"], "")
        self.assertEqual(document["total"], "")

    def test_eu_csv_parses_day_first_and_comma_decimal(self):
        document = parse_invoice(self.fixture("inv_12.csv"))
        self.assertEqual(document["invoice_date"], "2026-05-04")
        self.assertEqual(document["currency"], "EUR")
        self.assertEqual(document["total"], "3422.00")
        self.assertEqual(document["lines"][0]["amount"], "1125.00")
        self.assertEqual(document["charges"], [{"type": "FREIGHT", "amount": "45.00"}])

    def test_backorders_certificates_and_credit_amounts_survive_parsing(self):
        partial = parse_invoice(self.fixture("inv_04.json"))
        self.assertEqual(partial["lines"][0]["quantity_backordered"], "80")
        diamond = parse_invoice(self.fixture("inv_09.json"))
        self.assertEqual(diamond["lines"][0]["serial_numbers"], ["RPT-7391190023", "RPT-7391190058"])
        credit = parse_invoice(self.fixture("inv_11.json"))
        self.assertEqual(credit["total"], "-92.50")

    def test_free_text_cannot_supply_document_type_or_turn_merchandise_into_summary(self):
        raw = self.fixture("inv_07.json")
        document = parse_invoice(raw)
        self.assertEqual(document["document_type"], "INVOICE")
        self.assertNotIn("status", document)
        altered = self.fixture("inv_12.csv").replace(b"Anello sigillo oro giallo 18K", b"TOTALE")
        self.assertEqual(len(parse_invoice(altered)["lines"]), 3)

    def test_missing_structured_values_are_visible_to_validation(self):
        document = parse_invoice(b'{"document_type":"INVOICE", "lines":[{}]}')
        self.assertEqual(document["invoice_number"], "")
        self.assertEqual(document["vendor"], "")
        self.assertEqual(document["lines"][0]["quantity"], "")

    def test_invalid_inputs_return_controlled_parse_errors(self):
        raw_csv = self.fixture("inv_03.csv")
        for raw in (
            b'{"document_type":"INVOICE", "lines":{}, "total":42}',
            b'{"document_type":"INVOICE", "document_type":"MEMO", "lines":[]}',
            b'{"document_type":"INVOICE", "lines":[], "total":NaN}',
            b'{"document_type":"INVOICE", "lines":[], "total":Infinity}',
            b'{"document_type":"INVOICE", "lines":[], "total":1e100}',
            b'{"document_type":"INVOICE", "lines":[], "total":0.0000001}',
            b'{"document_type":"INVOICE", "lines":[], "total":true}',
            b'{"document_type":"INVOICE", "lines":[], "invoice_number":"\\ud800"}',
            b'{"document_type":"INVOICE", "lines":[], "invoice_date":"2026-02-31"}',
            b'{"lines":[]}', b'{"document_type":', b'\xff', b'', b' ' * (MAX_UPLOAD_BYTES + 1),
            b"Description,Quantity\nTest,2", raw_csv + b"\nwrong,width\n",
            raw_csv.replace(b'"2,085.00"', b'"20,85.00"'),
            self.fixture("inv_12.csv").replace(b"1.125,00", b"11.25,00"),
        ):
            with self.subTest(raw=raw[:90]):
                with self.assertRaises(ParseError):
                    parse_invoice(raw)

    def test_repeated_csv_totals_must_agree(self):
        raw = self.fixture("inv_03.csv").replace(b'"2,085.00"', b'"2,086.00"', 1)
        with self.assertRaisesRegex(ParseError, "disagree on total"):
            parse_invoice(raw)

    def test_shipping_row_arithmetic_cannot_be_ignored(self):
        raw = self.fixture("inv_06.csv").replace(b",1,,22.50,22.50", b",2,,22.50,22.50")
        with self.assertRaisesRegex(ParseError, "shipping amount"):
            parse_invoice(raw)
