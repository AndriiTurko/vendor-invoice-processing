"""Staff intake, invoice review, and persisted inventory and PO views."""

from decimal import Decimal
from sqlite3 import SQLITE_BUSY, SQLITE_LOCKED

from django.db import OperationalError
from django.db.models import Prefetch
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.http import require_safe

from . import invoices
from .forms import HEADER_FIELDS, LINE_FIELDS, ReviewForm, ReviewVersionForm, UploadForm
from .models import CatalogItem, Invoice, PurchaseOrder, PurchaseOrderLine, ReceiptLine, Vendor
from .parsing import MAX_UPLOAD_BYTES


REVIEWABLE = {Invoice.Status.READY, Invoice.Status.NEEDS_REVIEW}
STATUS_LABELS = {
    Invoice.Status.READY: "Ready for review",
    Invoice.Status.NEEDS_REVIEW: "Needs correction",
    Invoice.Status.INVALID: "Invalid file",
    Invoice.Status.UNSUPPORTED: "Unsupported document",
    Invoice.Status.DUPLICATE: "Duplicate",
    Invoice.Status.CONFLICT: "Conflicting repeat",
    Invoice.Status.RECEIVED: "Received",
    Invoice.Status.REJECTED: "Rejected",
}
MATCH_FIELDS = {
    "unit": "Catalog unit",
    "expected_cost": "PO unit cost",
    "remaining": "PO quantity remaining",
}


def _error(request, message, status, *, title="Request unavailable", invoice_id=None):
    return render(request, "receiving/error.html", {
        "title": title, "message": message, "invoice_id": invoice_id,
    }, status=status)


def _redirect(invoice_id, notice=""):
    location = reverse("invoice-detail", args=[invoice_id])
    return HttpResponse(status=303, headers={"Location": f"{location}?{notice}" if notice else location})


def _database_error(request, exc):
    if getattr(exc.__cause__, "sqlite_errorcode", None) not in {SQLITE_BUSY, SQLITE_LOCKED}:
        raise exc
    return _error(request, "Return to the invoice and retry the action.", 503, title="Database busy")


@require_safe
def invoice_list(request):
    return _render_invoice_list(request, UploadForm())


def _render_invoice_list(request, form, *, status=200):
    invoices = Invoice.objects.select_related("vendor").defer(
        "original", "original_document", "document", "issues",
    ).order_by("-id")
    return render(request, "receiving/invoice_list.html", {
        "title": "Invoices", "upload_form": form,
        "submissions": [(invoice, STATUS_LABELS[invoice.status]) for invoice in invoices],
    }, status=status)


def upload(request):
    if request.method != "POST":
        raise Http404
    if (
        request.content_type != "multipart/form-data"
        or request.FILES.keys() - {"file"}
        or request.POST.keys() - {"csrfmiddlewaretoken"}
        or len(request.FILES.getlist("file")) > 1
        or len(request.POST.getlist("csrfmiddlewaretoken")) > 1
    ):
        return _error(request, "Invalid upload fields.", 400)
    form = UploadForm(request.POST, request.FILES)
    if not form.is_valid():
        return _render_invoice_list(request, form, status=400)
    uploaded_file = form.cleaned_data["file"]
    if uploaded_file.size > MAX_UPLOAD_BYTES:
        return _error(request, "The uploaded invoice exceeds the size limit.", 413)
    try:
        invoice_id = invoices.submit(uploaded_file.name, uploaded_file.read())
    except OperationalError as exc:
        return _database_error(request, exc)
    return _redirect(invoice_id)


def _interpreted_values(document):
    header = [
        ("Vendor", document.get("vendor_id") or document.get("vendor") or "Unresolved"),
        ("Document type", document.get("document_type")),
        ("Purchase order reference", document.get("po_reference")),
        *((label, document.get(name)) for name, label in HEADER_FIELDS.items()),
        *((charge["type"], charge["amount"]) for charge in document.get("charges", [])),
    ]
    lines = []
    for line in document.get("lines", []):
        values = [(label, line.get(name)) for name, label in LINE_FIELDS.items() if name != "serial_numbers"]
        values.append((LINE_FIELDS["serial_numbers"], ", ".join(line.get("serial_numbers", []))))
        lines.append({"line": line, "fields": [*_match_details(line), *values]})
    return header, lines


