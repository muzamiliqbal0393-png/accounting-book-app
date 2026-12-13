"""Copy an existing SQLite ledger into Neon PostgreSQL without changing the SQLite source.

Usage: set DATABASE_URL in .env, then run:
  python migrate_sqlite_to_postgres.py --sqlite accounting.sqlite3 --email owner@example.com

The selected tenant workspace must not contain journal entries. Existing target rows are never deleted.
"""
import argparse
import os
import sqlite3
import sys

import app as accounting

TABLES = ('branches','accounts','accounting_periods','entries','entry_lines','stock_items','stock_movements','transaction_reversals','adjustments','closing_entries','users')
SERIAL_TABLES = ('branches','accounts','entries','entry_lines','stock_items','stock_movements','adjustments','accounting_periods','users')


def source_rows(source, table):
    exists=source.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone()
    if not exists: return []
    return [dict(row) for row in source.execute(f'SELECT * FROM {table}')]


def ensure_empty_journal(target):
    for table in ('entries','entry_lines','stock_items','stock_movements','transaction_reversals','adjustments','closing_entries'): 
        count=target.execute(f'SELECT COUNT(*) AS n FROM {table}').fetchone()['n']
        if count:
            raise RuntimeError(f'Neon target table {table} already contains {count} row(s). Migration stopped without deleting or overwriting data.')


