"""Read the supplied invoice layouts into an editable, JSON-compatible document."""

import csv
import io
import json
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation


MAX_UPLOAD_BYTES = 1_048_576
MAX_LINES = 500
MAX_VALUE = Decimal("1000000000")
MAX_SCALE = 6


class ParseError(ValueError):
    """The file could not be interpreted without guessing at its data."""


CSV_HEADERS = {
    "csv_us": (
        "Invoice No", "Invoice Date", "Customer PO", "Item", "Description", "Qty",
        "Price", "Ext Price", "Freight", "Invoice Total",
    ),
    "csv_compact": (
        "INVOICE", "DATE", "PO", "CODE", "DESCRIPTION", "QTY", "UM", "PRICE", "AMOUNT",
    ),
    "csv_eu": (
        "Numero", "Data", "Valuta", "Rif. Ordine", "Codice", "Descrizione", "Q.ta",
        "U.M.", "Prezzo", "Importo",
    ),
}
NUMBER_PATTERNS = {
    "plain": re.compile(r"[+-]?[0-9]+(?:\.[0-9]+)?"),
    "us": re.compile(r"[+-]?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?"),
    "eu": re.compile(r"[+-]?(?:[0-9]+|[0-9]{1,3}(?:\.[0-9]{3})+)(?:,[0-9]+)?"),
}


def _text(value, label, maximum=160):
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > maximum or "\x00" in value:
        raise ParseError(f"{label} must be text of at most {maximum} characters.")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ParseError(f"{label} contains invalid Unicode.") from exc
    return value.strip()


def _date(value, pattern):
    value = _text(value, "Invoice date")
    if not value:
        return ""
    try:
        return datetime.strptime(value, pattern).date().isoformat()
    except ValueError as exc:
        raise ParseError("Invoice date is invalid for this layout.") from exc


def _number(value, label, style="plain"):
    if value is None:
        return ""
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return ""
        if len(value) > 40 or not NUMBER_PATTERNS[style].fullmatch(value):
            raise ParseError(f"{label} has an invalid number for this layout.")
        if style == "us":
            value = value.replace(",", "")
        elif style == "eu":
            value = value.replace(".", "").replace(",", ".")
        value = Decimal(value)
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ParseError(f"{label} must be a finite decimal.")
    if value.copy_abs() > MAX_VALUE or value.as_tuple().exponent < -MAX_SCALE:
        raise ParseError(f"{label} exceeds the supported magnitude or decimal precision.")
    if value.is_zero():
        return "0"
    return format(value, "f")


def _fields(value, label):
    if not isinstance(value, dict):
        raise ParseError(f"{label} must be an object.")
    return value


def _rows(value, label):
    if not isinstance(value, list) or len(value) > MAX_LINES:
        raise ParseError(f"{label} must be a list of at most {MAX_LINES} entries.")
    return value


