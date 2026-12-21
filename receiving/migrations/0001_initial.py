"""Attach Django model state to the original receiving tables.

Any future SQLite table rebuild must preserve the immutable-source trigger
and the receipt line composite foreign key in the frozen schema.
"""

import django.db.models.deletion
import receiving.models
from django.db import migrations, models

from ._legacy_schema import adopt_or_create


STATE_OPERATIONS = [
    migrations.CreateModel(
        name='CatalogItem',
        fields=[
            ('sku', models.TextField(primary_key=True, serialize=False)),
            ('name', models.TextField()),
            ('category', models.TextField()),
            ('unit', models.TextField()),
            ('serialized', models.BooleanField()),
            ('default_cost', models.TextField()),
            ('on_hand', models.TextField()),
        ],
        options={
            'db_table': 'catalog',
        },
    ),
    migrations.CreateModel(
        name='Invoice',
        fields=[
            ('id', models.AutoField(primary_key=True, serialize=False)),
            ('filename', models.TextField()),
            ('original', models.BinaryField()),
            ('status', models.TextField(choices=[('ready', 'Ready'), ('needs_review', 'Needs review'), ('duplicate', 'Duplicate'), ('conflict', 'Conflict'), ('invalid', 'Invalid'), ('unsupported', 'Unsupported'), ('received', 'Received'), ('rejected', 'Rejected')])),
            ('issues', models.JSONField(default=list)),
            ('original_document', models.JSONField(default=dict)),
            ('document', models.JSONField(default=dict)),
            ('invoice_number', models.TextField(default='')),
            ('identity_claimed', models.BooleanField(default=False)),
            ('version', models.IntegerField(default=0)),
            ('created_at', models.TextField(default=receiving.models.utc_timestamp)),
            ('duplicate_of', models.ForeignKey(db_column='duplicate_of', db_index=False, null=True, on_delete=django.db.models.deletion.PROTECT, to='receiving.invoice')),
        ],
        options={
            'db_table': 'invoices',
        },
    ),
    migrations.CreateModel(
        name='Vendor',
        fields=[
            ('id', models.TextField(primary_key=True, serialize=False)),
            ('name', models.TextField(unique=True)),
            ('country', models.TextField()),
            ('currency', models.TextField()),
            ('ships_on_memo', models.BooleanField()),
        ],
        options={
            'db_table': 'vendors',
        },
    ),
    migrations.CreateModel(
        name='Receipt',
        fields=[
            ('invoice', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, primary_key=True, serialize=False, to='receiving.invoice')),
            ('created_at', models.TextField(default=receiving.models.utc_timestamp)),
        ],
        options={
            'db_table': 'receipts',
        },
    ),
    migrations.CreateModel(
        name='ReceiptLine',
        fields=[
            ('id', models.AutoField(primary_key=True, serialize=False)),
            ('position', models.IntegerField()),
            ('quantity', models.TextField()),
            ('unit', models.TextField()),
            ('unit_cost', models.TextField()),
            ('currency', models.TextField()),
            ('po_number', models.TextField(null=True)),
            ('item', models.ForeignKey(db_column='sku', db_index=False, on_delete=django.db.models.deletion.PROTECT, to='receiving.catalogitem')),
            ('receipt', models.ForeignKey(db_column='invoice_id', db_index=False, on_delete=django.db.models.deletion.PROTECT, to='receiving.receipt')),
        ],
        options={
            'db_table': 'receipt_lines',
        },
    ),
    migrations.CreateModel(
        name='Certificate',
        fields=[
            ('number', models.TextField(db_collation='nocase', primary_key=True, serialize=False)),
            ('receipt_line', models.ForeignKey(db_index=False, on_delete=django.db.models.deletion.PROTECT, to='receiving.receiptline')),
        ],
        options={
            'db_table': 'certificates',
        },
    ),
    migrations.CreateModel(
        name='SeedState',
        fields=[
            ('id', models.IntegerField(primary_key=True, serialize=False)),
        ],
        options={
            'db_table': 'seed_state',
            'constraints': [models.CheckConstraint(condition=models.Q(('id', 1)), name='seed_state_singleton')],
        },
    ),
    migrations.CreateModel(
        name='PurchaseOrder',
        fields=[
            ('po_number', models.TextField(primary_key=True, serialize=False)),
            ('order_date', models.TextField()),
            ('currency', models.TextField()),
            ('status', models.TextField(choices=[('open', 'Open'), ('closed', 'Closed')])),
            ('vendor', models.ForeignKey(db_index=False, on_delete=django.db.models.deletion.PROTECT, to='receiving.vendor')),
        ],
        options={
            'db_table': 'purchase_orders',
        },
    ),
    migrations.AddField(
        model_name='invoice',
        name='vendor',
        field=models.ForeignKey(db_index=False, null=True, on_delete=django.db.models.deletion.PROTECT, to='receiving.vendor'),
    ),
    migrations.CreateModel(
        name='VendorSkuMapping',
        fields=[
            ('pk', models.CompositePrimaryKey('vendor_id', 'item_code', blank=True, editable=False, primary_key=True, serialize=False)),
            ('item_code', models.TextField()),
            ('item', models.ForeignKey(db_column='sku', db_index=False, on_delete=django.db.models.deletion.PROTECT, to='receiving.catalogitem')),
            ('vendor', models.ForeignKey(db_index=False, on_delete=django.db.models.deletion.PROTECT, to='receiving.vendor')),
        ],
        options={
            'db_table': 'vendor_sku_map',
        },
    ),
    migrations.CreateModel(
        name='PurchaseOrderLine',
        fields=[
            ('pk', models.CompositePrimaryKey('order_id', 'item_id', blank=True, editable=False, primary_key=True, serialize=False)),
            ('qty_ordered', models.TextField()),
            ('qty_received', models.TextField()),
            ('unit_cost', models.TextField()),
            ('item', models.ForeignKey(db_column='sku', db_index=False, on_delete=django.db.models.deletion.PROTECT, to='receiving.catalogitem')),
            ('order', models.ForeignKey(db_column='po_number', db_index=False, on_delete=django.db.models.deletion.PROTECT, to='receiving.purchaseorder')),
        ],
        options={
            'db_table': 'po_lines',
            'indexes': [models.Index(fields=['item'], name='po_lines_by_sku')],
        },
    ),
    migrations.AddConstraint(
        model_name='purchaseorder',
        constraint=models.CheckConstraint(condition=models.Q(('status__in', ['open', 'closed'])), name='purchase_order_status'),
    ),
    migrations.AddConstraint(
        model_name='invoice',
        constraint=models.UniqueConstraint(condition=models.Q(('identity_claimed', True)), fields=('vendor', 'invoice_number'), name='claimed_invoice_identity'),
    ),
    migrations.AddConstraint(
        model_name='invoice',
        constraint=models.CheckConstraint(condition=models.Q(('status__in', ['ready', 'needs_review', 'duplicate', 'conflict', 'invalid', 'unsupported', 'received', 'rejected'])), name='invoice_status'),
    ),
    migrations.AddConstraint(
        model_name='invoice',
        constraint=models.CheckConstraint(condition=models.Q(('identity_claimed', False), models.Q(('vendor__isnull', False), models.Q(('invoice_number', ''), _negated=True)), _connector='OR'), name='claimed_invoice_requires_identity'),
    ),
    migrations.AddIndex(
        model_name='vendorskumapping',
        index=models.Index(fields=['item_code'], name='vendor_item_codes'),
    ),
    migrations.AddConstraint(
        model_name='receiptline',
        constraint=models.CheckConstraint(condition=models.Q(('position__gt', 0)), name='receipt_line_position'),
    ),
    migrations.AddConstraint(
        model_name='receiptline',
        constraint=models.UniqueConstraint(fields=('receipt', 'position'), name='receipt_line_unique_position'),
    ),
]


class Migration(migrations.Migration):
    initial = True
    dependencies = []
    operations = [
        migrations.RunPython(adopt_or_create),
        migrations.SeparateDatabaseAndState(state_operations=STATE_OPERATIONS),
    ]
