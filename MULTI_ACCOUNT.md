# Selling accounts

Amazon, Flipkart and Meesho now have a **Selling account** selector in the sidebar.
The pre-existing database is **Main account**. Rename it to the actual business or
seller name under **Manage accounts**. Add another account there to create an
empty, independent database. Select the account before importing any reports.

Switching reloads the page, so save edits first. A browser tab keeps its selected
account until it switches or reloads. Other tabs can view different accounts.
The active account is shown above the report filters. Imports, products/costs,
settings, return inspections, claims, reviews, reports, CSV exports and selected
account backups use the account attached to the request. Import preview tokens
cannot be committed into another account.

Each account has its own database. This permits identical SKUs, order IDs,
transaction IDs and source file hashes in different accounts without collisions.
Flipkart folder imports and Amazon input scans use the existing `input/` folder
for Main account and `input/accounts/<account-id>/` for additional accounts.
Uploaded files go to the explicitly selected account. Meesho previews compare
the seller number in the original export filename with import history. Amazon
Ads previews compare the advertiser account ID with import history and block
known conflicts. Amazon and Flipkart previews flag exact files and order records
found in another account. When a preview cannot verify the seller or finds
overlap, confirm the destination before saving.
Existing historical data is neither copied nor split. If it already combines
different sellers, separate source reports and a deliberate migration are needed.
Selling accounts are business-data scopes, not separate user login permissions.
Existing Meesho team authentication is unchanged.

## Storage

Under the central root `%LOCALAPPDATA%\OrderDataRecon\data`, for each marketplace:

- Existing main data: `<marketplace>/<marketplace>.sqlite3`.
- Account names/IDs: `<marketplace>/<marketplace>-accounts.sqlite3`.
- Additional data: `<marketplace>/accounts/<marketplace>/<account-id>.sqlite3`.

Account IDs remain stable when names change. There is no delete-account control.
The account databases currently share the same marketplace engine and financial
rules, but have independent saved configuration, costs and results.

## Backups and recovery

The existing sidebar backup link downloads the **selected account**. Its filename
includes the account ID. **Manage accounts → Download all accounts backup** creates
a ZIP containing consistent SQLite snapshots of all accounts, the registry and a
manifest mapping IDs to names. This is an on-demand backup, not a new automated
cloud-backup schedule for the marketplace apps.

For recovery, stop that marketplace server. Extract into a separate folder and
verify each snapshot before replacing any working data. Use `manifest.json` to
identify the default account: copy that database to `<marketplace>/<marketplace>.sqlite3` under the central root;
copy the other databases to the additional-data paths above, and the registry
snapshot to `<marketplace>/<marketplace>-accounts.sqlite3`. Keep the only backup untouched.
Replacing a single account database does not restore the registry or other accounts.

## Shared inventory

Inventory discovers these account IDs/names and reads SKU suggestions from each
account database. Refresh inventory after creating or renaming an account. The
same marketplace SKU can map differently in two selling accounts. Existing Main
account mappings retain their original IDs. All accounts continue to consume one
shared physical stock pool. Automatic marketplace stock deductions are not enabled.

## Verification

Run the marketplace test suites from their respective folders. From the workspace
root, `python -m unittest discover -s tests` additionally tests account routing on
all three servers, identical order/SKU imports, cost separation, preview ownership,
account renaming, selected backups and all-account archives using temporary data.