def _unique_fields(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ParseError("JSON has a repeated object key.")
        obj[key] = value
    return obj


def _json_number(token):
    if len(token) > 40:
        raise ParseError("JSON number is too long.")
    try:
        value = Decimal(token)
    except InvalidOperation as exc:
        raise ParseError("JSON contains an invalid number.") from exc
    if not value.is_finite():
        raise ParseError("JSON contains a non-finite number.")
    return value


def _json_document(source):
    try:
        record = json.loads(
            source, parse_int=_json_number, parse_float=_json_number,
            parse_constant=_json_number, object_pairs_hook=_unique_fields,
        )
    except (json.JSONDecodeError, RecursionError) as exc:
        raise ParseError("Invalid JSON document.") from exc
    record = _fields(record, "Invoice")
    document_type = _text(record.get("document_type"), "Document type").upper()
    if not document_type:
        raise ParseError("JSON is missing its document type.")
    vendor = record.get("vendor")
    if vendor is not None:
        vendor = _fields(vendor, "Vendor").get("name")
    document = {
        "format": "json", "document_type": document_type,
        "vendor": _text(vendor, "Vendor name"),
        "invoice_number": _text(record.get("invoice_number"), "Invoice number"),
        "invoice_date": _date(record.get("invoice_date"), "%Y-%m-%d"),
        "currency": _text(record.get("currency"), "Currency").upper(),
        "po_reference": _text(record.get("po_reference"), "PO reference"),
        "subtotal": _number(record.get("subtotal"), "Subtotal"),
        "tax": _number(record.get("tax"), "Tax"),
        "total": _number(record.get("total"), "Total"),
        "charges": [], "lines": [],
    }
    for index, row in enumerate(_rows(record.get("lines"), "Lines"), 1):
        label = f"Line {index}"
        row = _fields(row, label)
        serials = _rows(row.get("serial_numbers", []), f"{label} certificates")
        document["lines"].append({
            "item_code": _text(row.get("item_code"), f"{label} item code"),
            "description": _text(row.get("description"), f"{label} description", 4096),
            "quantity": _number(row.get("quantity"), f"{label} quantity"),
            "uom": _text(row.get("uom"), f"{label} unit").upper(),
            "unit_price": _number(row.get("unit_price"), f"{label} unit cost"),
            "amount": _number(row.get("amount"), f"{label} amount"),
            "quantity_backordered": _number(row.get("quantity_backordered"), f"{label} backorder"),
            "serial_numbers": [_text(value, f"{label} certificate") for value in serials],
        })
    for index, row in enumerate(_rows(record.get("charges", []), "Charges"), 1):
        label = f"Charge {index}"
        row = _fields(row, label)
        document["charges"].append({
            "type": _text(row.get("type"), f"{label} type"),
            "amount": _number(row.get("amount"), f"{label} amount"),
        })
    return document


def _csv_records(source):
    for delimiter in (",", ";"):
        reader = csv.reader(io.StringIO(source, newline=""), delimiter=delimiter, strict=True)
        try:
            header = tuple(cell.strip() for cell in next(reader, []))
        except csv.Error:
            continue
        for layout, columns in CSV_HEADERS.items():
            if len(header) == len(columns) and set(header) == set(columns):
                rows = []
                try:
                    for row in reader:
                        if not row:
                            continue
                        if len(row) != len(header):
                            raise ParseError(f"CSV row {reader.line_num} has the wrong number of columns.")
                        rows.append(dict(zip(header, row)))
                        if len(rows) > MAX_LINES:
                            raise ParseError(f"CSV has more than {MAX_LINES} rows.")
                except csv.Error as exc:
                    raise ParseError(f"CSV row {reader.line_num} is malformed.") from exc
                if not rows:
                    raise ParseError("CSV contains headers but no invoice rows.")
                return layout, rows
    raise ParseError("CSV headers do not match a supported invoice layout.")


def _repeated(rows, column, label, normalize, *, numeric=False):
    first = normalize(rows[0][column])
    for row in rows[1:]:
        value = normalize(row[column])
        if value != first and not (numeric and value and first and Decimal(value) == Decimal(first)):
            raise ParseError(f"CSV rows disagree on {label.lower()}.")
    return first


def _csv_document(source):
    layout, rows = _csv_records(source)
    # Column names are assigned by the recognized schema, even when the file reorders them.
    columns = CSV_HEADERS[layout]
    if layout == "csv_us":
        invoice, date, po, code, description, qty, price, amount, freight, total = columns
        currency = unit = charge_code = None
        date_pattern = "%m/%d/%Y"
        style = "us"
    elif layout == "csv_compact":
        invoice, date, po, code, description, qty, unit, price, amount = columns
        currency = freight = total = None
        charge_code = "FREIGHT"
        date_pattern = "%Y-%m-%d"
        style = "us"
    else:
        invoice, date, currency, po, code, description, qty, unit, price, amount = columns
        freight = total = None
        charge_code = "SPED"
        date_pattern = "%d/%m/%Y"
        style = "eu"
    document = {
        "format": layout, "document_type": "INVOICE", "vendor": "",
        "invoice_number": _repeated(rows, invoice, "Invoice number", lambda value: _text(value, "Invoice number")),
        "invoice_date": _repeated(rows, date, "Invoice date", lambda value: _date(value, date_pattern)),
        "po_reference": _repeated(rows, po, "PO reference", lambda value: _text(value, "PO reference")),
        "currency": "", "subtotal": "", "tax": "", "total": "", "charges": [], "lines": [],
    }
    if currency:
        document["currency"] = _repeated(rows, currency, "Currency", lambda value: _text(value, "Currency").upper())
    if freight:
        charge = _repeated(rows, freight, "Freight", lambda value: _number(value, "Freight", style), numeric=True)
        if charge:
            document["charges"].append({"type": "FREIGHT", "amount": charge})
    if total:
        document["total"] = _repeated(rows, total, "Total", lambda value: _number(value, "Total", style), numeric=True)
    for index, row in enumerate(rows, 1):
        label = f"CSV data row {index}"
        line = {
            "item_code": _text(row[code], f"{label} item code"),
            "description": _text(row[description], f"{label} description", 4096),
            "quantity": _number(row[qty], f"{label} quantity", style),
            "uom": _text(row[unit], f"{label} unit").upper() if unit else "",
            "unit_price": _number(row[price], f"{label} unit cost", style),
            "amount": _number(row[amount], f"{label} amount", style),
            "quantity_backordered": "", "serial_numbers": [],
        }
        if charge_code and line["item_code"] == charge_code:
            if not all(line[field] for field in ("quantity", "unit_price", "amount")):
                raise ParseError(f"{label} is missing shipping quantity, price, or amount.")
            if Decimal(line["quantity"]) * Decimal(line["unit_price"]) != Decimal(line["amount"]):
                raise ParseError(f"{label} shipping amount differs from quantity times price.")
            document["charges"].append({"type": "FREIGHT", "amount": line["amount"]})
        elif (
            layout == "csv_eu" and index == len(rows) and len(rows) > 1 and line["amount"]
            and not any(line[field] for field in ("item_code", "quantity", "uom", "unit_price"))
        ):
            document["total"] = line["amount"]
        else:
            document["lines"].append(line)
    return document


def parse_invoice(contents: bytes) -> dict:
    """Parse an invoice by content and leave absent source values blank."""
    if not contents or len(contents) > MAX_UPLOAD_BYTES:
        raise ParseError(f"File must be between 1 and {MAX_UPLOAD_BYTES:,} bytes.")
    try:
        source = contents.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ParseError("Invoice files must be UTF-8 encoded.") from exc
    source = source.lstrip()
    if not source or "\x00" in source:
        raise ParseError("Invoice is empty or contains binary data.")
    if source.startswith(("{", "[")):
        return _json_document(source)
    return _csv_document(source)
