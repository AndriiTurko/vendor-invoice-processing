# Engineering decisions

## Assumptions

I treated each merchandise line as a receipt against one verified open purchase order (PO). The shipped quantity is what goes into stock. Backordered quantities stay open on the PO. I require staff approval for the entire invoice, including invoices that match every check.

## Architecture overview

I chose Django 5.2 with server-rendered forms and SQLite. That gave me form validation, templates, database constraints, and transactions in one application. A standard-library parser handles the JSON and three CSV layouts. The web upload and fixture export call the same intake service. Staff can compare the original fields with the interpreted values, save corrections, and see the posted inventory and PO balances.

From the repository root, run `docker compose up --build` and open [the reviewer](http://127.0.0.1:8000/). The named volume keeps the SQLite database across container recreation.

To run locally with Python 3.11 or later, use these commands.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m receiving run
```

Startup applies migrations and seeds reference data. To try receiving, upload `data/invoices/inv_04.json` and select **Approve saved values and receive**. The on-hand count for `FND-4003` rises from 250 to 370, and `PO-2026-036` has 80 jump rings open.

## Data model

I keep vendors, catalog items, vendor item-code mappings, POs, and PO lines as reference data. Each submission stores the uploaded bytes, the original parsed fields, the editable interpretation, and its status, issues, and review version. Receipt lines record what was posted, including which SKU and PO received it. Certificate records enforce uniqueness for serialized stock received through the app. I store quantities and money as decimal strings in SQLite and use Python's `Decimal` for arithmetic.

## What the system decides vs. what a person decides

The app proposes matches and flags discrepancies in quantities, units, currency, prices, totals, and certificates. Staff can verify the source, save a correction, approve, or reject. Approval applies to the saved version and reruns the checks against current PO balances, including the combined quantity when several invoice lines target the same PO line.

## Matching strategy

I match JSON vendor names against the vendor list. I accept a trailing `LLC` only if the cited PO belongs to that vendor. The CSVs omit the vendor, so I require a known PO and at least one item code mapped to its vendor. The US CSV gets its missing units from the mapped SKU, and layouts without currency use the PO currency, which must agree with the vendor's.

Each merchandise line uses the vendor's item-code mapping and an open PO for that vendor and SKU. The reviewer can see compatible open POs when a reference is wrong or missing. A reviewer can also confirm the correct SKU on the vendor's PO for an unmapped code.

## Failure modes

I retain malformed uploads within the 1 MiB limit and show the parsing error. Oversized files are refused. Memos and credit memos are marked unsupported. Repeats link to the original submission by vendor and invoice number, even after rejection. A comparison of material fields identifies equivalent repeats across formats and flags changed contents as a conflict. Both block receiving.

Stale review actions are refused. SQLite starts the approval transaction with a write lock, so competing approvals check balances in sequence. A posting failure rolls back the receipt, inventory, and PO updates together.

## Security and data safety.

I treat vendor text as untrusted display data. Django escapes it in templates, and the parser validates document structure and bounds numeric inputs. State changes require POST and CSRF protection. The app binds to loopback by default, checks the request host and port, and Compose publishes the port on loopback. A database trigger protects the original invoice fields from edits, and database constraints protect invoice identities, receipts, and certificates.

## Testing

```sh
.venv/bin/python manage.py test
.venv/bin/python -m receiving outcomes
```

The 42 tests cover the four layouts, malformed input, repeat detection, correction and rejection, partial receiving, over-receipts, stale and concurrent approvals, duplicate certificates, and rollback. The second command regenerates `results/outcomes.json` from a fresh SQLite database by submitting all 12 fixtures in filename order. The export has three ready invoices, six needing review, one duplicate, and two unsupported documents. Every receipt list is empty because the unattended run never approves an invoice.

## What I cut and what I'd do next.

I limited the submission to the supplied layouts and local staff review. I left out fuzzy matching, unit and currency conversion, and separate workflows for memos, credits, and PO price exceptions. I'd add authenticated staff accounts and browser tests around review and approval before using it in a store.

## How I used AI tools

I used Codex extensively throughout the assignment, from interpreting the fixtures to implementing the Django solution and running the tests. I delegated the detailed implementation decisions to Codex.
