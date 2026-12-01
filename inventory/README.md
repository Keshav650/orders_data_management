# Stock & Accounts

Local physical-stock management for one shared warehouse across Amazon, Flipkart
and Meesho. Start with **start.bat** and open http://127.0.0.1:8780. Stop with
**stop.bat**. Python 3.11+ is required; no third-party packages are needed.

## Start here

1. Add master products. A master SKU identifies the item you physically count.
   A 20-brush set can be one stock unit named “set”, rather than 20 brush units.
2. Map marketplace SKUs. Use 2 units of a master product for a two-pack, or add
   several different components for a mixed bundle. Read-only SKU suggestions
   are available from the existing marketplace databases; they are not assumed
   to be the same product simply because labels match.
   The Marketplace SKU field searches existing unmapped SKUs and product labels
   for the selected account. Select a suggestion to fill its SKU/description,
   then choose master components. New SKUs can also be typed manually.
3. Record a physical opening count and its effective date before other movements
   for each product. Sellable and damaged opening quantities can be in the same
   opening document. Zero stock needs no movement.
4. Record physical receipts, listing dispatches, returned goods, damage and
   write-offs. A stock adjustment is a signed change, not the final count.
5. Use the dated ledger to inspect movements and reverse incorrect documents.
   Original documents remain. Stock cannot go negative at any daily cutoff.

The stock pool belongs to the warehouse, not to a marketplace account. Listing
keys include account IDs from day one; three Main accounts are seeded. Create
or rename selling accounts in the marketplace panels, then refresh inventory to
discover those accounts and their source SKUs. Physical stock remains shared.

## Shared inventory foundation

- Master SKU catalogue, stock units and reorder levels.
- Account-specific listing mappings with multiple bundle components.
- Append-only stock documents and idempotent requests/references.
- Atomic bundle deductions and serialized concurrent writes.
- Separate sellable and damaged stock, historical balances and stock CSV export.
- Source snapshots of components used for each dispatch, so later mapping edits
  cannot rewrite historical stock movements.
- Automated consistent SQLite backups and an explicit local backup status.

## Purchases, money and order stock

The sidebar has separate **Purchases & suppliers**, **Order reservations**,
**Payments & expenses**, and **Business reports** sections. They share this
workspace's transactional SQLite database and backups; warehouse stock remains
shared across marketplace accounts.

### Purchase workflow

Leave the optional **Reference** field blank to get a searchable reference
such as `PAY-20261124-001`. Enter an existing bank, UPI, or delivery reference
when you want to match that record. Invoiced purchases, manual order entries,
and marketplace settlements still ask for their source reference.

For a supplier debt carried into the workspace, choose **Opening supplier
balance** in **Purchases & suppliers**. Enter the remaining amount owed as of
your cutover date. This records a payable without product lines, stock receipts,
or cash activity. Record later payments against that balance.

Use **Purchase without invoice** for supplier purchases without an invoice
number. The system assigns a purchase reference. Open the purchase to record
full or partial payments against it, select the cash or bank account used,
and review the paid amount, outstanding balance, and linked payment history.

1. Add suppliers and master products, then choose **Upload / enter bill**.
2. Attach a PDF, JPG, PNG or UTF-8 CSV (maximum 5 MB). CSV product lines are
   extracted for review. PDF and image details must be entered manually; OCR
   is not implemented. The original attachment is stored inside SQLite backups.
3. Review invoice reference/date, due date and product lines. Each line has
   billed quantity, unit price, total discount, total tax and total freight.
   With **All purchase quantities arrived in sellable condition** selected,
   **Save and add stock** confirms the bill, creates supplier dues, and
   records a sellable stock receipt on the effective date.
4. For partial, damaged, or pending deliveries, clear the checkbox and save
   a draft. Confirm the bill, then use **Receive goods** to record actual
   quantities and condition. Partial receipts remain linked to the bill.
