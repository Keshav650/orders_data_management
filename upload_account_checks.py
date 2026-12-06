"""Account evidence available on Amazon and Flipkart imports."""

import sqlite3
from contextlib import closing


def advertiser_id(value):
    value = str(value or '').strip()
    if value.startswith('="') and value.endswith('"'):
        return value[2:-1].strip()
    return value


def saved_advertisers(db):
    return {advertiser_id(row[0]) for row in db.execute("""
        SELECT DISTINCT field.value FROM raw_rows, json_each(raw_rows.payload) AS field
        WHERE sheet IN ('ads_campaign', 'ads_product', 'ads_search_term')
        AND lower(field.key) = 'advertiser account id'
    """) if advertiser_id(row[0])}


def check_upload(accounts, selected, selected_db, digest, order_ids, advertisers=()):
    """Return user-facing evidence and reject a known advertiser conflict."""
    advertisers = set(advertisers) - {''}
    if len(advertisers) > 1:
        raise ValueError('This report contains more than one Amazon Ads advertiser account ID.')
    amazon = accounts.platform == 'amazon'
    imports = 'imports' if amazon else 'file_imports'
    orders = 'orders' if amazon else 'fk_orders'
    key = 'amazon_order_id' if amazon else 'item_id'
    order_ids = sorted(set(order_ids) - {None, ''})
    warnings = []
    matched = False
    account_name = ''
    for account in accounts.list():
        own = account['id'] == selected
        if own:
            account_name = account['name']
            if advertisers:
                known = saved_advertisers(selected_db)
                if known and known != advertisers:
                    raise ValueError('This Amazon Ads advertiser ID conflicts with the selected account’s import history.')
                matched = bool(known)
            continue
        _, path = accounts.resolve(account['id'])
        if not path.is_file():
            continue
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
            if advertisers and saved_advertisers(db).intersection(advertisers):
                raise ValueError(f'This Amazon Ads advertiser ID is already in the import history for {account["name"]}.')
            if db.execute(f'SELECT 1 FROM {imports} WHERE digest=?', (digest,)).fetchone():
                warnings.append(f'This exact file was previously imported into {account["name"]}.')
                continue
            for start in range(0, len(order_ids), 500):
                batch = order_ids[start:start + 500]
                placeholders = ','.join('?' for _ in batch)
                if db.execute(f'SELECT 1 FROM {orders} WHERE {key} IN ({placeholders}) LIMIT 1', batch).fetchone():
                    warnings.append(f'Some order records also appear in {account["name"]}.')
                    break
    if not matched:
        reason = ('This advertiser ID has no match in the selected account’s import history.'
                  if advertisers else 'This report has no supported seller-account identifier.')
        warnings.insert(0, reason)
    return dict(account_name=account_name, matched=matched, warnings=warnings,
                requires_confirmation=bool(warnings))


def require_upload_confirmation(check, confirmed):
    if check and check['requires_confirmation'] and confirmed is not True:
        raise ValueError(f'Confirm that the report belongs to {check["account_name"]} before importing.')