def _match_details(line):
    details = [(label, line[name]) for name, label in MATCH_FIELDS.items() if line.get(name)]
    if line.get("po_candidates"):
        details.append(("Compatible open POs", ", ".join(line["po_candidates"])))
    return details


@require_safe
def invoice_detail(request, invoice_id):
    invoice = get_object_or_404(Invoice, pk=invoice_id)
    notices = {
        "saved": "Corrections saved.",
        "check": "Receipt blocked. Review the current issues.",
    }
    query = request.META.get("QUERY_STRING", "")
    return _render_invoice(request, invoice, notice=notices.get(query, ""))


def _vendor_choices():
    return Vendor.objects.order_by("name").values_list("pk", "name")


def _render_invoice(request, invoice, *, notice="", draft=None, status=200):
    document = invoice.document if draft is None else draft
    reviewable = invoice.status in REVIEWABLE
    context = {
        "title": invoice.filename,
        "invoice": invoice,
        "status_label": STATUS_LABELS[invoice.status],
        "notice": notice if reviewable else "",
        "original": invoice.original.decode("utf-8-sig", errors="replace"),
        "document": document,
        "receipt_lines": ReceiptLine.objects.filter(receipt_id=invoice.pk).prefetch_related(
            "certificate_set",
        ).order_by("position"),
    }
    if reviewable:
        review = ReviewForm(document, _vendor_choices(), initial={"version": invoice.version})
        context.update(
            review_form=review,
            review_lines=[(line, fields, _match_details(line)) for line, fields in review.lines],
            catalog_items=CatalogItem.objects.order_by("sku").values_list("sku", "name"),
            candidate_orders=PurchaseOrder.objects.order_by("po_number").values_list("po_number", "status"),
        )
    else:
        context["header"], context["lines"] = _interpreted_values(document)
    return render(request, "receiving/invoice_detail.html", context, status=status)


def review_action(request, invoice_id, action):
    if request.method != "POST":
        raise Http404
    if (
        request.content_type != "application/x-www-form-urlencoded"
        or any(len(values) != 1 for _, values in request.POST.lists())
    ):
        return _error(request, "Invalid review form.", 400)
    version_form = ReviewVersionForm(request.POST)
    if not version_form.is_valid():
        return _error(request, version_form.errors["version"][0], 400)
    version = version_form.cleaned_data["version"]
    invoice = get_object_or_404(Invoice, pk=invoice_id)
    try:
        if invoice.version != version or invoice.status not in REVIEWABLE:
            raise invoices.WorkflowError("Invoice is unavailable, already processed or changed. Reload before continuing.")
        if action == "reject":
            invoices.reject(invoice.pk, version)
            return _redirect(invoice.pk)
        review_form = ReviewForm(invoice.document, _vendor_choices(), request.POST)
        if not review_form.is_valid():
            return _error(request, "Invalid review fields.", 400)
        draft = review_form.corrected_document()
        if action == "save":
            invoices.save(invoice.pk, version, draft)
            return _redirect(invoice.pk, "saved")
        if draft != invoice.document:
            return _render_invoice(
                request, invoice, notice="Save your edits before approving. No receipt was posted.",
                draft=draft, status=409,
            )
        received = invoices.approve(invoice.pk, version)
    except invoices.WorkflowError as exc:
        return _error(request, str(exc), 409, title="Review unavailable", invoice_id=invoice.pk)
    except OperationalError as exc:
        return _database_error(request, exc)
    return _redirect(invoice.pk, "" if received else "check")


@require_safe
def inventory(request):
    return render(request, "receiving/inventory.html", {
        "title": "Inventory", "items": CatalogItem.objects.order_by("sku"),
    })


@require_safe
def purchase_orders(request):
    orders = PurchaseOrder.objects.select_related("vendor").order_by("po_number").prefetch_related(
        Prefetch(
            "purchaseorderline_set",
            queryset=PurchaseOrderLine.objects.select_related("item").order_by("item_id"),
            to_attr="lines",
        ),
    )
    for order in orders:
        for line in order.lines:
            line.remaining = format(Decimal(line.qty_ordered) - Decimal(line.qty_received), "f")
    return render(request, "receiving/purchase_orders.html", {"title": "Purchase orders", "orders": orders})