5. Supplier payments apply to the oldest outstanding bills by default. Choose
   bills manually or keep the amount as a supplier advance when needed.
   In the supplier list, **Apply advance to oldest** allocates an existing
   advance without recording another cash outflow.
6. Supplier returns remove physical stock and record the explicit agreed credit.
   A credit on a paid bill becomes available supplier credit, which can be applied
   to another bill or refunded through **Supplier advance refund**.

Duplicate invoices are rejected per supplier. Requests are idempotent. Posted
business events retain their history: reverse incorrect payments/expenses or
receipts, then enter corrections with a new reference. Reverse dependent returns
or payments first. A bill can be cancelled after its related activity is reversed;
its invoice reference remains occupied for audit, so use a distinct replacement
reference. Confirmed invoice lines are immutable.

### Reservations and marketplace sync

**Allocate stock** reserves mapped listing components without changing physical
stock. Available = sellable on hand - reserved. **Dispatch** closes the allocation
and deducts its saved components atomically; mapping edits cannot change an
existing allocation. **Release** cancels an allocation without deducting stock.
The dated stock ledger also prevents manual deductions from consuming reservations.

**Automatic marketplace stock tracking** runs when an orders import is saved
in Meesho, Amazon or Flipkart (including Amazon folder imports). The importer
records a durable stock task in the same SQLite transaction as the order data,
commits the import, and processes the affected orders before returning its stock
result. The Stock & Accounts browser tab and web server may both be closed.
There is no 30-second stock scan or browser refresh timer. Open/focus the stock
page to load its latest balances.

Enable tracking under **Order reservations → Stock tracking settings**, with a
start date for orders not already reflected in physical stock. Pending/ready
orders reserve mapped units. Shipped/dispatched/delivered orders deduct stock
once; cancellations before dispatch release reservations. Repeated imports,
worker retries and tasks recovered after a crash cannot repeat a deduction.
A cross-process lock serialises event workers from different marketplace apps.

If stock processing fails, the successful import stays saved and its task stays
pending. Pending/blocked tasks retry on the next import, a mapping/stock change,
tracking re-enablement, or app startup. Unmapped orders remain queued. This lets
adding a missing mapping or receipt resolve eligible blocked orders without
re-uploading reports. Queued orders still respect the global tracking start date.
Isolated/custom --db marketplace sessions do not modify the production warehouse.

When a report supplies an explicit dispatch date, it is used. For Flipkart,
a populated **Dispatched date** also establishes dispatch when the order
status still says **Ready to ship**. Otherwise movements
use the date the status was observed, labelled in history. Shortages, changed
quantities/SKUs, ambiguous return/lost statuses, manual marketplace corrections
and Amazon-fulfilled stock remain exceptions. No receipt is inferred from a
refund or RTO status. Stock changes receive local backups; import results include
whether stock updated, is queued, or has exceptions.

Under **Order reservations → Marketplace inventory cutover**, schedule one
date for warehouse tracking and marketplace product costing. Before that date
the marketplace ledgers use their existing product cost records. From cutover,
each qualifying warehouse dispatch uses the saved cost of its mapped stock
components. The marketplace apps keep their own packaging and fees.
Amazon-fulfilled orders remain outside the shared warehouse.

If an order placed before cutover first appears as shipped after cutover and
has no dispatch date, use **Review cutover orders**. Select orders already
reflected in opening stock together. For orders that still need a deduction,
select a batch that shares a dispatch date and enter that date. Missing mappings,
stock shortages and missing costs show up for review. Retrying an import or
recording a later receipt does not duplicate a completed dispatch or reprice it.

**View sync details** remains available for exceptions and explicit dated
corrections. The saved stock start date loads automatically, along with marketplace status and
recorded stock state. Already handled orders need no action. To make a manual
correction, select an unprocessed order and provide its actual movement date;
posting is disabled until the selection is ready. Never include orders already accounted for
in an opening count or manual movement. A return/lost status alone does not
prove a physical warehouse dispatch.

