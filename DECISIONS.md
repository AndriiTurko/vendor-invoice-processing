# Engineering decisions

## Assumptions

- A merchandise invoice requires one verified open PO per line. A staff member must approve the complete invoice before stock changes.
- The original files define the supported document layouts. A backorder is quantity still due, separate from what was shipped.
- When a CSV omits vendor or currency, corroborating PO and mapped vendor item codes may supply that information. An unexplained mismatch goes to review.

## Architecture overview

Django 5.2 runs the server-rendered reviewer. SQLite and the Django ORM persist reference data, submissions, corrections, and receipts. Django forms and templates handle review. The upload page and the unattended export share the standard-library parser and the same Django intake service. Approval rechecks current data inside the transaction that writes the receipt, inventory, and PO balances.

From the repository root, install the dependency once in a Python 3.11 or later environment with SQLite support.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

Run `.venv/bin/python -m receiving run` and open the reviewer at `http://127.0.0.1:8000/`. Startup applies migrations and seeds reference data once. Pass `--db /tmp/invoice-demo.sqlite3 --port 8001` for a separate database and port.

With Docker and Compose, run `docker compose up --build` from the repository root and open [the local reviewer app](http://127.0.0.1:8000/). Docker publishes the app on the host's loopback interface and stores SQLite in a named volume that persists across container recreation. The image runs as a non-root user. [Docker port publishing](https://docs.docker.com/engine/network/port-publishing/#publishing-ports) · [Docker volumes](https://docs.docker.com/engine/storage/volumes/#a-volumes-lifecycle)

To start the image directly with Docker Engine, run these commands from the repository root.

```sh
docker build -t vendor-invoice-receiving .
docker run --rm --publish 127.0.0.1:8000:8000 \
  --mount type=volume,source=vendor-invoice-receiving-data,target=/var/lib/vendor-invoice-receiving \
  vendor-invoice-receiving
```

For a quick walkthrough, upload `data/invoices/inv_04.json`, review its three matched lines, and select **Approve saved values and receive**. Open **Inventory** to see SKU `FND-4003` rise from 250 to 370. Open **Purchase orders** to see PO `PO-2026-036` retain 80 open jump rings.

## Data model

Vendors, catalog items, vendor-specific item-code mappings, purchase orders and their lines represent seeded business data. Invoices preserve uploaded bytes, the original parsed document, the current interpreted document, issues, identity, status and version. Receipts and receipt lines record accepted quantities, units, costs, currency and PO references. Certificate records enforce uniqueness for certificates received by this app. Decimal values remain decimal strings in SQLite and use Python `Decimal` for validation and arithmetic.

For an existing SQLite database, stop the reviewer and back up the database before the first Django start. Adjust the database paths in this example to match your installation. The SQLite backup command includes any committed data in the write-ahead log.

```sh
sqlite3 receiving.sqlite3 '.backup receiving.before-django.sqlite3'
.venv/bin/python -m receiving run --db receiving.sqlite3
```

For Compose, stop the service and back up its SQLite file in the existing `receiving-data` volume first. Then rebuild with `docker compose up --build` using the same volume. The initial migration checks the original table definitions, indexes, trigger, and foreign keys before adopting the schema. It keeps IDs, exact decimal strings, originals, and all other application data in place. It refuses a partial or modified schema. The migration is irreversible because it can adopt existing tables. Keep the backup for rollback with the prior app version. If you have processed invoices since migration, retain the current database too so those later records are available.

## What the system decides vs. what a person decides

The system parses files, resolves exact vendor and item-code matches, checks catalog units, PO vendor/SKU/currency/cost, quantities, totals, backorders and certificates, and reports specific issues. A reviewer resolves flagged data, saves corrections, then approves or rejects. Approval blocks unsaved edits and reruns the checks against current PO balances. Every issue must be resolved before posting.

## Matching strategy

JSON vendor names match controlled vendor records. A trailing LLC alias requires corroboration from the cited PO. CSV vendor inference requires a known referenced PO and at least one item code mapped to that vendor. The US CSV layout omits units, so its mapped SKU supplies the unit for staff review. The formats that omit currency use the cited PO's currency, which must agree with the vendor. Each merchandise line needs an open PO for that vendor and SKU. Compatible PO candidates help staff resolve missing or invalid references. A reviewer may assign a verified catalog SKU to an unmapped code on that vendor's PO.

## Failure modes

Unreadable files within the 1 MiB cap are stored as invalid, and oversized uploads are refused at the boundary. Purchase receiving marks memos and credit memos as unsupported. Repeats link to the earlier submission using vendor and invoice number. A comparison of material fields separates equivalent cross-format duplicates from changed-content conflicts. Both are blocked, and rejection retains the identity so later repeats still link to it. Stale versions are refused and combined quantities are checked against the live remaining PO balance. A failed receipt write rolls back receipt, inventory and PO changes together. SQLite's `IMMEDIATE` transaction mode serializes concurrent approval checks and writes. [Django SQLite transaction modes](https://docs.djangoproject.com/en/5.2/ref/databases/#transactions-behavior)

## Security and data safety.

Uploaded bytes are retained. The parser bounds size and numeric values and rejects malformed or ambiguous layouts. Django templates escape source text and filenames. State changes require POST and Django CSRF validation, and review actions require the current invoice version. The reviewer retains local access without accounts or roles. It binds to loopback by default, checks the request host and port, and Compose publishes the same loopback address. Notes, descriptions, terms, and filenames remain display data. Database constraints protect relationships, claimed invoice identities, receipts, and certificates. An SQLite trigger protects immutable invoice source fields.

## Testing

Run `.venv/bin/python manage.py test` from the repository root. Tests cover all four layouts, malformed inputs, existing database adoption, non-destructive seeding, vendor-scoped and cross-format duplicates, corrections, approval, rejection, partial receiving, combined over-receipts, stale and concurrent approvals, certificate conflicts, and transaction rollback. `.venv/bin/python -m receiving outcomes` regenerates `results/outcomes.json` from a fresh database and the 12 original fixtures. Tests compare two exports and verify complete SKU and PO balances.

The full Django suite passed 42 tests. The CLI passed real HTTP checks with a fresh database and with a populated legacy copy. The regenerated results matched the original export byte for byte. On Ubuntu 26.04 in WSL2, Compose built the image and the reviewer approved `inv_04.json` over HTTP. The receipt and updated inventory and PO balances survived container recreation using the named volume.

## What I cut and what I'd do next.

The 12-file unattended export keeps all `received_lines` empty because the selected policy requires staff approval. It reports three ready submissions, six needing review, one duplicate and two unsupported documents, with original seeded balances. The staff workflow demonstrates actual posting, including the 120 shipped jump rings from `inv_04` while 80 remain open.

The app and its Docker configuration are for local review. Scope covers the four shipped layouts and exact matching within their structured fields. Fuzzy matching, foreign exchange, unit conversion, and separate memo or credit workflows are deferred. Staff can correct values against the PO or reject the invoice. Actual PO price exceptions need a separate authorization workflow. Certificate uniqueness covers certificates recorded in this app because the seed contains only inventory counts. Next steps would include authenticated deployment, browser automation, configurable aliases, and verified rules for price exceptions and other vendor formats.

## How I used AI tools

Codex assisted with the assignment review, implementation, and testing. The initial application used the standard library while dependency installation was unavailable. The Django rewrite used a planning agent to map the existing behavior and data, followed by implementation agents for storage, receiving, and review. The lead retained the existing SQLite schema so the migration could preserve data in place, and the rewrite kept the approval guard that prevents posting while corrections are unsaved.
