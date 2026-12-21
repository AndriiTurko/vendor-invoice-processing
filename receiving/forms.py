"""Forms for invoice intake and versioned review actions."""

from copy import deepcopy

from django import forms


HEADER_FIELDS = {
    "invoice_date": "Invoice date",
    "currency": "Currency",
    "subtotal": "Subtotal",
    "tax": "Tax",
    "total": "Total",
}
LINE_FIELDS = {
    "item_code": "Vendor item code",
    "sku": "Catalog SKU",
    "po_number": "Purchase order",
    "quantity": "Shipped quantity",
    "uom": "Invoice unit",
    "unit_price": "Unit cost",
    "amount": "Line amount",
    "quantity_backordered": "Backordered quantity",
    "serial_numbers": "Certificates (one per line)",
}


class UploadForm(forms.Form):
    file = forms.FileField(
        label="JSON or CSV file",
        allow_empty_file=True,
        widget=forms.ClearableFileInput(attrs={"accept": ".json,.csv"}),
        error_messages={"required": "Select an invoice file to upload."},
    )

    def clean_file(self):
        uploaded_file = self.cleaned_data["file"]
        if any(ord(character) < 32 or ord(character) == 127 for character in uploaded_file.name):
            raise forms.ValidationError("Select a file with a valid filename.")
        return uploaded_file


class ReviewVersionForm(forms.Form):
    version = forms.RegexField(
        r"\A[0-9]{1,18}\Z",
        strip=False,
        widget=forms.HiddenInput(),
        error_messages={
            "invalid": "Open the invoice again to get the current revision.",
            "required": "Open the invoice again to get the current revision.",
        },
    )

    def clean_version(self):
        return int(self.cleaned_data["version"])


class ReviewForm(ReviewVersionForm):
    def __init__(self, document, vendors, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.document = document
        self.fields["vendor_id"] = forms.CharField(
            label="Vendor",
            required=False,
            initial=document.get("vendor_id", ""),
            widget=forms.Select(choices=[("", "Choose vendor"), *vendors]),
        )
        self.header = [self["vendor_id"]]
        for name, label in HEADER_FIELDS.items():
            self.header.append(self._text_field(name, label, document.get(name, "")))

        self.charges = [
            self._text_field(f"charge_{index}", charge["type"], charge["amount"])
            for index, charge in enumerate(document.get("charges", []))
        ]
        self.lines = []
        for index, line in enumerate(document.get("lines", [])):
            fields = []
            for name, label in LINE_FIELDS.items():
                key = f"line_{index}_{name}"
                if name == "serial_numbers":
                    widget = forms.Textarea(attrs={"rows": 2})
                    value = "\n".join(line.get(name, []))
                else:
                    attributes = {"sku": "catalog-skus", "po_number": "po-numbers"}
                    widget = forms.TextInput(attrs={"list": attributes[name]} if name in attributes else {})
                    value = line.get(name, "")
                fields.append(self._text_field(key, label, value, widget=widget))
            self.lines.append((line, fields))

    def _text_field(self, name, label, value, **kwargs):
        self.fields[name] = forms.CharField(label=label, required=False, initial=value, **kwargs)
        return self[name]

    def corrected_document(self):
        corrected = deepcopy(self.document)
        for key in ("vendor_id", *HEADER_FIELDS):
            if key in self.data:
                corrected[key] = self.cleaned_data[key]
        for index, charge in enumerate(corrected.get("charges", [])):
            key = f"charge_{index}"
            if key in self.data:
                charge["amount"] = self.cleaned_data[key]
        for index, line in enumerate(corrected.get("lines", [])):
            for name in LINE_FIELDS:
                key = f"line_{index}_{name}"
                if key not in self.data:
                    continue
                value = self.cleaned_data[key]
                if name == "serial_numbers":
                    value = [entry.strip() for entry in value.splitlines() if entry.strip()]
                line[name] = value
        return corrected