**Receive order return** holds the physically received quantity for inspection.
**Inspect** splits all dispatched listing units into sellable, damaged, missing
and wrong. Only accepted sellable/damaged units enter the stock ledger. Missing
units never add stock and are never deducted a second time. Wrong goods remain
identified separately. Refunds, RTO statuses and marketplace recovery defaults
never establish a physical receipt. One consolidated return inspection per
order allocation is supported; incomplete bundles need explicit product-level
adjustments. Existing marketplace inspections are not silently copied into stock.

### Payments, expenses and reports

Create cash/bank accounts and record opening balances. Supplier payments,
expense payments, owner contributions/withdrawals, transfers, other income and
marketplace settlements have distinct transaction types. Record an expense by
its expense date, then pay it separately, including partial payments. Transfers
and owner contributions do not count as sales profit. Negative recorded bank
balances can indicate an overdraft or missing opening/incoming records; they are
not blocked. Amounts use integer paise and are not calculated with binary floats.

Settlements record the net bank deposit and separately declared fees, with
account-scoped payout references. They are manual records: marketplace payout
imports are not automatically reconciled into this cash ledger. Do not enter
those fees a second time as an expense. Reports show supplier statements, dues,
advances, cash balances, cash flow, business expenses and daily weighted-average
stock value. Purchase freight and discount affect cost; the separate tax field
is excluded. No tax-credit eligibility is inferred.

Optional unit costs can be entered with physical opening/receipt/return movements.
Purchase receipts have their bill's allocated cost; inspected allocated-order
returns use the original dispatch cost when known. Stock lacking cost is shown
as **Cost missing**, not zero-valued. Valuation pools receipts before deductions
within a date because the stock ledger has dates, not physical event times.
Awaiting-inspection and wrong goods are excluded from valuation. Consolidated
sales profit is not yet calculated: marketplace revenue, fees, taxes and ads
remain reconciled in their respective panels.

## Database and backups

The working database defaults to:

`%LOCALAPPDATA%\OrderDataRecon\data\inventory\inventory.sqlite3`

It is deliberately outside the synced OneDrive workspace. Set
`ORDER_RECON_DATA_DIR` before launch to choose a different shared root for all apps.

Verified snapshots are placed in `data/backups/inventory/`, under this workspace's
OneDrive path. Set `INVENTORY_BACKUP_DIR` before launch to change the destination.
Snapshots run at startup, after every successful write and hourly while running.
Each snapshot uses SQLite's backup API, passes `PRAGMA quick_check`, and has a
SHA-256 manifest. A failed backup does not undo an already committed stock change;
the app shows a warning. There is no automatic snapshot deletion.

**Local snapshot success does not prove remote upload.** OneDrive must be signed
in and successfully syncing. Verify the folder/files in OneDrive's cloud view.
This app cannot check OneDrive's upload state. Existing marketplace apps retain
their separate selected-account backups. **Back up all apps** on the main Cartwise home page creates a verified
full-business snapshot on demand. See [DATA_STORAGE.md](../DATA_STORAGE.md).

To recover, copy a snapshot to a separate local path and run:

```powershell
python app.py --db C:\Recovery\inventory-check.sqlite3 --port 8781 --backup-dir C:\Recovery\verified-backups
```

Inspect the stock and recent movements before selecting the recovered database
as the working database. Never overwrite the only available backup. The automated
tests restore a snapshot and compare its stock and documents. A real recovery drill
on a different computer and cloud-upload verification are still recommended.

## Checks

From this folder:

```powershell
python -m unittest discover -s tests
node --check static/app.js
node tests/test_ui.js
```

Tests use temporary databases and cover bundle shortages, duplicate requests,
account-scoped SKU keys, historical shortages, reversals, concurrency, backup
restoration and HTTP write protection. The production catalogue starts empty;
no demonstration stock is written to it.

Manual backup creation, downloads, status and recovery guidance are available on
the main Cartwise at http://127.0.0.1:8790, including when this app is stopped.
