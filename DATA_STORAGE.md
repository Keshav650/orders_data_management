# Central database storage

All working databases live under:

`C:\Users\kesha\AppData\Local\OrderDataRecon\data`

The default is `%LOCALAPPDATA%\OrderDataRecon\data`. `ORDER_RECON_DATA_DIR` can
override the root for all four applications. Set it consistently before starting
any app. Explicit `--db` remains available for isolated tests and recovery copies.

```text
data/
  amazon/
    amazon.sqlite3
    amazon-accounts.sqlite3
    accounts/amazon/<account-id>.sqlite3
  flipkart/
    flipkart.sqlite3
    flipkart-accounts.sqlite3
    accounts/flipkart/<account-id>.sqlite3
  meesho/
    meesho.sqlite3
    meesho-accounts.sqlite3
    accounts/meesho/<account-id>.sqlite3
  inventory/
    inventory.sqlite3
    backup-status.json
  archive/
    migrated-originals/...
    project/...
  storage.json
  migration-history.json
```

Run **open_data_folder.bat** from the project folder to open this location.
Run `python manage_data.py status` to list the active database files.

The application folders still contain source code, input reports, logs and
Meesho's existing team-access configuration. They no longer contain the working
databases. `DATABASES_MOVED.txt` files identify the new location. Older local
backup/test copies are archived rather than discarded. Completed historical
cloud-sync backups are consolidated under the backup folder's `legacy/` section.

## Backups

The common backup destination is:

`C:\Users\kesha\OneDrive\Documents\ChatGPT\order_data_recon\data\backups`

- **Business Workspace → Backups → Back up all apps** creates a verified copy
  of all working app/account databases, including account registries.
- Alternatively, double-click **backup_all_data.bat** or run
  `python manage_data.py backup` from this project.
- Full backups go in `all-databases/<timestamp>/`, with a manifest, table counts,
  content fingerprints and file checksums. Archives are not repeatedly backed up.
- Stock & Accounts still creates its own snapshot after each saved change, at startup
  and hourly while running, now under `data/backups/inventory/`.
- The initial migration's recovery snapshots are under `migration/<timestamp>/`.

SQLite's backup API captures each database consistently; a full backup is not a
single cross-application transaction. If source data changes during verification,
the command reports failure instead of claiming a complete verified backup.
A timestamp folder without its completed manifest must not be treated as verified.

The full-business backup is **on demand**. This migration does not install a new
Windows scheduled task. Cloud upload is not confirmed by local success: verify
that OneDrive is signed in and the backup files have finished syncing.

## Recovery

1. Stop every app using the affected databases, including Meesho team mode.
2. Preserve the only available backup. Work from copies in a separate directory.
3. Check the manifest, SQLite integrity and recent records. Keep the relative
   paths: account registries must be restored together with their account files.
4. Restore the verified files under the central root, then restart the apps.
5. Check account names, reports, inventory balances and recent movements.

Do not point a running app at the archived originals or copy an actively changing
SQLite file into OneDrive. Startup refuses a missing migrated default database
and retired default paths to avoid silently creating an empty ledger.

## Migration evidence

The migration compares each copied table's schema, row count and typed content
fingerprint with the source, and runs `PRAGMA quick_check`. All working copies
and recovery snapshots verify before old files are moved. Original files remain
in the archive with unchanged file hashes. The manifest and move history record
the exact files. Account IDs, stock movements and financial records are preserved.
