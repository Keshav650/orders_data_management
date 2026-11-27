# Order reconciliation projects

## Start the complete workspace

Double-click **start_all.bat** to open only the home page at
http://127.0.0.1:8790. Use **Start all apps** or each card's individual **Start**
and **Stop** buttons to manage the apps. Its cards show live status,
selling-account counts and links to each app. Already-running apps are reused.

The apps retain their own ports: Amazon **8775**, Flipkart **8770**, Meesho
**8765**, Stock & Accounts **8780**. A busy port occupied by another service is reported
without replacing that service. Working databases stay in the central data folder.

Closing a browser tab leaves the apps running. Use **Stop local apps** on the
home page to stop the four apps, or double-click **stop_all.bat** to stop them
and the home-page server. The existing Meesho team server on port **8766** is
managed separately and is left untouched. Launcher logs are in the central
data folder's **logs** subfolder.

These applications are developed separately:

- **Stock & Accounts:** `inventory/`. Master catalogue, shared warehouse stock,
  account-specific bundle mappings and stock movements. Double-click
  `inventory/start.bat` to open http://127.0.0.1:8780. The working database lives
  under LocalAppData, with verified snapshots in the workspace's OneDrive folder.
  Includes purchases, invoice attachments, supplier payments, expenses, reservations,
  reviewed marketplace stock sync and business reports. See inventory/README.md.

- **Meesho:** `meesho/`. Existing application, database, frontend, styles,
  sample files, backups, tests and launch scripts are all here.
  Double-click `meesho/start.bat` to start it.
- **Flipkart:** `flipkart/`. Separate file-based application. Double-click
  `flipkart/start.bat` to start it at http://127.0.0.1:8770.
  Place downloaded orders and payments CSV files in `flipkart/input/`.
  Its working databases use the central local root; its frontend and CSS
  live in `flipkart/static/`.
- **Amazon:** `amazon/`. Reconciles Amazon orders, custom unified transactions,
  returns/RTOs, and advertising reports. Double-click `amazon/start.bat` to
  start it at http://127.0.0.1:8775. Features idempotent upserts, SKU ad spend
  attribution, wasted ad spend analytics, and 1-click downloads auto-import.

Flipkart will use downloaded CSV files. API integration is out of scope.
Flipkart also supports the original multi-sheet XLSX exports.
The repository metadata remains at this parent level.

All three marketplace apps support multiple selling accounts. Use the sidebar
account selector; existing data remains in Main account. See
[MULTI_ACCOUNT.md](MULTI_ACCOUNT.md) for isolation, backup and recovery details.

All working databases now use one local data root outside OneDrive. Use
**open_data_folder.bat** to open it, and **backup_all_data.bat** to create a
verified full backup. See [DATA_STORAGE.md](DATA_STORAGE.md) for locations and recovery.

Manage manual backups, full backup downloads and recovery guidance from the main
Business Workspace home page. Automatic app snapshots continue unchanged.
