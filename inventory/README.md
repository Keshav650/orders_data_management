# Shared Inventory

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

## What this first version does

- Master SKU catalogue, stock units and reorder levels.
- Account-specific listing mappings with multiple bundle components.
- Append-only stock documents and idempotent requests/references.
- Atomic bundle deductions and serialized concurrent writes.
- Separate sellable and damaged stock, historical balances and stock CSV export.
- Source snapshots of components used for each dispatch, so later mapping edits
  cannot rewrite historical stock movements.
- Automated consistent SQLite backups and an explicit local backup status.

Marketplace sales and returns are **not deducted or received automatically**.
This prevents historical orders from consuming an opening balance twice. Listing
capacity is calculated from shared stock; capacities across listings cannot be
added because several listings may draw on the same products. No stock is
reserved for pending orders in this first version.

Purchases/invoice uploads, supplier balances/payments, miscellaneous expenses,
inventory cost valuation and consolidated profit are later stages. Physical
receipts can already be entered manually. Integer stock quantities are supported.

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
the workspace shows a warning. There is no automatic snapshot deletion.

**Local snapshot success does not prove remote upload.** OneDrive must be signed
in and successfully syncing. Verify the folder/files in OneDrive's cloud view.
This app cannot check OneDrive's upload state. Existing marketplace apps retain
their separate selected-account backups. **Back up all apps** creates a verified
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
