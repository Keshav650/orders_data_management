# Flipkart Ledger

Select a selling account in the sidebar. Existing data remains in Main account;
new accounts start empty. See [account storage and backups](../MULTI_ACCOUNT.md).

Local orders, returns and reconciliation workspace using downloaded Flipkart
CSV/XLSX reports. Its layout follows the Amazon and Meesho ledgers; its database
and calculations remain independent.

## Start and stop

Double-click `start.bat` and open http://127.0.0.1:8770. Use `stop.bat` to stop
the server. Closing the browser does not stop it. Python 3.11+ and the packages
in `requirements.txt` are required; the launcher also supports the bundled runtime.

## Workspace

- **Overview:** selected-order net cash, profit after checks, unpaid items and
  review counts, with direct links to the work queues.
- **Product Performance:** compact SKU comparison with profit coverage, units,
  returns and unpaid counts. Click a SKU to open its orders.
- **Orders:** searchable, paginated order list. By day is a secondary view here.
- **Awaiting payment:** active items with no dated settlement through the cutoff.
  Reports do not establish full expected payout, so no amount owed is invented.
- **Returns & RTO:** one inspection and claims queue with RTO/RVP filters.
  Open an order to record cumulative sellable, damaged, missing and wrong units.
- **Products & costs:** purchase per unit, packaging per order item, dated cost
  history and return policies. Blank costs remain unknown; explicit zero is valid.
  Edit any number of products, then use **Update costs** once. Only changed SKUs
  are saved, together in one transaction; an invalid product saves none of them.
- **Reconciliation:** account-wide cash and source controls. Unmatched payments,
  account charges, undated rows and all entries are expandable evidence sections.
- **Import files:** preview folder files or uploads, then save the exact preview.
  Import order snapshots oldest first. Back up the database from the sidebar.

### Returns report imports

The fulfilment Returns CSV/XLSX is detected separately from orders and payments.
Each Return ID retains its original rows and successive file snapshots. Different
returns for one order item stay separate. Approval, completion and cancellation
dates determine visibility through the payment cutoff. Import snapshots oldest
first: these exports do not provide a reliable export timestamp.

Courier returns classify as RTO and customer returns as RVP. Active matched
returns show Return requested; completed matched returns show Returned. Original
order snapshots are preserved. Explicit Delivered completion means reported
receipt evidence for the resellable default, without creating an inventory receipt.
Manual inspections and claims are never overwritten.
Manual status corrections remain active and conflicting returns require review.
Cancelling one request does not cancel an order or another Return ID.

Preview flags unmatched orders, quantity/SKU differences and dates before orders.
These rows remain available under Return report matching checks. Missing orders
are not invented, and conflicting rows do not rewrite whole-order lifecycle
statuses or quantities. They automatically link when the matching order arrives.
Return Result values do not create refunds or compensation. Replacement and
unrecognized outcomes stay in review, except that an unknown outcome code alone
does not block a completed, explicitly received RTO. Explicit replacement/exchange
outcomes still require review. Pickup reports are not imported.

Order details show one calculation and, for returns, one inspection form.
Return details put inspection first; payment calculations and tracking are
expandable. Single-unit returns use one outcome selector, while multi-unit
returns retain quantity fields. Claim, evidence and notes are grouped together;
existing claim details open automatically. The returns list omits repeated
profit figures and keeps order, type, inspection, claim and payment columns.
Payment reviews, status corrections, offers, addresses and source evidence are
expandable. These actions preserve original imports and amounts.

## Financial rules

Current result = signed net settlement - purchase cost of units not confirmed
sellable - packaging. Fees already included in net cash are not deducted again.
Received returns are resellable by default under the seller's workflow. Units
without an explicit inspection release purchase cost only when return-delivery
evidence exists. Recorded damaged, missing or wrong-product units retain cost.
The default is labelled separately and does not fabricate inspection records or
inventory receipts. Returns without delivery evidence, conflicting quantities or
multiple active Return IDs remain in review. Partial/missing refunds also block it,
independently of inspection completion. Partial-return quantities cannot be
established from settlement reports alone; uncertain refunds stay in review.

Profit after checks includes only items whose configured checks are resolved.
It is not a guarantee of final payout or verification against bank statements.
Current result is provisional; later refunds, credits and inspections revise it.
An inspected loss with known costs can be recorded before payment. Returns
without receipt evidence remain unresolved. Fully refunded, undispatched prepaid cancellations
retain their separate zero-stock-cost treatment.

Payment cutoff applies to settlements, inspections, manual returns, corrections
and payment reviews. Review history now preserves different effective dates;
previously overwritten reviews cannot be reconstructed. Same-date edits replace
that date's decision. Order snapshots and SKU policies use the latest saved state.

Order item IDs remain text; monetary storage uses integer millionths of a rupee.
Identical order financial events count once across overlapping files, while source
rows and file bytes stay available for audit. Account-level references remain
distinct. Workbook summary mismatches and invalid rows block the entire import.
Account charges are not silently allocated to products. GST information does not
constitute tax-adjusted profit. Stock recovery is not a complete inventory ledger.

## Verification

From this folder:

```powershell
python -m unittest discover -s tests
node tests/test_daily.js
node tests/test_workspace.js
```

Tests cover supplied workbook controls, import idempotency, dated costs, refunds,
partial return inspections, review history, evidence protection, frontend queues,
daily drilldowns and HTTP access protections. Tests use temporary databases.

A pre-rebuild database snapshot is archived under the central data root at `archive/project/flipkart/data/workspace-rebuild-backup.sqlite3`.
The UI QA copy is separate from the live ledger.