def migrate(sqlite_path, tenant_email=None, tenant_schema=None):
    if not accounting.USE_POSTGRES:
        raise RuntimeError('Set DATABASE_URL to your Neon PostgreSQL connection string before running the migration.')
    if not os.path.isfile(sqlite_path): raise FileNotFoundError(f'SQLite source not found: {sqlite_path}')
    source=sqlite3.connect(f'file:{os.path.abspath(sqlite_path)}?mode=ro',uri=True)
    source.row_factory=sqlite3.Row
    accounting.init_platform_db()
    public=accounting.connect(schema='public')
    try:
        if tenant_email:
            owner=public.execute('SELECT tenant_schema FROM platform_users WHERE email=? AND role=\'owner\' AND is_active=1',(tenant_email.strip().lower(),)).fetchone()
            if not owner: raise RuntimeError('No active MizanBooks owner account matches --email.')
            tenant_schema=owner['tenant_schema']
    finally: public.close()
    tenant_schema=tenant_schema or os.environ.get('ACCOUNTING_TENANT_SCHEMA','')
    if not accounting.TENANT_RE.fullmatch(tenant_schema):
        raise RuntimeError('Specify --email for the workspace owner or ACCOUNTING_TENANT_SCHEMA from the private tenant schema.')
    # Ensure the selected workspace exists; seed_defaults=False prevents a competing chart.
    accounting.init_db(seed_defaults=False,schema=tenant_schema)
    target=accounting.connect(schema=tenant_schema)
    try:
        ensure_empty_journal(target)
        source_business=source_rows(source,'business')
        source_entries_count=len(source_rows(source,'entries'))
        current=target.execute('SELECT name,base_currency,country,timezone,location,contact FROM business WHERE id=1').fetchone()
        source_base=(source_business[0].get('base_currency') if source_business else None) or current['base_currency']
        if source_entries_count and source_base.upper()!=current['base_currency'].upper():
            raise RuntimeError(f"Source ledger base currency ({source_base}) differs from the Neon workspace ({current['base_currency']}). Choose a matching reporting currency or convert/reconcile the source before migration.")
        if source_business:
            b=source_business[0]
            if current and current['name'] and b.get('name','') and current['name']!=b.get('name',''):
                raise RuntimeError('Neon workspace already has a different business name. Migration stopped to avoid overwriting it.')
        inserted={}
        with target:
            # Migrate the single business profile by its fixed primary key.
            for b in source_business:
                target.execute('''UPDATE business SET business_type=?,name=?,contact=?,location=?,country=?,base_currency=?,timezone=?,period_start=?,period_end=?,allow_outside_period=? WHERE id=1''',(
                    b.get('business_type') or '',b.get('name') or current['name'],b.get('contact') or current['contact'],b.get('location') or current['location'],
                    (b.get('country') or current['country']) if source_entries_count else current['country'],
                    source_base if source_entries_count else current['base_currency'],
                    (b.get('timezone') or current['timezone']) if source_entries_count else current['timezone'],
                    b.get('period_start','2026-01-01'),b.get('period_end','2026-03-31'),b.get('allow_outside_period',0)))
            for table in TABLES:

                rows=source_rows(source,table)
                migrated=[]
                for row in rows:
                    if table=='closing_entries':
                        row.setdefault('stage','legacy'); row.setdefault('is_reversed',0)
                    if table=='entries':
                        row.setdefault('branch_id',1); row.setdefault('currency_code',source_base); row.setdefault('exchange_rate',1)
                    if table=='entry_lines':
                        row.setdefault('original_debit',row.get('debit',0)); row.setdefault('original_credit',row.get('credit',0))
                    if table=='branches':
                        row.setdefault('country','Pakistan'); row.setdefault('currency_code','PKR'); row.setdefault('timezone','UTC'); row.setdefault('is_active',1)
                    if table=='users':
                        # Older SQLite versions may not have had account-management fields.
                        row.setdefault('is_active',1)
                    cols=list(row)
                    placeholders=','.join('?' for _ in cols)
                    if table=='closing_entries': conflict='ON CONFLICT(entry_id) DO NOTHING'
                    elif table=='transaction_reversals': conflict='ON CONFLICT(original_entry_id) DO NOTHING'
                    elif table=='accounting_periods': conflict='ON CONFLICT(id) DO UPDATE SET start_date=EXCLUDED.start_date,end_date=EXCLUDED.end_date,is_active=EXCLUDED.is_active'
                    else: conflict='ON CONFLICT(id) DO NOTHING'
                    if table in ('accounts','branches'):
                        extra=',currency_code' if table=='branches' else ''
                        existing=target.execute(f'SELECT id,code{extra} FROM {table} WHERE id=? OR code=?',(row['id'],row['code'])).fetchall()
                        for found in existing:
                            if found['id']!=row['id'] or found['code']!=row['code']:
                                raise RuntimeError(f"{table.title()} identity conflict for code {row['code']} / id {row['id']}; resolve the workspace before migrating.")
                            if table=='branches' and found['currency_code']!=row['currency_code'] and source_entries_count:
                                raise RuntimeError(f"Branch currency conflict for {row['code']}; migration stopped to preserve local-currency history.")
                    sql=f"INSERT INTO {table} ({','.join(cols)}) VALUES ({placeholders}) {conflict}"
                    target.execute(sql,[row[col] for col in cols]); migrated.append(row)
                inserted[table]=len(migrated)
            for table in SERIAL_TABLES:
                target.execute(f"SELECT setval(pg_get_serial_sequence('{table}','id'),COALESCE(MAX(id),1),COALESCE(MAX(id),0)>0) FROM {table}")
        # Count checks are performed after the single transaction committed.
        for table in ('branches','accounts','entries','entry_lines','stock_items','stock_movements','transaction_reversals','adjustments','closing_entries'): 
            if source_rows(source,table):
                source_count=len(source_rows(source,table)); target_count=target.execute(f'SELECT COUNT(*) AS n FROM {table}').fetchone()['n']
                if target_count < source_count: raise RuntimeError(f'Post-copy verification failed for {table}: source={source_count}, Neon={target_count}.')
        return inserted
    except Exception:
        target.rollback()
        raise
    finally:
        target.close(); source.close()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sqlite',default=accounting.DB_PATH,help='Read-only SQLite source path (default: ACCOUNTING_DB or accounting.sqlite3)')
    parser.add_argument('--email',help='Email of the workspace owner in the Neon platform identity registry')
    parser.add_argument('--tenant-schema',help='Internal workspace schema name (advanced; prefer --email)')
    args=parser.parse_args()
    result=migrate(args.sqlite,tenant_email=args.email,tenant_schema=args.tenant_schema)
    print('Migration complete. SQLite source was opened read-only and left unchanged.')
    for table,count in result.items(): print(f'  {table}: {count} source row(s) processed')
    print('Review the counts in Neon and keep the SQLite file as a backup.')

if __name__=='__main__': main()
