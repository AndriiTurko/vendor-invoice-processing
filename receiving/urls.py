"""Routes for the Django invoice reviewer."""

from django.urls import path, re_path

from . import views


urlpatterns = [
    path("", views.invoice_list, name="invoice-list"),
    path("upload", views.upload, name="upload"),
    path("inventory", views.inventory, name="inventory"),
    path("purchase-orders", views.purchase_orders, name="purchase-orders"),
    re_path(r"^invoices/(?P<invoice_id>[0-9]{1,18})\Z", views.invoice_detail, name="invoice-detail"),
    re_path(
        r"^invoices/(?P<invoice_id>[0-9]{1,18})/(?P<action>save|approve|reject)\Z",
        views.review_action, name="invoice-action",
    ),
]
