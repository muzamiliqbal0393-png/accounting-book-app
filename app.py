from flask import Flask, jsonify, request, send_file, render_template, session, has_request_context
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from io import BytesIO, StringIO
from werkzeug.security import generate_password_hash, check_password_hash
import csv, sqlite3, os, secrets, re, json, urllib.request, urllib.parse, time
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass
try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:
    psycopg=None; dict_row=None
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter, landscape
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get('ACCOUNTING_DB', os.path.join(BASE, 'accounting.sqlite3'))
DATABASE_URL=os.environ.get('DATABASE_URL','').strip()
USE_POSTGRES=bool(DATABASE_URL)
if USE_POSTGRES and psycopg is None:
    raise RuntimeError('DATABASE_URL is set but psycopg 3 is not installed. Install requirements.txt.')
AUTH_REQUIRED=os.environ.get('APP_AUTH_REQUIRED','1' if USE_POSTGRES else '0').strip().lower() in ('1','true','yes','on')
SECRET_KEY=os.environ.get('SECRET_KEY')
if AUTH_REQUIRED and os.environ.get('VERCEL') and not SECRET_KEY:
    raise RuntimeError('Set SECRET_KEY in Vercel environment variables before deploying with authentication enabled.')
app = Flask(__name__, template_folder='templates', static_folder='static')
app.config.update(
    SECRET_KEY=SECRET_KEY or secrets.token_hex(32),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    SESSION_COOKIE_SECURE=os.environ.get('VERCEL')=='1',
    PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
)
DBIntegrityError=(sqlite3.IntegrityError, psycopg.IntegrityError) if psycopg else (sqlite3.IntegrityError,)

SCHEMA = '''
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS business (
 id INTEGER PRIMARY KEY CHECK(id=1), business_type TEXT NOT NULL DEFAULT '', name TEXT NOT NULL DEFAULT '',
 contact TEXT NOT NULL DEFAULT '', location TEXT NOT NULL DEFAULT '', country TEXT NOT NULL DEFAULT 'Pakistan', base_currency TEXT NOT NULL DEFAULT 'PKR', timezone TEXT NOT NULL DEFAULT 'Asia/Karachi',
 period_start TEXT NOT NULL DEFAULT '2026-01-01', period_end TEXT NOT NULL DEFAULT '2026-03-31', allow_outside_period INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS branches (
 id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT UNIQUE NOT NULL, name TEXT NOT NULL, country TEXT NOT NULL DEFAULT '',
 currency_code TEXT NOT NULL DEFAULT 'PKR', timezone TEXT NOT NULL DEFAULT 'Asia/Karachi', is_active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS accounts (
 id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
 account_type TEXT NOT NULL CHECK(account_type IN ('Asset','Liability','Equity','Revenue','Expense','Drawings')),
 category TEXT NOT NULL DEFAULT 'other', normal_balance TEXT NOT NULL CHECK(normal_balance IN ('debit','credit')),
 is_temporary INTEGER NOT NULL DEFAULT 0, is_active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS entries (
 id INTEGER PRIMARY KEY AUTOINCREMENT, reference TEXT UNIQUE NOT NULL, entry_date TEXT NOT NULL,
 description TEXT NOT NULL, entry_type TEXT NOT NULL DEFAULT 'transaction' CHECK(entry_type IN ('transaction','adjustment','closing','opening')),
 branch_id INTEGER NOT NULL DEFAULT 1, currency_code TEXT NOT NULL DEFAULT 'PKR', exchange_rate NUMERIC NOT NULL DEFAULT 1,
 source_hash TEXT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS entry_lines (
 id INTEGER PRIMARY KEY AUTOINCREMENT, entry_id INTEGER NOT NULL REFERENCES entries(id) ON DELETE CASCADE,
 account_id INTEGER NOT NULL REFERENCES accounts(id), memo TEXT NOT NULL DEFAULT '', debit NUMERIC NOT NULL DEFAULT 0,
 credit NUMERIC NOT NULL DEFAULT 0, original_debit NUMERIC NOT NULL DEFAULT 0, original_credit NUMERIC NOT NULL DEFAULT 0, CHECK(debit >= 0 AND credit >= 0), CHECK(NOT(debit > 0 AND credit > 0)), CHECK(debit > 0 OR credit > 0)
);
CREATE TABLE IF NOT EXISTS adjustments (
 id INTEGER PRIMARY KEY AUTOINCREMENT, entry_id INTEGER NOT NULL UNIQUE REFERENCES entries(id) ON DELETE CASCADE,
 adjustment_type TEXT NOT NULL, notes TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS accounting_periods (
 id INTEGER PRIMARY KEY AUTOINCREMENT, start_date TEXT NOT NULL, end_date TEXT NOT NULL, is_active INTEGER NOT NULL DEFAULT 1,
 CHECK(end_date >= start_date)
);
CREATE TABLE IF NOT EXISTS closing_entries (
 entry_id INTEGER PRIMARY KEY REFERENCES entries(id) ON DELETE CASCADE, closing_date TEXT NOT NULL,
 stage TEXT NOT NULL DEFAULT 'legacy', is_reversed INTEGER NOT NULL DEFAULT 0, posted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS users (
 id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL,
 role TEXT NOT NULL DEFAULT 'owner', display_name TEXT NOT NULL DEFAULT '', is_active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS transaction_reversals (
 original_entry_id INTEGER PRIMARY KEY REFERENCES entries(id), reversal_entry_id INTEGER NOT NULL UNIQUE REFERENCES entries(id),
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS stock_items (
 id INTEGER PRIMARY KEY AUTOINCREMENT, sku TEXT NOT NULL UNIQUE, name TEXT NOT NULL, unit TEXT NOT NULL DEFAULT 'unit',
 inventory_account_id INTEGER NOT NULL REFERENCES accounts(id), sales_account_id INTEGER NOT NULL REFERENCES accounts(id),
 cogs_account_id INTEGER NOT NULL REFERENCES accounts(id), is_active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS stock_movements (
 id INTEGER PRIMARY KEY AUTOINCREMENT, entry_id INTEGER NOT NULL UNIQUE REFERENCES entries(id) ON DELETE CASCADE,
 item_id INTEGER NOT NULL REFERENCES stock_items(id), branch_id INTEGER NOT NULL REFERENCES branches(id), movement_date TEXT NOT NULL,
 movement_type TEXT NOT NULL CHECK(movement_type IN ('purchase','sale','reversal')), qty_in NUMERIC NOT NULL DEFAULT 0,
 qty_out NUMERIC NOT NULL DEFAULT 0, unit_cost NUMERIC NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_stock_movements_item_branch_date ON stock_movements(item_id,branch_id,movement_date,id);
CREATE VIEW IF NOT EXISTS journal_entries AS SELECT * FROM entries;
CREATE VIEW IF NOT EXISTS transactions AS SELECT * FROM entries WHERE entry_type IN ('transaction','opening');
CREATE INDEX IF NOT EXISTS idx_entries_date ON entries(entry_date);
CREATE INDEX IF NOT EXISTS idx_lines_account ON entry_lines(account_id);
'''

POSTGRES_SCHEMA = '''
CREATE TABLE IF NOT EXISTS business (
 id INTEGER PRIMARY KEY CHECK(id=1), business_type TEXT NOT NULL DEFAULT '', name TEXT NOT NULL DEFAULT '',
 contact TEXT NOT NULL DEFAULT '', location TEXT NOT NULL DEFAULT '', country TEXT NOT NULL DEFAULT 'Pakistan', base_currency TEXT NOT NULL DEFAULT 'PKR', timezone TEXT NOT NULL DEFAULT 'Asia/Karachi',
 period_start TEXT NOT NULL DEFAULT '2026-01-01', period_end TEXT NOT NULL DEFAULT '2026-03-31', allow_outside_period SMALLINT NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS branches (
 id BIGSERIAL PRIMARY KEY, code TEXT UNIQUE NOT NULL, name TEXT NOT NULL, country TEXT NOT NULL DEFAULT '',
 currency_code TEXT NOT NULL DEFAULT 'PKR', timezone TEXT NOT NULL DEFAULT 'Asia/Karachi', is_active SMALLINT NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS accounts (
 id BIGSERIAL PRIMARY KEY, code TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
 account_type TEXT NOT NULL CHECK(account_type IN ('Asset','Liability','Equity','Revenue','Expense','Drawings')),
 category TEXT NOT NULL DEFAULT 'other', normal_balance TEXT NOT NULL CHECK(normal_balance IN ('debit','credit')),
 is_temporary SMALLINT NOT NULL DEFAULT 0, is_active SMALLINT NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS entries (
 id BIGSERIAL PRIMARY KEY, reference TEXT UNIQUE NOT NULL, entry_date TEXT NOT NULL,
 description TEXT NOT NULL, entry_type TEXT NOT NULL DEFAULT 'transaction' CHECK(entry_type IN ('transaction','adjustment','closing','opening')),
 branch_id BIGINT NOT NULL DEFAULT 1, currency_code TEXT NOT NULL DEFAULT 'PKR', exchange_rate NUMERIC(18,8) NOT NULL DEFAULT 1,
 source_hash TEXT, created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS entry_lines (
 id BIGSERIAL PRIMARY KEY, entry_id BIGINT NOT NULL REFERENCES entries(id) ON DELETE CASCADE,
 account_id BIGINT NOT NULL REFERENCES accounts(id), memo TEXT NOT NULL DEFAULT '', debit NUMERIC(18,2) NOT NULL DEFAULT 0,
 credit NUMERIC(18,2) NOT NULL DEFAULT 0, original_debit NUMERIC(18,2) NOT NULL DEFAULT 0, original_credit NUMERIC(18,2) NOT NULL DEFAULT 0, CHECK(debit >= 0 AND credit >= 0), CHECK(NOT(debit > 0 AND credit > 0)), CHECK(debit > 0 OR credit > 0)
);
CREATE TABLE IF NOT EXISTS adjustments (
 id BIGSERIAL PRIMARY KEY, entry_id BIGINT NOT NULL UNIQUE REFERENCES entries(id) ON DELETE CASCADE,
 adjustment_type TEXT NOT NULL, notes TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS accounting_periods (
 id BIGSERIAL PRIMARY KEY, start_date TEXT NOT NULL, end_date TEXT NOT NULL, is_active SMALLINT NOT NULL DEFAULT 1,
 CHECK(end_date >= start_date)
);
CREATE TABLE IF NOT EXISTS closing_entries (
 entry_id BIGINT PRIMARY KEY REFERENCES entries(id) ON DELETE CASCADE, closing_date TEXT NOT NULL,
 stage TEXT NOT NULL DEFAULT 'legacy', is_reversed SMALLINT NOT NULL DEFAULT 0, posted_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS users (
 id BIGSERIAL PRIMARY KEY, username TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL,
 role TEXT NOT NULL DEFAULT 'owner', display_name TEXT NOT NULL DEFAULT '', is_active SMALLINT NOT NULL DEFAULT 1, created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS transaction_reversals (
 original_entry_id BIGINT PRIMARY KEY REFERENCES entries(id), reversal_entry_id BIGINT NOT NULL UNIQUE REFERENCES entries(id),
 created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS stock_items (
 id BIGSERIAL PRIMARY KEY, sku TEXT NOT NULL UNIQUE, name TEXT NOT NULL, unit TEXT NOT NULL DEFAULT 'unit',
 inventory_account_id BIGINT NOT NULL REFERENCES accounts(id), sales_account_id BIGINT NOT NULL REFERENCES accounts(id),
 cogs_account_id BIGINT NOT NULL REFERENCES accounts(id), is_active SMALLINT NOT NULL DEFAULT 1, created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS stock_movements (
 id BIGSERIAL PRIMARY KEY, entry_id BIGINT NOT NULL UNIQUE REFERENCES entries(id) ON DELETE CASCADE,
 item_id BIGINT NOT NULL REFERENCES stock_items(id), branch_id BIGINT NOT NULL REFERENCES branches(id), movement_date TEXT NOT NULL,
 movement_type TEXT NOT NULL CHECK(movement_type IN ('purchase','sale','reversal')), qty_in NUMERIC(18,4) NOT NULL DEFAULT 0,
 qty_out NUMERIC(18,4) NOT NULL DEFAULT 0, unit_cost NUMERIC(18,6) NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_stock_movements_item_branch_date ON stock_movements(item_id,branch_id,movement_date,id);
CREATE OR REPLACE VIEW journal_entries AS SELECT * FROM entries;
CREATE OR REPLACE VIEW transactions AS SELECT * FROM entries WHERE entry_type IN ('transaction','opening');
CREATE INDEX IF NOT EXISTS idx_entries_date ON entries(entry_date);
CREATE INDEX IF NOT EXISTS idx_lines_account ON entry_lines(account_id);
'''

FX_CACHE={}
PLATFORM_SCHEMA='public'
TENANT_RE=re.compile(r'^tenant_[a-f0-9]{20}$')

def active_schema():
    if USE_POSTGRES and has_request_context():
        value=session.get('tenant_schema')
        if isinstance(value,str) and TENANT_RE.fullmatch(value): return value
    return PLATFORM_SCHEMA

class PostgresConnection:
    """Small qmark-to-psycopg adapter to keep existing route SQL backward-compatible."""
    def __init__(self, conn): self._conn=conn
    def set_schema(self,schema):
        if not isinstance(schema,str) or not (schema=='public' or TENANT_RE.fullmatch(schema)): raise ValueError('Invalid workspace schema.')
        self._conn.execute('SET search_path TO '+('public' if schema=='public' else '"'+schema+'"'))
    def execute(self, sql, params=()): return self._conn.execute(sql.replace('?', '%s'), params or ())
    def executemany(self, sql, params):
        with self._conn.cursor() as cur:
            cur.executemany(sql.replace('?', '%s'), params)
            return cur
    def commit(self): return self._conn.commit()
    def rollback(self): return self._conn.rollback()
    def close(self): return self._conn.close()
    def __enter__(self): return self
    def __exit__(self, exc_type, exc_val, exc_tb):
        if exc_type is None: self._conn.commit()
        else: self._conn.rollback()
        return False

def connect(schema=None):
    if USE_POSTGRES:
        wrapped=PostgresConnection(psycopg.connect(DATABASE_URL, row_factory=dict_row, connect_timeout=10, prepare_threshold=None))
        wrapped.set_schema(schema or active_schema())
        return wrapped
    conn=sqlite3.connect(DB_PATH)
    conn.row_factory=sqlite3.Row
    conn.execute('PRAGMA foreign_keys=ON')
    return conn

def _seed_admin(conn):
    username=(os.environ.get('ADMIN_USERNAME') or '').strip()
    password=os.environ.get('ADMIN_PASSWORD') or ''
    if username and password and not conn.execute('SELECT 1 FROM users LIMIT 1').fetchone():
        hashed=generate_password_hash(password)
        if USE_POSTGRES:
            conn.execute('INSERT INTO users(username,password_hash,is_active) VALUES(?,?,1) ON CONFLICT(username) DO NOTHING',(username,hashed))
        else:
            conn.execute('INSERT OR IGNORE INTO users(username,password_hash,is_active) VALUES(?,?,1)',(username,hashed))

def init_platform_db():
    """Public identity table; accounting records live in isolated tenant schemas."""
    if not USE_POSTGRES: return
    c=connect(schema='public')
    try:
        with c:
            c.execute("CREATE TABLE IF NOT EXISTS platform_users (id BIGSERIAL PRIMARY KEY, email TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL, tenant_schema TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'owner', display_name TEXT NOT NULL DEFAULT '', is_active SMALLINT NOT NULL DEFAULT 1, created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP)")
            c.execute('CREATE INDEX IF NOT EXISTS idx_platform_users_tenant ON platform_users(tenant_schema)')
    finally: c.close()

def init_db(seed_defaults=True,schema=None):
    """Idempotent workspace schema initialization; never drops or resets data."""
    conn=connect(schema='public' if USE_POSTGRES and schema else schema)
    try:
        if USE_POSTGRES:
            if schema and schema!='public':
                if not TENANT_RE.fullmatch(schema): raise ValueError('Invalid workspace schema.')
                with conn: conn.execute('CREATE SCHEMA IF NOT EXISTS "'+schema+'"')
                conn.set_schema(schema)
            with conn:
                for statement in POSTGRES_SCHEMA.split(';'):
                    if statement.strip(): conn.execute(statement)
                conn.execute("ALTER TABLE closing_entries ADD COLUMN IF NOT EXISTS stage TEXT NOT NULL DEFAULT 'legacy'")
                conn.execute('ALTER TABLE closing_entries ADD COLUMN IF NOT EXISTS is_reversed SMALLINT NOT NULL DEFAULT 0')
                for col,definition in [('country',"TEXT NOT NULL DEFAULT 'Pakistan'"),('base_currency',"TEXT NOT NULL DEFAULT 'PKR'"),('timezone',"TEXT NOT NULL DEFAULT 'Asia/Karachi'")]: conn.execute(f'ALTER TABLE business ADD COLUMN IF NOT EXISTS {col} {definition}')
                conn.execute("ALTER TABLE entries ADD COLUMN IF NOT EXISTS branch_id BIGINT NOT NULL DEFAULT 1")
                conn.execute("ALTER TABLE entries ADD COLUMN IF NOT EXISTS currency_code TEXT NOT NULL DEFAULT 'PKR'")
                conn.execute('ALTER TABLE entries ADD COLUMN IF NOT EXISTS exchange_rate NUMERIC(18,8) NOT NULL DEFAULT 1')
                conn.execute('ALTER TABLE entry_lines ADD COLUMN IF NOT EXISTS original_debit NUMERIC(18,2) NOT NULL DEFAULT 0')
                conn.execute('ALTER TABLE entry_lines ADD COLUMN IF NOT EXISTS original_credit NUMERIC(18,2) NOT NULL DEFAULT 0')
                conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS role TEXT NOT NULL DEFAULT 'owner'")
                conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS display_name TEXT NOT NULL DEFAULT ''")
                conn.execute('UPDATE entry_lines SET original_debit=debit WHERE original_debit=0 AND debit>0')
                conn.execute('UPDATE entry_lines SET original_credit=credit WHERE original_credit=0 AND credit>0')
                conn.execute('INSERT INTO business(id) VALUES(1) ON CONFLICT(id) DO NOTHING')
                conn.execute("INSERT INTO branches(code,name,country,currency_code,timezone) SELECT 'HO','Head Office',country,base_currency,timezone FROM business WHERE id=1 AND NOT EXISTS(SELECT 1 FROM branches)")
                if not conn.execute('SELECT 1 FROM accounting_periods LIMIT 1').fetchone():
                    conn.execute('INSERT INTO accounting_periods(start_date,end_date,is_active) SELECT period_start,period_end,1 FROM business WHERE id=1')
                if seed_defaults:
                    for account in DEFAULT_ACCOUNTS:
                        conn.execute('INSERT INTO accounts(code,name,account_type,category,normal_balance,is_temporary) VALUES(?,?,?,?,?,?) ON CONFLICT(code) DO NOTHING',account)
                _seed_admin(conn)
        else:
            conn.executescript(SCHEMA)
            # Additive migrations are intentionally non-destructive.
            close_cols={r['name'] for r in conn.execute('PRAGMA table_info(closing_entries)')}
            if 'stage' not in close_cols: conn.execute("ALTER TABLE closing_entries ADD COLUMN stage TEXT NOT NULL DEFAULT 'legacy'")
            if 'is_reversed' not in close_cols: conn.execute('ALTER TABLE closing_entries ADD COLUMN is_reversed INTEGER NOT NULL DEFAULT 0')
            for col,definition in [('country',"TEXT NOT NULL DEFAULT 'Pakistan'"),('base_currency',"TEXT NOT NULL DEFAULT 'PKR'"),('timezone',"TEXT NOT NULL DEFAULT 'Asia/Karachi'")]:
                if col not in {r['name'] for r in conn.execute('PRAGMA table_info(business)')}: conn.execute(f'ALTER TABLE business ADD COLUMN {col} {definition}')
            for table,cols in [('entries',[('branch_id','INTEGER NOT NULL DEFAULT 1'),('currency_code',"TEXT NOT NULL DEFAULT 'PKR'"),('exchange_rate','NUMERIC NOT NULL DEFAULT 1')]),('entry_lines',[('original_debit','NUMERIC NOT NULL DEFAULT 0'),('original_credit','NUMERIC NOT NULL DEFAULT 0')]),('users',[('role',"TEXT NOT NULL DEFAULT 'owner'"),('display_name',"TEXT NOT NULL DEFAULT ''")])]:
                existing={r['name'] for r in conn.execute(f'PRAGMA table_info({table})')}
                for col,definition in cols:
                    if col not in existing: conn.execute(f'ALTER TABLE {table} ADD COLUMN {col} {definition}')
            conn.execute('UPDATE entry_lines SET original_debit=debit WHERE original_debit=0 AND debit>0')
            conn.execute('UPDATE entry_lines SET original_credit=credit WHERE original_credit=0 AND credit>0')
            conn.execute("INSERT OR IGNORE INTO business(id) VALUES(1)")
            conn.execute("INSERT OR IGNORE INTO branches(code,name,country,currency_code,timezone) SELECT 'HO','Head Office',country,base_currency,timezone FROM business WHERE id=1")
            if not conn.execute('SELECT 1 FROM accounting_periods LIMIT 1').fetchone():
                b=conn.execute('SELECT period_start,period_end FROM business WHERE id=1').fetchone()
                conn.execute('INSERT INTO accounting_periods(start_date,end_date,is_active) VALUES(?,?,1)',(b['period_start'],b['period_end']))
            if seed_defaults:
                for account in DEFAULT_ACCOUNTS:
                    conn.execute('INSERT OR IGNORE INTO accounts(code,name,account_type,category,normal_balance,is_temporary) VALUES(?,?,?,?,?,?)',account)
            _seed_admin(conn)
            conn.commit()
    finally: conn.close()


DEFAULT_ACCOUNTS = [
('1000','Cash','Asset','cash','debit',0),('1010','Bank','Asset','cash','debit',0),('1100','Accounts Receivable / Debtors','Asset','debtors','debit',0),
('1200','Inventory / Closing Stock','Asset','closing_stock','debit',0),('1210','Stock on Hand (Perpetual)','Asset','inventory','debit',0),('1300','Prepaid Expenses','Asset','current_asset','debit',0),('1500','Equipment','Asset','noncurrent_asset','debit',0),
('1510','Accumulated Depreciation','Asset','contra_asset','credit',0),('2000','Accounts Payable / Creditors','Liability','creditors','credit',0),('2100','Outstanding Expenses','Liability','outstanding_expenses','credit',0),
('2200','Income Received in Advance','Liability','current_liability','credit',0),('2300','Other Liabilities','Liability','other_liability','credit',0),
('3000','Owner Capital','Equity','capital','credit',0),('3100','Drawings','Drawings','drawings','debit',1),('3200','Income Summary','Equity','income_summary','credit',1),
('3210','Trading Account','Equity','trading_summary','credit',1),('3220','Profit and Loss Account','Equity','profit_loss_summary','credit',1),('1110','Provision for Doubtful Debts','Asset','contra_asset','credit',0),
('4000','Sales Revenue','Revenue','sales','credit',1),('4010','Sales Returns','Revenue','sales_returns','debit',1),('4100','Other Income','Revenue','other_income','credit',1),('4110','Outstanding Income Receivable','Asset','current_asset','debit',0),
('5000','Purchases','Expense','purchases','debit',1),('5020','Stock Cost of Goods Sold','Expense','stock_cogs','debit',1),('5010','Purchase Returns','Expense','purchase_returns','credit',1),('5100','Opening Stock','Expense','opening_stock','debit',1),
('5200','Direct Expenses','Expense','direct_expense','debit',1),('6000','Rent Expense','Expense','indirect_expense','debit',1),('6010','Salaries Expense','Expense','indirect_expense','debit',1),
('6020','Utilities Expense','Expense','indirect_expense','debit',1),('6030','Depreciation Expense','Expense','indirect_expense','debit',1),('6040','Bad Debts Expense','Expense','indirect_expense','debit',1),
('6050','Doubtful Debts Expense','Expense','indirect_expense','debit',1),('6060','Interest on Capital Expense','Expense','indirect_expense','debit',1),
('6070','Interest on Drawings Income','Revenue','other_income','credit',1),('6080','Other Expenses','Expense','indirect_expense','debit',1),('4120','Closing Stock Adjustment','Revenue','closing_stock_offset','credit',1)
]



@app.before_request
def enforce_session_security():
    if not AUTH_REQUIRED or not request.path.startswith('/api/') or request.path=='/api/health':
        return None
    public={'/api/auth/status','/api/login','/api/register'}
    if request.method in ('POST','PUT','PATCH','DELETE'):
        expected=session.get('csrf_token',''); supplied=request.headers.get('X-CSRF-Token','')
        if not expected or not secrets.compare_digest(expected,supplied):
            return jsonify({'error':'Security token missing or expired. Refresh the page and try again.'}),403
    if request.path not in public and not session.get('user_id'):
        return jsonify({'error':'Sign in is required to access accounting records.'}),401
    if request.method in ('POST','PUT','PATCH','DELETE') and session.get('role')=='viewer' and request.path not in public:
        return jsonify({'error':'This account has view-only access. Ask the business owner for permission.'}),403
    return None

@app.after_request
def add_security_headers(response):
    response.headers.setdefault('X-Content-Type-Options','nosniff')
    response.headers.setdefault('X-Frame-Options','SAMEORIGIN')
    response.headers.setdefault('Referrer-Policy','strict-origin-when-cross-origin')
    response.headers.setdefault('Cache-Control','no-store' if request.path.startswith('/api/') else 'public, max-age=300')
    return response

def err(msg, status=400): return jsonify({'error':msg}), status

def money(v):
    try:
        d=Decimal(str(v or '0')).quantize(Decimal('0.01'))
        if not d.is_finite() or d < 0: raise ValueError()
        return float(d)
    except (InvalidOperation, ValueError, TypeError): raise ValueError('Amounts must be valid non-negative numbers.')

def period(conn):
    r=conn.execute('SELECT start_date AS period_start,end_date AS period_end FROM accounting_periods WHERE is_active=1 ORDER BY id DESC LIMIT 1').fetchone()
    if r:
        b=conn.execute('SELECT allow_outside_period FROM business WHERE id=1').fetchone()
        return {'period_start':r['period_start'],'period_end':r['period_end'],'allow_outside_period':b['allow_outside_period']}
    return conn.execute('SELECT period_start,period_end,allow_outside_period FROM business WHERE id=1').fetchone()

def validate_date(conn, ds):
    try: d=date.fromisoformat(ds)
    except Exception: raise ValueError('Enter a valid transaction date (YYYY-MM-DD).')
    p=period(conn)
    if not p['allow_outside_period'] and not (p['period_start'] <= ds <= p['period_end']):
        raise ValueError(f"Date must be within the accounting period ({p['period_start']} to {p['period_end']}).")
    return d.isoformat()

def account_map(conn): return {r['id']:dict(r) for r in conn.execute('SELECT * FROM accounts')}

def post_entry(conn, payload, entry_type='transaction', existing_id=None):
    ref=(payload.get('reference') or '').strip()
    ds=(payload.get('date') or '').strip(); desc=(payload.get('description') or '').strip()
    lines=payload.get('lines')
    if not desc: raise ValueError('Description is required.')
    if not isinstance(lines,list) or len(lines)<2: raise ValueError('An entry needs at least two account lines.')
    validate_date(conn,ds)
    try: branch_id=int(payload.get('branch_id') or 1)
    except (ValueError,TypeError): raise ValueError('Choose a valid branch.')
    branch=conn.execute('SELECT * FROM branches WHERE id=? AND is_active=1',(branch_id,)).fetchone()
    if not branch: raise ValueError('The selected branch is missing or inactive.')
    business=conn.execute('SELECT base_currency FROM business WHERE id=1').fetchone(); base_currency=(business['base_currency'] or 'PKR').upper(); currency=(branch['currency_code'] or base_currency).upper()
    if (payload.get('currency_code') or currency).upper()!=currency: raise ValueError('Transaction currency must match the selected branch currency.')
    try: rate=Decimal(str(payload.get('exchange_rate') or ('1' if currency==base_currency else '0')))
    except (InvalidOperation,TypeError): raise ValueError('Enter a valid positive exchange rate.')
    if not rate.is_finite() or rate<=0: raise ValueError(f'Enter a positive {currency} to {base_currency} exchange rate.')
    if currency==base_currency: rate=Decimal('1')
    amap=account_map(conn); checked=[]; deb=Decimal('0'); cred=Decimal('0'); base_deb=Decimal('0'); base_cred=Decimal('0')
    for line in lines:
        try: aid=int(line.get('account_id'))
        except Exception: raise ValueError('Select a valid account for every line.')
        if aid not in amap or not amap[aid]['is_active']: raise ValueError('An account is missing or inactive.')
        d=Decimal(str(money(line.get('debit',0)))); c=Decimal(str(money(line.get('credit',0))))
        if d and c: raise ValueError('A line cannot contain both a debit and a credit.')
        if not d and not c: raise ValueError('Each line must have a debit or a credit amount.')
        deb+=d; cred+=c
        bd=(d*rate).quantize(Decimal('0.01')); bc=(c*rate).quantize(Decimal('0.01'))
        base_deb+=bd; base_cred+=bc
        checked.append((aid,(line.get('memo') or '').strip(),float(bd),float(bc),float(d),float(c)))
    if deb<=0 or deb!=cred: raise ValueError(f'Entry is not balanced in {currency}. Debits {deb:.2f}; credits {cred:.2f}.')
    if base_deb!=base_cred: raise ValueError(f'FX rounding makes the converted entry unbalanced in {base_currency} ({base_deb:.2f} vs {base_cred:.2f}). Adjust the source amounts or approved rate by a cent.')
    if not ref: ref=f'{"ADJ" if entry_type=="adjustment" else "TXN"}-{datetime.now():%Y%m%d%H%M%S}-{os.urandom(2).hex().upper()}'
    # Closed periods are locked: preserve the source and closing journals until the user explicitly reopens.
    if entry_type in ('transaction','opening','adjustment') and conn.execute("SELECT 1 FROM closing_entries WHERE is_reversed=0 AND stage!='reversal' LIMIT 1").fetchone():
        raise ValueError('This accounting period is closed. Reopen it first; existing closing entries will be preserved and reversed, not deleted.')
    if existing_id:
        conn.execute('UPDATE entries SET reference=?,entry_date=?,description=?,branch_id=?,currency_code=?,exchange_rate=? WHERE id=?',(ref,ds,desc,branch_id,currency,float(rate),existing_id))
        conn.execute('DELETE FROM entry_lines WHERE entry_id=?',(existing_id,)); entry_id=existing_id
    else:
        cur=conn.execute('INSERT INTO entries(reference,entry_date,description,entry_type,branch_id,currency_code,exchange_rate) VALUES(?,?,?,?,?,?,?)'+(' RETURNING id' if USE_POSTGRES else ''),(ref,ds,desc,entry_type,branch_id,currency,float(rate))); entry_id=cur.fetchone()['id'] if USE_POSTGRES else cur.lastrowid
    conn.executemany('INSERT INTO entry_lines(entry_id,account_id,memo,debit,credit,original_debit,original_credit) VALUES(?,?,?,?,?,?,?)',[(entry_id,*line) for line in checked])
    return entry_id,ref

def get_entries(conn, types=None, branch_id=None):
    q='SELECT e.*,b.code branch_code,b.name branch_name,l.id line_id,l.account_id,l.memo,l.debit,l.credit,l.original_debit,l.original_credit,a.code account_code,a.name account_name,a.account_type,a.category,a.normal_balance FROM entries e LEFT JOIN branches b ON b.id=e.branch_id JOIN entry_lines l ON e.id=l.entry_id JOIN accounts a ON a.id=l.account_id'
    params=[]
    clauses=[]
    if types: clauses.append('e.entry_type IN ('+','.join('?' for _ in types)+')'); params.extend(types)
    if branch_id is not None: clauses.append('e.branch_id=?'); params.append(branch_id)
    if clauses: q+=' WHERE '+' AND '.join(clauses)
    q+=' ORDER BY e.entry_date,e.id,l.id'
    return [dict(r) for r in conn.execute(q,params)]

def balances(conn, types=None, start=None, end=None, branch_id=None):
    accs=account_map(conn); bal={i:0.0 for i in accs}
    q='SELECT l.account_id, SUM(l.debit) d, SUM(l.credit) c FROM entries e JOIN entry_lines l ON e.id=l.entry_id WHERE 1=1'; p=[]
    if types:
        q+=' AND e.entry_type IN ('+','.join('?' for _ in types)+')'; p.extend(types)
    if start: q+=' AND e.entry_date>=?'; p.append(start)
    if end: q+=' AND e.entry_date<=?'; p.append(end)
    if branch_id is not None: q+=' AND e.branch_id=?'; p.append(branch_id)
    q+=' GROUP BY l.account_id'
    for r in conn.execute(q,p):
        a=accs[r['account_id']]; net=float(r['d'] or 0)-float(r['c'] or 0)
        bal[r['account_id']]=net if a['normal_balance']=='debit' else -net
    return accs,bal

def tb_rows(accs, bal, include_temporary=True):
    rows=[]
    for i,a in accs.items():
        if not include_temporary and (a['is_temporary'] or a['account_type'] not in ('Asset','Liability','Equity') or a['category'] in ('drawings','income_summary','trading_summary','profit_loss_summary')): continue
        v=round(bal.get(i,0),2)
        if abs(v)<0.005: continue
        debit = v if (v > 0 and a['normal_balance']=='debit') else (-v if v < 0 and a['normal_balance']=='credit' else 0)
        credit = v if (v > 0 and a['normal_balance']=='credit') else (-v if v < 0 and a['normal_balance']=='debit' else 0)
        rows.append({'account_id':i,'code':a['code'],'account':a['name'],'type':a['account_type'],'category':a['category'],'debit':round2(debit),'credit':round2(credit)})
    rows.sort(key=lambda x:x['code'])
    return rows

def totals(rows, debit='debit', credit='credit'):
    return {'debit':round(sum(r.get(debit,0) for r in rows),2),'credit':round(sum(r.get(credit,0) for r in rows),2)}
def get_business(conn): return dict(conn.execute('SELECT * FROM business WHERE id=1').fetchone())
def signed_for(accs,bal,category):
    # balances() stores the normal-side amount as positive.
    return sum(bal.get(i,0) for i,a in accs.items() if a['category']==category)
def abs_category(accs,bal,category): return round2(signed_for(accs,bal,category))
def round2(x): return round(float(x or 0),2)


def report_data(conn, key, branch_id=None):
    biz=get_business(conn)
    scope_name='All branches · consolidated'
    if branch_id is not None:
        branch=conn.execute('SELECT name,code FROM branches WHERE id=?',(branch_id,)).fetchone()
        if not branch: raise ValueError('Selected branch does not exist.')
        scope_name=f"{branch['code']} · {branch['name']} · reporting currency {biz.get('base_currency','PKR')}"
    title_map={'journal':'General Journal','ledger':'Ledger Accounts','trial-balance':'Trial Balance','adjusted-trial-balance':'Adjusted Trial Balance','trading':'Trading Account','profit-loss':'Profit and Loss Account','balance-sheet':'Balance Sheet','closing':'Closing Entries','post-closing':'Post-Closing Trial Balance'}
    if key not in title_map: raise ValueError('Unknown report.')
    if key=='journal':
        rows=get_entries(conn,branch_id=branch_id)
        return {'title':title_map[key],'business':biz,'scope':scope_name,'columns':['Date','Reference','Particulars','Account','Debit','Credit','Type'],'rows':[[r['entry_date'],r['reference'],r['description'],f"{r['account_code']} · {r['account_name']}",round2(r['debit']),round2(r['credit']),r['entry_type'].title()] for r in rows], 'totals':{'debit':round2(sum(r['debit'] for r in rows)),'credit':round2(sum(r['credit'] for r in rows))}}
    if key=='ledger':
        entries=get_entries(conn,branch_id=branch_id); accs=account_map(conn); rows=[]; pstart=period(conn)['period_start']; pend=period(conn)['period_end']
        grouped={i:{'opening':0.0,'details':[]} for i in accs}
        for r in entries:
            a=accs[r['account_id']]; signed=(float(r['debit'] or 0)-float(r['credit'] or 0))*(1 if a['normal_balance']=='debit' else -1)
            if r['entry_type']=='opening' or r['entry_date']<pstart: grouped[a['id']]['opening']+=signed
            else: grouped[a['id']]['details'].append((r,signed))
        for aid,a in sorted(accs.items(),key=lambda item:item[1]['code']):
            ledger=grouped[aid]
            if not ledger['opening'] and not ledger['details']: continue
            label=a['code']+' · '+a['name']; running=ledger['opening']
            rows.append([label,pstart,'','Opening balance',0,0,round2(running),a['normal_balance'].title()])
            for r,signed in ledger['details']:
                running+=signed
                rows.append([label,r['entry_date'],r['reference'],r['description'],round2(r['debit']),round2(r['credit']),round2(running),a['normal_balance'].title()])
            rows.append([label,pend,'','Closing balance',0,0,round2(running),a['normal_balance'].title()])
        return {'title':title_map[key],'business':biz,'scope':scope_name,'columns':['Account','Date','Reference','Particulars','Debit','Credit','Running Balance','Balance Side'],'rows':rows}
    if key in ('trial-balance','adjusted-trial-balance','post-closing'):
        types={'trial-balance':['transaction','opening'],'adjusted-trial-balance':['transaction','opening','adjustment'],'post-closing':['transaction','opening','adjustment','closing']}[key]
        accs,b=balances(conn,types,branch_id=branch_id); rows=tb_rows(accs,b, key!='post-closing')
        if key=='post-closing': rows=tb_rows(accs,b,False)
        total=totals(rows); balanced=abs(total['debit']-total['credit'])<0.01
        active_close=bool(conn.execute("SELECT 1 FROM closing_entries WHERE is_reversed=0 AND stage!='reversal' LIMIT 1").fetchone())
        return {'title':title_map[key],'business':biz,'scope':scope_name,'columns':['Code','Account Name','Debit Balance','Credit Balance'],'rows':[[r['code'],r['account'],r['debit'],r['credit']] for r in rows], 'totals':total,'balanced':balanced if key!='post-closing' else (balanced and active_close),'closed':active_close if key=='post-closing' else None,'status':'balanced' if balanced and (key!='post-closing' or active_close) else ('not_closed' if key=='post-closing' and not active_close else 'not_balanced')}
    # Statements are prepared from all ordinary and adjustment postings, never closing entries.
    accs,b=balances(conn,['transaction','opening','adjustment'],branch_id=branch_id)
    if key=='trading':
        opening=abs_category(accs,b,'opening_stock'); purchases=abs_category(accs,b,'purchases'); returns=abs_category(accs,b,'purchase_returns'); direct=abs_category(accs,b,'direct_expense'); stock_cogs=abs_category(accs,b,'stock_cogs'); stock=abs_category(accs,b,'closing_stock')
        sales=abs_category(accs,b,'sales'); sales_returns=abs_category(accs,b,'sales_returns')
        net_sales= sales-sales_returns; cogs=opening+purchases-returns+direct+stock_cogs-stock; gp=net_sales-cogs
        rows=[['Net Sales',net_sales],['Opening Stock',opening],['Purchases',purchases],['Less: Purchase Returns',-returns],['Direct Expenses',direct],['Stock COGS · weighted average',stock_cogs],['Less: Closing Stock',-stock],['Cost of Goods Sold',cogs],['Gross Profit' if gp>=0 else 'Gross Loss',abs(round2(gp))]]
        return {'title':title_map[key],'business':biz,'scope':scope_name,'columns':['Particulars','Amount'],'rows':rows,'totals':{'net_sales':round2(net_sales),'cogs':round2(cogs),'gross_profit':round2(gp)}}
    if key=='profit-loss':
        sales=abs_category(accs,b,'sales')-abs_category(accs,b,'sales_returns'); cogs=abs_category(accs,b,'opening_stock')+abs_category(accs,b,'purchases')-abs_category(accs,b,'purchase_returns')+abs_category(accs,b,'direct_expense')+abs_category(accs,b,'stock_cogs')-abs_category(accs,b,'closing_stock')
        gp=sales-cogs; other=abs_category(accs,b,'other_income'); expense=abs_category(accs,b,'indirect_expense'); net=gp+other-expense
        rows=[['Gross Profit' if gp>=0 else 'Gross Loss',abs(round2(gp))],['Other Incomes',other],['Indirect Expenses',expense],['Net Profit' if net>=0 else 'Net Loss',abs(round2(net))]]
        return {'title':title_map[key],'business':biz,'scope':scope_name,'columns':['Particulars','Amount'],'rows':rows,'totals':{'gross_profit':round2(gp),'other_income':round2(other),'indirect_expenses':round2(expense),'net_profit':round2(net)}}
    if key=='balance-sheet':
        net=calc_profit(accs,b); capital=abs_category(accs,b,'capital'); drawings=abs_category(accs,b,'drawings')
        assetcats=['cash','debtors','closing_stock','current_asset','noncurrent_asset','other_asset','contra_asset']
        liabilitycats=['creditors','outstanding_expenses','current_liability','other_liability']
        asset_rows=[]; liability_rows=[]; asset_total=0; liability_total=0
        for i,a in accs.items():
            amount=b.get(i,0)
            if not amount: continue
            val=round2(-amount if a['category']=='contra_asset' else amount)
            if a['account_type']=='Asset':
                # Contra assets normally have credit balances and reduce assets.
                asset_rows.append([a['name'],val]); asset_total+=val
            elif a['account_type']=='Liability':
                liability_rows.append([a['name'],abs(val)]); liability_total+=abs(val)
        equity=capital+net-drawings
        rows=[['ASSETS',None]]+asset_rows+[['Total Assets',round2(asset_total)],['LIABILITIES',None]]+liability_rows+[['Total Liabilities',round2(liability_total)],['OWNER EQUITY',None],['Capital',round2(capital)],['Add: Net Profit' if net>=0 else 'Less: Net Loss',round2(abs(net))],['Less: Drawings',round2(drawings)],['Total Owner Equity',round2(equity)],['Total Liabilities + Owner Equity',round2(liability_total+equity)]]
        return {'title':title_map[key],'business':biz,'scope':scope_name,'columns':['Particulars','Amount'],'rows':rows,'totals':{'assets':round2(asset_total),'liabilities':round2(liability_total),'equity':round2(equity),'liabilities_equity':round2(liability_total+equity),'balanced':abs(asset_total-liability_total-equity)<0.01}}
    if key=='closing':
        closing_filter=' AND e.branch_id=?' if branch_id is not None else ''
        params=(branch_id,) if branch_id is not None else ()
        sql="SELECT e.*,COALESCE(c.stage,'legacy') stage,COALESCE(c.is_reversed,0) is_reversed FROM entries e LEFT JOIN closing_entries c ON c.entry_id=e.id WHERE e.entry_type='closing'"+closing_filter+" ORDER BY e.id"
        entries=list(conn.execute(sql,params))
        rows=[]
        for e in entries:
            stage=('Reversal' if e['stage']=='reversal' else e['stage'].replace('_',' ').title()) + (' · reversed' if e['is_reversed'] else '')
            for l in conn.execute('SELECT a.code,a.name,l.debit,l.credit FROM entry_lines l JOIN accounts a ON a.id=l.account_id WHERE l.entry_id=? ORDER BY l.id',(e['id'],)):
                rows.append([e['entry_date'],e['reference'],stage,e['description'],l['code']+' · '+l['name'],round2(l['debit']),round2(l['credit'])])
        active=bool(conn.execute("SELECT 1 FROM closing_entries WHERE is_reversed=0 AND stage!='reversal' LIMIT 1").fetchone())
        return {'title':title_map[key],'business':biz,'scope':scope_name,'columns':['Date','Reference','Closing Stage','Particulars','Account','Debit','Credit'],'rows':rows,'totals':{'debit':round2(sum(r[5] for r in rows)),'credit':round2(sum(r[6] for r in rows))},'closed':active}
    raise ValueError('Report is not available.')

def calc_profit(accs,b):
    sales=abs_category(accs,b,'sales')-abs_category(accs,b,'sales_returns')
    cogs=abs_category(accs,b,'opening_stock')+abs_category(accs,b,'purchases')-abs_category(accs,b,'purchase_returns')+abs_category(accs,b,'direct_expense')+abs_category(accs,b,'stock_cogs')-abs_category(accs,b,'closing_stock')
    return round2(sales-cogs+abs_category(accs,b,'other_income')-abs_category(accs,b,'indirect_expense'))

@app.route('/')
def home(): return render_template('index.html')

@app.get('/api/auth/status')
def auth_status():
    token=session.setdefault('csrf_token',secrets.token_urlsafe(32))
    if USE_POSTGRES:
        init_platform_db(); c=connect(schema='public')
        try:
            current=None
            if session.get('user_id') and session.get('tenant_schema'):
                current=c.execute('SELECT id,email,role,display_name,tenant_schema FROM platform_users WHERE id=? AND tenant_schema=? AND is_active=1',(session['user_id'],session['tenant_schema'])).fetchone()
            if session.get('user_id') and not current:
                session.clear(); token=session.setdefault('csrf_token',secrets.token_urlsafe(32))
            return jsonify({'auth_required':AUTH_REQUIRED,'authenticated':(not AUTH_REQUIRED) or bool(current),'needs_setup':False,'can_register':True,'username':current['email'] if current else None,'display_name':current['display_name'] if current else None,'role':current['role'] if current else None,'csrf_token':token})
        finally: c.close()
    c=connect()
    try:
        count=c.execute('SELECT COUNT(*) AS total FROM users').fetchone()['total']; current=None
        if session.get('user_id'): current=c.execute('SELECT id,username,role,display_name FROM users WHERE id=? AND is_active=1',(session['user_id'],)).fetchone()
        if session.get('user_id') and not current: session.clear(); token=session.setdefault('csrf_token',secrets.token_urlsafe(32))
        return jsonify({'auth_required':AUTH_REQUIRED,'authenticated':(not AUTH_REQUIRED) or bool(current),'needs_setup':AUTH_REQUIRED and count==0,'can_register':AUTH_REQUIRED and count==0,'username':current['username'] if current else None,'display_name':current['display_name'] if current else None,'role':current['role'] if current else None,'csrf_token':token})
    finally: c.close()

@app.post('/api/register')
def register_admin():
    if not AUTH_REQUIRED: return err('Enable authentication to register a workspace.',404)
    x=request.get_json(force=True); email=(x.get('email') or '').strip().lower(); password=x.get('password') or ''; name=(x.get('business_name') or '').strip()
    if not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',email): return err('Enter a valid email address.')
    if len(password)<12: return err('Use a password of at least 12 characters.')
    if not name: return err('Business name is required to create your private workspace.')
    country=(x.get('country') or 'Pakistan').strip(); currency=(x.get('base_currency') or 'PKR').strip().upper(); timezone=(x.get('timezone') or ('Asia/Karachi' if country=='Pakistan' else 'UTC')).strip()
    if not re.fullmatch(r'[A-Z]{3}',currency): return err('Currency must be a three-letter ISO code, such as PKR, USD or GBP.')
    hashed=generate_password_hash(password)
    if USE_POSTGRES:
        init_platform_db(); schema='tenant_'+secrets.token_hex(10); public=connect(schema='public')
        try:
            if public.execute('SELECT 1 FROM platform_users WHERE email=?',(email,)).fetchone(): return err('An account already uses this email. Sign in instead.',409)
            init_db(seed_defaults=True,schema=schema)
            tenant=connect(schema=schema)
            try:
                with tenant:
                    tenant.execute('UPDATE business SET name=?,business_type=?,country=?,base_currency=?,timezone=?,location=? WHERE id=1',(name,(x.get('business_type') or 'Business').strip(),country,currency,timezone,(x.get('location') or country).strip()))
                    tenant.execute('UPDATE branches SET name=?,country=?,currency_code=?,timezone=? WHERE code=?',('Head Office',country,currency,timezone,'HO'))
            finally: tenant.close()
            with public:
                user=public.execute('INSERT INTO platform_users(email,password_hash,tenant_schema,role,display_name) VALUES(?,?,?,?,?) RETURNING id',(email,hashed,schema,'owner',(x.get('display_name') or email.split('@')[0]).strip())).fetchone()
        except DBIntegrityError: return err('That email is already registered.',409)
        finally: public.close()
        uid=user['id']; session.clear(); session['user_id']=uid; session['username']=email; session['tenant_schema']=schema; session['role']='owner'
    else:
        c=connect()
        try:
            if c.execute('SELECT 1 FROM users LIMIT 1').fetchone(): return err('This local book already has an account. Sign in instead.',409)
            with c:
                cur=c.execute('INSERT INTO users(username,password_hash,role,display_name,is_active) VALUES(?,?,?,?,1)',(email,hashed,'owner',(x.get('display_name') or email.split('@')[0]).strip())); uid=cur.lastrowid
                c.execute('UPDATE business SET name=?,business_type=?,country=?,base_currency=?,timezone=?,location=? WHERE id=1',(name,(x.get('business_type') or 'Business').strip(),country,currency,timezone,(x.get('location') or country).strip()))
                c.execute('UPDATE branches SET country=?,currency_code=?,timezone=? WHERE code=?',(country,currency,timezone,'HO'))
            session.clear(); session['user_id']=uid; session['username']=email; session['role']='owner'
        except DBIntegrityError: return err('That email is already registered.',409)
        finally: c.close()
    session['csrf_token']=secrets.token_urlsafe(32); session.permanent=True
    return jsonify({'ok':True,'username':email,'csrf_token':session['csrf_token']})

@app.post('/api/login')
def login():
    x=request.get_json(force=True); email=(x.get('email') or x.get('username') or '').strip().lower(); password=x.get('password') or ''
    if USE_POSTGRES:
        c=connect(schema='public')
        try: user=c.execute('SELECT id,email,password_hash,tenant_schema,role FROM platform_users WHERE email=? AND is_active=1',(email,)).fetchone()
        finally: c.close()
        if not user or not check_password_hash(user['password_hash'],password): return err('Email or password is incorrect.',401)
        session.clear(); session['user_id']=user['id']; session['username']=user['email']; session['tenant_schema']=user['tenant_schema']; session['role']=user['role']
    else:
        c=connect()
        try: user=c.execute('SELECT id,username,password_hash,role,display_name FROM users WHERE username=? AND is_active=1',(email,)).fetchone()
        finally: c.close()
        if not user or not check_password_hash(user['password_hash'],password): return err('Email or password is incorrect.',401)
        session.clear(); session['user_id']=user['id']; session['username']=user['username']; session['role']=user['role'] or 'owner'
    session['csrf_token']=secrets.token_urlsafe(32); session.permanent=True
    return jsonify({'ok':True,'username':email,'csrf_token':session['csrf_token']})

@app.post('/api/logout')
def logout():
    session.clear(); return jsonify({'ok':True})

@app.get('/api/branches')
def list_branches():
    c=connect()
    try: return jsonify([dict(r) for r in c.execute('SELECT * FROM branches WHERE is_active=1 ORDER BY id')])
    finally: c.close()

@app.post('/api/branches')
def create_branch():
    if AUTH_REQUIRED and session.get('role') not in ('owner','accountant'): return err('Only an owner or accountant can add a branch.',403)
    x=request.get_json(force=True); name=(x.get('name') or '').strip(); code=(x.get('code') or '').strip().upper(); country=(x.get('country') or '').strip(); currency=(x.get('currency_code') or '').strip().upper(); timezone=(x.get('timezone') or 'UTC').strip()
    if not name or not re.fullmatch(r'[A-Z0-9_-]{2,12}',code): return err('Branch name and unique 2–12 character code are required.')
    if not country or not re.fullmatch(r'[A-Z]{3}',currency): return err('Enter the country and a three-letter currency code.')
    c=connect()
    try:
        cur=c.execute('INSERT INTO branches(code,name,country,currency_code,timezone) VALUES(?,?,?,?,?)'+(' RETURNING id' if USE_POSTGRES else ''),(code,name,country,currency,timezone)); branch_id=cur.fetchone()['id'] if USE_POSTGRES else cur.lastrowid; c.commit(); return jsonify({'id':branch_id,'ok':True}),201
    except DBIntegrityError: return err('Branch code already exists.',409)
    finally: c.close()

@app.get('/api/team')
def list_team():
    if AUTH_REQUIRED and session.get('role')!='owner': return err('Only the owner can manage team members.',403)
    if not USE_POSTGRES:
        c=connect()
        try: return jsonify([{'email':r['username'],'role':r['role'],'display_name':r['display_name']} for r in c.execute('SELECT username,role,display_name FROM users WHERE is_active=1 ORDER BY id')])
        finally: c.close()
    c=connect(schema='public')
    try: return jsonify([dict(r) for r in c.execute('SELECT email,role,display_name FROM platform_users WHERE tenant_schema=? AND is_active=1 ORDER BY id',(session.get('tenant_schema'),))])
    finally: c.close()

@app.post('/api/team')
def add_team_member():
    if not AUTH_REQUIRED or session.get('role')!='owner': return err('Only a signed-in workspace owner can add team members.',403)
    x=request.get_json(force=True); email=(x.get('email') or '').strip().lower(); password=x.get('password') or ''; role=x.get('role') or 'accountant'
    if not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',email): return err('Enter a valid email address.')
    if len(password)<12: return err('Use a temporary password of at least 12 characters.')
    if role not in ('accountant','viewer'): return err('Choose accountant or viewer role.')
    if not USE_POSTGRES:
        c=connect()
        try:
            c.execute('INSERT INTO users(username,password_hash,role,display_name,is_active) VALUES(?,?,?,?,1)',(email,generate_password_hash(password),role,email.split('@')[0])); c.commit(); return jsonify({'ok':True}),201
        except DBIntegrityError: return err('That email is already registered in this local book.',409)
        finally: c.close()
    c=connect(schema='public')
    try:
        c.execute('INSERT INTO platform_users(email,password_hash,tenant_schema,role,display_name) VALUES(?,?,?,?,?)',(email,generate_password_hash(password),session['tenant_schema'],role,email.split('@')[0])); c.commit(); return jsonify({'ok':True}),201
    except DBIntegrityError: return err('That email is already registered.',409)
    finally: c.close()

@app.get('/api/fx/suggest')
def suggest_fx():
    source=(request.args.get('from') or '').upper(); target=(request.args.get('to') or '').upper()
    if not re.fullmatch(r'[A-Z]{3}',source) or not re.fullmatch(r'[A-Z]{3}',target): return err('Use three-letter ISO currency codes.')
    if source==target: return jsonify({'rate':1,'date':date.today().isoformat(),'source':'same currency'})
    now=time.time(); cached=FX_CACHE.get(source)
    try:
        if cached and now-cached['cached_at']<3600: data=cached['data']
        else:
            req=urllib.request.Request(f'https://open.er-api.com/v6/latest/{source}',headers={'User-Agent':'Accounting Book/1.0'})
            with urllib.request.urlopen(req,timeout=5) as response: data=json.loads(response.read(200000))
            if data.get('result')!='success': raise ValueError('FX provider returned an unsupported currency.')
            FX_CACHE[source]={'cached_at':now,'data':data}
        rate=float(data['rates'][target])
        if rate<=0: raise ValueError('No positive rate returned.')
        updated=data.get('time_last_update_utc','')
        return jsonify({'rate':rate,'date':updated,'source':'Daily indicative reference; verify/override before posting','attribution':'Rates By Exchange Rate API'})
    except Exception: return err('Suggested rate unavailable for this currency. Enter an approved rate manually; no entry was posted.',503)

@app.get('/api/bootstrap')
def bootstrap():
    conn=connect(); accs=[dict(r) for r in conn.execute('SELECT * FROM accounts ORDER BY code')]; biz=get_business(conn)
    entries=list(conn.execute('SELECT * FROM entries ORDER BY entry_date DESC,id DESC'))
    allacc,b=balances(conn,['transaction','opening','adjustment']); p=calc_profit(allacc,b)
    inc=abs_category(allacc,b,'sales')-abs_category(allacc,b,'sales_returns')+abs_category(allacc,b,'other_income')
    exp=abs_category(allacc,b,'purchases')-abs_category(allacc,b,'purchase_returns')+abs_category(allacc,b,'opening_stock')+abs_category(allacc,b,'stock_cogs')+abs_category(allacc,b,'direct_expense')+abs_category(allacc,b,'indirect_expense')
    asset=sum(round2(-b[i] if a['category']=='contra_asset' else b[i]) for i,a in allacc.items() if a['account_type']=='Asset')
    liability=sum(abs(round2(b[i])) for i,a in allacc.items() if a['account_type']=='Liability')
    cash=sum(round2(b[i]) for i,a in allacc.items() if a['category']=='cash')
    month=[]
    for m in range(1,4):
        start=f'{biz["period_start"][:4]}-{m:02d}-01'; end=f'{biz["period_start"][:4]}-{m:02d}-31'
        _,mb=balances(conn,['transaction','opening','adjustment'],start,end)
        month.append({'month':date.fromisoformat(start).strftime('%b'),'income':round2(abs_category(allacc,mb,'sales')-abs_category(allacc,mb,'sales_returns')+abs_category(allacc,mb,'other_income')),'expenses':round2(abs_category(allacc,mb,'purchases')-abs_category(allacc,mb,'purchase_returns')+abs_category(allacc,mb,'opening_stock')+abs_category(allacc,mb,'stock_cogs')+abs_category(allacc,mb,'direct_expense')+abs_category(allacc,mb,'indirect_expense'))})
    branches=[dict(r) for r in conn.execute('SELECT * FROM branches WHERE is_active=1 ORDER BY id')]
    conn.close()
    return jsonify({'business':biz,'branches':branches,'role':session.get('role','owner'),'accounts':accs,'entry_count':len(entries),'transaction_count':sum(1 for e in entries if e['entry_type'] in ('transaction','opening')),'income':round2(inc),'expenses':round2(exp),'gross_profit':round2(abs_category(allacc,b,'sales')-abs_category(allacc,b,'sales_returns')-(abs_category(allacc,b,'opening_stock')+abs_category(allacc,b,'purchases')-abs_category(allacc,b,'purchase_returns')+abs_category(allacc,b,'direct_expense')+abs_category(allacc,b,'stock_cogs')-abs_category(allacc,b,'closing_stock'))),'net_profit':p,'assets':round2(asset),'liabilities':round2(liability),'cash':round2(cash),'monthly':month,'closing_posted':bool(conn_closed()),'database_mode':'Neon PostgreSQL' if USE_POSTGRES else 'Local SQLite'})

def conn_closed():
    c=connect(); v=c.execute("SELECT EXISTS(SELECT 1 FROM closing_entries WHERE is_reversed=0 AND stage!='reversal') AS is_closed").fetchone()['is_closed']; c.close(); return bool(v)

@app.put('/api/business')
def save_business():
    x=request.get_json(force=True); fields=['business_type','name','contact','location','period_start','period_end']
    if not (x.get('name') or '').strip(): return err('Business name is required.')
    country=(x.get('country') or 'Pakistan').strip(); currency=(x.get('base_currency') or 'PKR').strip().upper(); timezone=(x.get('timezone') or 'UTC').strip()
    if not country or not re.fullmatch(r'[A-Z]{3}',currency): return err('Enter a country and a three-letter base currency code.')
    try:
        s=date.fromisoformat(x.get('period_start','')); e=date.fromisoformat(x.get('period_end',''))
        if e<s: raise ValueError()
    except Exception: return err('Enter a valid accounting period; end date must not precede start date.')
    c=connect()
    try:
        active=period(c); biz=get_business(c)
        closed=c.execute("SELECT 1 FROM closing_entries WHERE is_reversed=0 AND stage!='reversal' LIMIT 1").fetchone()
        if closed and (active['period_start']!=s.isoformat() or active['period_end']!=e.isoformat()): return err('Period is closed. Reopen it before changing period dates; no entries changed.')
        if currency!=biz.get('base_currency','PKR') and c.execute('SELECT 1 FROM entries LIMIT 1').fetchone(): return err('Base currency cannot change after transactions exist; this protects historical conversion values.')
        c.execute('UPDATE business SET business_type=?,name=?,contact=?,location=?,country=?,base_currency=?,timezone=?,period_start=?,period_end=?,allow_outside_period=? WHERE id=1',(x.get('business_type','').strip(),x['name'].strip(),x.get('contact','').strip(),x.get('location','').strip(),country,currency,timezone,s.isoformat(),e.isoformat(),1 if x.get('allow_outside_period') else 0))
        if not c.execute('SELECT 1 FROM entries LIMIT 1').fetchone(): c.execute('UPDATE branches SET country=?,currency_code=?,timezone=? WHERE code=?',(country,currency,timezone,'HO'))
        if active['period_start']!=s.isoformat() or active['period_end']!=e.isoformat():
            c.execute('UPDATE accounting_periods SET is_active=0 WHERE is_active=1'); c.execute('INSERT INTO accounting_periods(start_date,end_date,is_active) VALUES(?,?,1)',(s.isoformat(),e.isoformat()))
        c.commit(); return jsonify({'ok':True})
    finally: c.close()

@app.get('/api/accounts')
def accounts():
    c=connect(); rows=[dict(r) for r in c.execute('SELECT * FROM accounts ORDER BY code')]; c.close(); return jsonify(rows)
@app.post('/api/accounts')
def create_account():
    x=request.get_json(force=True); typ=x.get('account_type'); normal=x.get('normal_balance') or ('debit' if typ in ('Asset','Expense','Drawings') else 'credit')
    if not x.get('code') or not x.get('name') or typ not in ('Asset','Liability','Equity','Revenue','Expense','Drawings') or normal not in ('debit','credit'): return err('Code, name, valid account type and normal balance are required.')
    c=connect()
    try:
        cur=c.execute('INSERT INTO accounts(code,name,account_type,category,normal_balance,is_temporary) VALUES(?,?,?,?,?,?)'+(' RETURNING id' if USE_POSTGRES else ''),(x['code'].strip(),x['name'].strip(),typ,x.get('category','other'),normal,1 if x.get('is_temporary') else 0)); new_id=cur.fetchone()['id'] if USE_POSTGRES else cur.lastrowid; c.commit(); return jsonify({'id':new_id})
    except DBIntegrityError: return err('Account code already exists.')
    finally: c.close()
@app.delete('/api/accounts/<int:aid>')
def remove_account(aid):
    c=connect()
    if c.execute('SELECT 1 FROM entry_lines WHERE account_id=?',(aid,)).fetchone(): c.close(); return err('This account has posted activity and cannot be deleted. Mark it inactive instead.')
    c.execute('UPDATE accounts SET is_active=0 WHERE id=?',(aid,)); c.commit(); c.close(); return jsonify({'ok':True})

def stock_balance(conn,item_id,branch_id):
    qty=Decimal('0'); value=Decimal('0')
    rows=conn.execute('SELECT qty_in,qty_out,unit_cost FROM stock_movements WHERE item_id=? AND branch_id=? ORDER BY movement_date,id',(item_id,branch_id))
    for r in rows:
        incoming=Decimal(str(r['qty_in'] or 0)); outgoing=Decimal(str(r['qty_out'] or 0)); cost=Decimal(str(r['unit_cost'] or 0))
        if incoming:
            qty+=incoming; value+=(incoming*cost).quantize(Decimal('0.01'))
        if outgoing:
            qty-=outgoing; value-=(outgoing*cost).quantize(Decimal('0.01'))
    if qty < Decimal('0.00005'):
        return Decimal('0'),Decimal('0'),Decimal('0')
    avg=(value/qty).quantize(Decimal('0.000001')) if qty else Decimal('0')
    return qty,value,avg

def stock_payload(conn,payload):
    movement=payload.get('stock') or {}
    mode=(movement.get('type') or '').strip().lower()
    if mode not in ('purchase','sale'): raise ValueError('Choose a stock purchase or stock sale.')
    try: item_id=int(movement.get('item_id')); branch_id=int(payload.get('branch_id') or 1)
    except (TypeError,ValueError): raise ValueError('Choose a valid stock item and branch.')
    item=conn.execute('SELECT * FROM stock_items WHERE id=? AND is_active=1',(item_id,)).fetchone()
    branch=conn.execute('SELECT * FROM branches WHERE id=? AND is_active=1',(branch_id,)).fetchone()
    if not item or not branch: raise ValueError('The selected stock item or branch is inactive or missing.')
    try:
        qty=Decimal(str(movement.get('quantity'))).quantize(Decimal('0.0001'))
        unit_price=Decimal(str(movement.get('unit_price'))).quantize(Decimal('0.000001'))
        counter_id=int(movement.get('counter_account_id'))
    except (InvalidOperation,TypeError,ValueError): raise ValueError('Enter a positive quantity, unit price, and valid cash/receivable/payable account.')
    if not qty.is_finite() or qty<=0 or not unit_price.is_finite() or unit_price<=0: raise ValueError('Quantity and unit price must both be positive.')
    counter=conn.execute('SELECT * FROM accounts WHERE id=? AND is_active=1',(counter_id,)).fetchone()
    if not counter: raise ValueError('Choose an active cash, receivable, or payable account.')
    if mode=='purchase' and counter['account_type'] not in ('Asset','Liability','Equity'):
        raise ValueError('Stock purchases must be paid from an asset account, recorded to a liability, or entered against equity for an opening stock contribution.')
    if mode=='sale' and counter['account_type']!='Asset':
        raise ValueError('Stock sales must be received to an asset account such as cash, bank, or receivables.')
    ds=(payload.get('date') or '').strip(); validate_date(conn,ds)
    latest=conn.execute('SELECT movement_date FROM stock_movements WHERE item_id=? AND branch_id=? ORDER BY movement_date DESC,id DESC LIMIT 1',(item_id,branch_id)).fetchone()
    if latest and ds < latest['movement_date']:
        raise ValueError(f"Stock entries must be chronological for this item and branch. Latest movement is {latest['movement_date']}; reverse later movements before backdating.")
    total=(qty*unit_price).quantize(Decimal('0.01'))
    if total<=0: raise ValueError('The extended transaction amount must be at least 0.01.')
    if mode=='purchase':
        lines=[{'account_id':item['inventory_account_id'],'debit':float(total),'credit':0,'memo':f"Stock purchase · {item['sku']} · {qty} {item['unit']}"}, {'account_id':counter_id,'debit':0,'credit':float(total),'memo':'Purchase payment / payable'}]
        movement_row={'item_id':item_id,'branch_id':branch_id,'date':ds,'type':'purchase','qty_in':qty,'qty_out':Decimal('0'),'unit_cost':unit_price}
    else:
        on_hand,_,avg=stock_balance(conn,item_id,branch_id)
        if qty > on_hand:
            raise ValueError(f'Insufficient stock at this branch. Available {on_hand} {item["unit"]}; requested {qty}.')
        cost=(qty*avg).quantize(Decimal('0.01'))
        if cost<=0: raise ValueError('Stock has no positive weighted-average cost; record a valid purchase before sale.')
        lines=[{'account_id':counter_id,'debit':float(total),'credit':0,'memo':'Sale proceeds / receivable'}, {'account_id':item['sales_account_id'],'debit':0,'credit':float(total),'memo':f"Stock sale · {item['sku']} · {qty} {item['unit']}"}, {'account_id':item['cogs_account_id'],'debit':float(cost),'credit':0,'memo':f'Weighted-average COGS · {qty} {item["unit"]}'}, {'account_id':item['inventory_account_id'],'debit':0,'credit':float(cost),'memo':f'Inventory issue · {item["sku"]}'}]
        movement_row={'item_id':item_id,'branch_id':branch_id,'date':ds,'type':'sale','qty_in':Decimal('0'),'qty_out':qty,'unit_cost':avg}
    prepared=dict(payload);prepared['lines']=lines;prepared.pop('stock',None)
    return prepared,movement_row

@app.get('/api/stock')
def stock_summary():
    c=connect()
    try:
        items=[dict(r) for r in c.execute('SELECT s.*,ia.code inventory_code,ia.name inventory_account,sa.code sales_code,sa.name sales_account,ca.code cogs_code,ca.name cogs_account FROM stock_items s JOIN accounts ia ON ia.id=s.inventory_account_id JOIN accounts sa ON sa.id=s.sales_account_id JOIN accounts ca ON ca.id=s.cogs_account_id ORDER BY s.sku')]
        branches=[dict(r) for r in c.execute('SELECT * FROM branches WHERE is_active=1 ORDER BY id')]
        balances=[]
        for item in items:
            for branch in branches:
                qty,value,avg=stock_balance(c,item['id'],branch['id'])
                balances.append({'item_id':item['id'],'sku':item['sku'],'item_name':item['name'],'unit':item['unit'],'branch_id':branch['id'],'branch_code':branch['code'],'branch_name':branch['name'],'currency_code':branch['currency_code'],'quantity':float(qty),'stock_value':round2(value),'weighted_average_cost':float(avg)})
        movements=[dict(r) for r in c.execute('SELECT m.*,s.sku,s.name item_name,s.unit,b.code branch_code,e.reference,e.description FROM stock_movements m JOIN stock_items s ON s.id=m.item_id JOIN branches b ON b.id=m.branch_id JOIN entries e ON e.id=m.entry_id ORDER BY m.movement_date DESC,m.id DESC LIMIT 100')]
        return jsonify({'items':items,'branches':branches,'balances':balances,'movements':movements})
    finally: c.close()

@app.post('/api/stock/items')
def create_stock_item():
    x=request.get_json(force=True);sku=(x.get('sku') or '').strip().upper();name=(x.get('name') or '').strip();unit=(x.get('unit') or 'unit').strip()
    if not re.fullmatch(r'[A-Z0-9][A-Z0-9._/-]{1,23}',sku): return err('SKU must be 2–24 letters, digits, dots, slashes, or dashes.')
    if not name or not unit: return err('Item name and unit are required.')
    try: inv=int(x.get('inventory_account_id'));sales=int(x.get('sales_account_id'));cogs=int(x.get('cogs_account_id'))
    except (TypeError,ValueError): return err('Choose inventory, sales, and stock COGS accounts.')
    c=connect()
    try:
        chosen={r['id']:dict(r) for r in c.execute('SELECT * FROM accounts WHERE id IN (?,?,?) AND is_active=1',(inv,sales,cogs))}
        if len(chosen)!=3 or chosen[inv]['account_type']!='Asset' or chosen[inv]['category']!='inventory' or chosen[sales]['account_type']!='Revenue' or chosen[sales]['category']!='sales' or chosen[cogs]['account_type']!='Expense' or chosen[cogs]['category'] not in ('stock_cogs','direct_expense'): return err('For correct automatic reports, map inventory to an Asset / inventory account, sales to a Revenue / sales account, and COGS to a stock_cogs or direct_expense account.')
        cur=c.execute('INSERT INTO stock_items(sku,name,unit,inventory_account_id,sales_account_id,cogs_account_id) VALUES(?,?,?,?,?,?)'+(' RETURNING id' if USE_POSTGRES else ''),(sku,name,unit,inv,sales,cogs));new_id=cur.fetchone()['id'] if USE_POSTGRES else cur.lastrowid;c.commit();return jsonify({'id':new_id}),201
    except DBIntegrityError: return err('That stock SKU already exists.',409)
    finally: c.close()

@app.post('/api/entries/<int:eid>/reverse')
def reverse_entry(eid):
    c=connect()
    try:
        if c.execute("SELECT 1 FROM closing_entries WHERE is_reversed=0 AND stage!='reversal' LIMIT 1").fetchone(): return err('This period is closed. Reopen it before reversing source transactions.')
        source=c.execute("SELECT * FROM entries WHERE id=? AND entry_type IN ('transaction','opening')",(eid,)).fetchone()
        if not source: return err('Only source transactions and opening entries can be reversed.')
        if c.execute('SELECT 1 FROM transaction_reversals WHERE original_entry_id=?',(eid,)).fetchone(): return err('This transaction has already been reversed.',409)
        stock=c.execute('SELECT * FROM stock_movements WHERE entry_id=?',(eid,)).fetchone()
        if stock and c.execute('SELECT 1 FROM stock_movements WHERE item_id=? AND branch_id=? AND id>? LIMIT 1',(stock['item_id'],stock['branch_id'],stock['id'])).fetchone():
            return err('Reverse later stock movements for this item and branch first; this protects weighted-average valuation.')
        lines=[dict(r) for r in c.execute('SELECT * FROM entry_lines WHERE entry_id=? ORDER BY id',(eid,))]
        payload={'date':source['entry_date'],'reference':f"REV-{source['reference']}",'description':f"Reversal of {source['reference']} · {source['description']}",'branch_id':source['branch_id'],'currency_code':source['currency_code'],'exchange_rate':float(source['exchange_rate'] or 1),'lines':[{'account_id':r['account_id'],'debit':float(r['original_credit'] or r['credit']),'credit':float(r['original_debit'] or r['debit']),'memo':f"Reversal · {r['memo']}"} for r in lines]}
        with c:
            reversal_id,ref=post_entry(c,payload,'transaction')
            c.execute('INSERT INTO transaction_reversals(original_entry_id,reversal_entry_id) VALUES(?,?)',(eid,reversal_id))
            if stock:
                c.execute('INSERT INTO stock_movements(entry_id,item_id,branch_id,movement_date,movement_type,qty_in,qty_out,unit_cost) VALUES(?,?,?,?,?,?,?,?)',(reversal_id,stock['item_id'],stock['branch_id'],source['entry_date'],'reversal',stock['qty_out'],stock['qty_in'],stock['unit_cost']))
        return jsonify({'ok':True,'reversal_id':reversal_id,'reference':ref}),201
    except ValueError as e: return err(str(e))
    except DBIntegrityError: return err('Reversal reference already exists or accounting validation failed.',409)
    finally: c.close()

@app.get('/api/entries')
def entries_api():
    c=connect(); rows=get_entries(c)
    start=request.args.get('start'); end=request.args.get('end'); q=(request.args.get('q') or '').lower()
    filtered=[r for r in rows if (not start or r['entry_date']>=start) and (not end or r['entry_date']<=end) and (not q or q in r['description'].lower() or q in r['reference'].lower())]
    grouped={}
    for r in filtered:
        e=grouped.setdefault(r['id'],{'id':r['id'],'reference':r['reference'],'date':r['entry_date'],'description':r['description'],'entry_type':r['entry_type'],'branch_id':r.get('branch_id',1),'branch_code':r.get('branch_code') or 'HO','branch_name':r.get('branch_name') or 'Head Office','currency_code':r.get('currency_code') or 'PKR','exchange_rate':float(r.get('exchange_rate') or 1),'lines':[]})
        e['lines'].append({'account_id':r['account_id'],'account_name':r['account_name'],'debit':round2(r.get('original_debit') or r['debit']),'credit':round2(r.get('original_credit') or r['credit']),'memo':r['memo']})
    reversals=list(c.execute('SELECT original_entry_id,reversal_entry_id FROM transaction_reversals'))
    reversed_sources={r['original_entry_id']:r['reversal_entry_id'] for r in reversals}; reverse_sources={r['reversal_entry_id']:r['original_entry_id'] for r in reversals}
    stockrows={r['entry_id']:dict(r) for r in c.execute('SELECT m.entry_id,m.item_id,m.movement_type,m.qty_in,m.qty_out,m.unit_cost,s.sku,s.name item_name,s.unit FROM stock_movements m JOIN stock_items s ON s.id=m.item_id')}
    for eid,e in grouped.items():
        e['reversed']=eid in reversed_sources;e['reversal_entry_id']=reversed_sources.get(eid);e['reversal_of']=reverse_sources.get(eid)
        if eid in stockrows: e['stock']=stockrows[eid]
    c.close()
    return jsonify(list(grouped.values()))
@app.post('/api/entries')
def add_entry():
    c=connect()
    try:
        payload=request.get_json(force=True); entry_type=payload.get('entry_type','transaction')
        if entry_type not in ('transaction','opening'): raise ValueError('Entry type must be transaction or opening balance.')
        movement=None
        if payload.get('stock'):
            if entry_type!='transaction': raise ValueError('Stock purchases and sales cannot be opening balances.')
            payload,movement=stock_payload(c,payload)
        with c:
            eid,ref=post_entry(c,payload,entry_type=entry_type)
            if movement:
                c.execute('INSERT INTO stock_movements(entry_id,item_id,branch_id,movement_date,movement_type,qty_in,qty_out,unit_cost) VALUES(?,?,?,?,?,?,?,?)',(eid,movement['item_id'],movement['branch_id'],movement['date'],movement['type'],float(movement['qty_in']),float(movement['qty_out']),float(movement['unit_cost'])))
        return jsonify({'id':eid,'reference':ref}),201
    except ValueError as e: return err(str(e))
    except DBIntegrityError as e: return err('Reference already exists or entry violates database rules.')
    finally: c.close()
@app.put('/api/entries/<int:eid>')
def edit_entry(eid):
    c=connect()
    try:
        if not c.execute("SELECT id FROM entries WHERE id=? AND entry_type IN ('transaction','opening')",(eid,)).fetchone(): return err('Only transaction or opening entries can be edited.')
        if c.execute('SELECT 1 FROM stock_movements WHERE entry_id=?',(eid,)).fetchone(): return err('Stock transactions cannot be edited because this would invalidate weighted-average costing. Reverse it and re-enter the correct transaction.')
        if c.execute('SELECT 1 FROM transaction_reversals WHERE original_entry_id=? OR reversal_entry_id=?',(eid,eid)).fetchone(): return err('Reversed transactions and reversal entries are retained as an audit trail and cannot be edited.')
        with c: post_entry(c,request.get_json(force=True),existing_id=eid)
        return jsonify({'ok':True})
    except ValueError as e: return err(str(e))
    except DBIntegrityError: return err('Reference already exists.')
    finally: c.close()
@app.delete('/api/entries/<int:eid>')
def delete_entry(eid):
    return err('Posted transactions are never permanently deleted. Use the reverse action to preserve an auditable, balanced correction.',405)

@app.post('/api/import')
def import_csv():
    x=request.get_json(force=True); content=x.get('csv','')
    if not content.strip(): return err('Choose a CSV file with the required accounting columns.')
    c=connect(); inserted=0; problems=[]
    try:
        reader=csv.DictReader(StringIO(content)); required={'date','description','account_code','debit','credit','reference'}
        if not reader.fieldnames or not required.issubset({f.strip().lower() for f in reader.fieldnames}): return err('CSV headers required: date, description, account_code, debit, credit, reference.')
        data={}; invalid_refs=set()
        for n,row in enumerate(reader,2):
            r={k.strip().lower(): (v or '').strip() for k,v in row.items() if k}
            ref=r.get('reference')
            if not ref: problems.append(f'Row {n}: reference is required.'); continue
            if ref not in data: data[ref]={'date':r.get('date'),'description':r.get('description'),'reference':ref,'lines':[]}
            elif data[ref]['date']!=r.get('date') or data[ref]['description']!=r.get('description'):
                invalid_refs.add(ref); problems.append(f'Row {n}: reference {ref} has inconsistent dates or descriptions; the whole entry was skipped.')
            account=c.execute('SELECT id FROM accounts WHERE code=? AND is_active=1',(r.get('account_code'),)).fetchone()
            if not account: problems.append(f'Row {n}: account code {r.get("account_code")} not found.'); continue
            data[ref]['lines'].append({'account_id':account['id'],'debit':r.get('debit') or '0','credit':r.get('credit') or '0','memo':''})
        for ref,payload in data.items():
            if ref in invalid_refs: continue
            if c.execute('SELECT 1 FROM entries WHERE reference=?',(ref,)).fetchone(): problems.append(f'{ref}: duplicate reference; skipped.'); continue
            c.execute('SAVEPOINT import_entry')
            try:
                post_entry(c,payload,'transaction')
                c.execute('RELEASE import_entry'); inserted+=1
            except (ValueError,*DBIntegrityError) as e:
                c.execute('ROLLBACK TO import_entry'); c.execute('RELEASE import_entry')
                problems.append(f'{ref}: {e}')
        c.commit()
        return jsonify({'inserted':inserted,'errors':problems})
    finally: c.close()

@app.get('/api/report/<key>')
def report(key):
    c=connect()
    try:
        raw=request.args.get('branch_id'); branch_id=int(raw) if raw else None
        data=report_data(c,key,branch_id); return jsonify(data)
    except ValueError as e: return err(str(e),404)
    finally: c.close()
@app.get('/api/report/<key>/pdf')
def report_pdf(key):
    c=connect()
    try:
        raw=request.args.get('branch_id'); branch_id=int(raw) if raw else None
        data=report_data(c,key,branch_id)
    except ValueError as e: c.close(); return err(str(e),404)
    c.close(); buf=BytesIO(); doc=SimpleDocTemplate(buf,pagesize=landscape(letter),rightMargin=32,leftMargin=32,topMargin=30,bottomMargin=30)
    styles=getSampleStyleSheet(); story=[Paragraph(data['business']['name'] or 'Accounting Book',styles['Title']),Paragraph(data['title'],styles['Heading2']),Paragraph(f"Accounting period: {data['business']['period_start']} to {data['business']['period_end']} · {data.get('scope','All branches')} · {data['business'].get('base_currency','PKR')} · Generated {date.today().isoformat()}",styles['Normal']),Spacer(1,12)]
    grid=[data['columns']]+[[str(v) if v is not None else '' for v in row] for row in data['rows']]
    if len(data['columns'])>0:
        t=Table(grid,repeatRows=1,hAlign='LEFT'); t.setStyle(TableStyle([('BACKGROUND',(0,0),(-1,0),colors.HexColor('#10223d')),('TEXTCOLOR',(0,0),(-1,0),colors.white),('FONTNAME',(0,0),(-1,0),'Helvetica-Bold'),('GRID',(0,0),(-1,-1),.35,colors.HexColor('#d4dce6')),('ROWBACKGROUNDS',(0,1),(-1,-1),[colors.white,colors.HexColor('#f3f6fa')]),('ALIGN',(1,1),(-1,-1),'RIGHT'),('FONTSIZE',(0,0),(-1,-1),8),('BOTTOMPADDING',(0,0),(-1,-1),6),('TOPPADDING',(0,0),(-1,-1),6)])); story.append(t)
    if data.get('totals'): story.extend([Spacer(1,8),Paragraph('Totals: '+ ' · '.join(f'{k.replace("_"," ").title()}: {v}' for k,v in data['totals'].items()),styles['Heading3'])])
    doc.build(story); buf.seek(0); return send_file(buf,mimetype='application/pdf',as_attachment=True,download_name=f'{key}.pdf')

ADJ_TYPES=['Closing Stock','Outstanding Expenses','Outstanding Income','Prepaid Expenses','Income Received in Advance','Depreciation','Bad Debts','Provision for Doubtful Debts','Interest on Capital','Interest on Drawings']
@app.get('/api/adjustments')
def adjustments():
    c=connect(); rows=[]
    for r in c.execute('SELECT e.id,e.reference,e.entry_date,e.description,a.adjustment_type,a.notes FROM entries e JOIN adjustments a ON a.entry_id=e.id ORDER BY e.entry_date,e.id'):
        lines=[dict(x) for x in c.execute('SELECT a.name account_name,a.code,l.debit,l.credit FROM entry_lines l JOIN accounts a ON a.id=l.account_id WHERE l.entry_id=?',(r['id'],))]
        rows.append({**dict(r),'lines':lines})
    c.close(); return jsonify({'types':ADJ_TYPES,'rows':rows})
@app.post('/api/adjustments')
def add_adjustment():
    x=request.get_json(force=True); typ=x.get('adjustment_type')
    if typ not in ADJ_TYPES: return err('Choose one of the supported adjustment types.')
    c=connect()
    try:
        with c:
            eid,ref=post_entry(c,{'date':x.get('date'),'description':x.get('description') or typ,'reference':x.get('reference'),'lines':x.get('lines')},'adjustment')
            c.execute('INSERT INTO adjustments(entry_id,adjustment_type,notes) VALUES(?,?,?)',(eid,typ,(x.get('notes') or '').strip()))
        return jsonify({'id':eid,'reference':ref}),201
    except ValueError as e: return err(str(e))
    except DBIntegrityError: return err('Adjustment reference already exists.')
    finally: c.close()

@app.get('/api/dashboard')
def dashboard(): return bootstrap()
@app.post('/api/close')
def close_period():
    """Post a staged, auditable closing cycle. Every stage is its own balanced journal."""
    c=connect()
    try:
        if c.execute("SELECT 1 FROM closing_entries WHERE is_reversed=0 AND stage!='reversal' LIMIT 1").fetchone():
            return err('Closing entries are already posted for this period. Reopen with a reversing journal before closing again.')
        accs,source_bal=balances(c,['transaction','opening','adjustment'])
        ids_by_category={}
        for aid,a in accs.items(): ids_by_category.setdefault(a['category'],[]).append(aid)
        def one_category(category):
            matches=ids_by_category.get(category,[])
            if not matches: raise ValueError(f'Required account category is missing: {category}.')
            return matches[0]
        trading_id=one_category('trading_summary'); pnl_id=one_category('profit_loss_summary')
        income_id=one_category('income_summary'); capital_id=one_category('capital')
        p=period(c); closing_date=p['period_end']; posted=[]
        trading_categories={'sales','sales_returns','purchases','purchase_returns','opening_stock','stock_cogs','direct_expense','closing_stock_offset'}

        def transfer_lines(source_id,target_id,balance,source_normal):
            """Clear a normal-side signed balance from source into target."""
            if abs(balance)<0.005: return []
            amount=round2(abs(balance))
            source_debit=(source_normal=='credit' and balance>0) or (source_normal=='debit' and balance<0)
            if source_debit:
                return [{'account_id':source_id,'debit':amount,'credit':0},{'account_id':target_id,'debit':0,'credit':amount}]
            return [{'account_id':source_id,'debit':0,'credit':amount},{'account_id':target_id,'debit':amount,'credit':0}]

        def post_stage(stage,description,lines):
            if not lines: return None
            reference=f'CLOSE-{closing_date}-{stage[:3].upper()}-{os.urandom(2).hex().upper()}'
            eid,ref=post_entry(c,{'date':closing_date,'description':description,'reference':reference,'lines':lines},'closing')
            c.execute('INSERT INTO closing_entries(entry_id,closing_date,stage,is_reversed) VALUES(?,?,?,0)',(eid,closing_date,stage))
            posted.append({'id':eid,'reference':ref,'stage':stage})
            return eid

        # 1. Close Trading Account components: sales/returns, inventory purchases, opening stock,
        # direct expenses, and the closing-stock adjustment offset.
        trading_lines=[]
        for aid,a in accs.items():
            if a['account_type'] not in ('Revenue','Expense') or a['category'] not in trading_categories: continue
            trading_lines.extend(transfer_lines(aid,trading_id,source_bal.get(aid,0),a['normal_balance']))
        post_stage('trading_accounts','Close Trading Account revenue and expense accounts',trading_lines)

        # 2. Transfer gross profit/loss from Trading Account into Profit and Loss Account.
        running_accs,running_bal=balances(c,['transaction','opening','adjustment','closing'])
        trading_balance=running_bal[trading_id]
        trading_result=round2(trading_balance)
        post_stage('trading_result','Transfer Trading Account gross result to Profit and Loss Account',
                   transfer_lines(trading_id,pnl_id,trading_balance,running_accs[trading_id]['normal_balance']))

        # 3. Close all remaining temporary revenue/expense accounts (other income and indirect expenses)
        # into Profit and Loss. This also closes any correctly mapped custom temporary P&L account.
        pnl_lines=[]
        for aid,a in accs.items():
            if a['account_type'] not in ('Revenue','Expense') or a['category'] in trading_categories: continue
            pnl_lines.extend(transfer_lines(aid,pnl_id,source_bal.get(aid,0),a['normal_balance']))
        post_stage('profit_loss_accounts','Close Profit and Loss revenue and expense accounts',pnl_lines)

        # 4. P&L net result is closed into Income Summary.
        running_accs,running_bal=balances(c,['transaction','opening','adjustment','closing'])
        pnl_balance=round2(running_bal[pnl_id])
        expected=calc_profit(accs,source_bal)
        if abs(pnl_balance-expected)>0.01:
            c.rollback()
            return err(f'Closing stopped: staged Profit and Loss result ({pnl_balance:.2f}) does not agree with the calculated statement result ({expected:.2f}). Check account statement mappings and closing-stock adjustment entries.')
        post_stage('income_summary','Close Profit and Loss Account into Income Summary',
                   transfer_lines(pnl_id,income_id,pnl_balance,running_accs[pnl_id]['normal_balance']))

        # 5. Transfer net profit/loss from Income Summary to Owner Capital.
        running_accs,running_bal=balances(c,['transaction','opening','adjustment','closing'])
        net_result=round2(running_bal[income_id])
        post_stage('capital_transfer','Transfer net profit or loss to Owner Capital',
                   transfer_lines(income_id,capital_id,net_result,running_accs[income_id]['normal_balance']))

        # 6. Close Drawings directly to Capital, leaving all permanent accounts open.
        drawings_lines=[]
        for aid,a in accs.items():
            if a['account_type']=='Drawings' or a['category']=='drawings':
                drawings_lines.extend(transfer_lines(aid,capital_id,source_bal.get(aid,0),a['normal_balance']))
        post_stage('drawings','Close Drawings into Owner Capital',drawings_lines)

        if not posted:
            c.rollback(); return err('No temporary account balances are available to close.')
        c.commit()
        return jsonify({'posted':posted,'net_profit':net_result,'gross_profit':trading_result,'closing_date':closing_date,'balanced':True})
    except (ValueError,*DBIntegrityError,StopIteration) as e:
        c.rollback(); return err(str(e) or 'Could not create closing entries.')
    finally: c.close()

@app.post('/api/reset-closing')
def reset_closing():
    """Reopen by reversing each active closing journal; originals remain permanently auditable."""
    c=connect()
    try:
        active=list(c.execute("SELECT e.*,ce.stage,ce.closing_date FROM entries e JOIN closing_entries ce ON ce.entry_id=e.id WHERE e.entry_type='closing' AND ce.is_reversed=0 AND ce.stage!='reversal' ORDER BY e.id"))
        if not active: return err('There are no active closing entries to reverse.')
        reversed_count=0
        with c:
            for entry in active:
                source_lines=list(c.execute('SELECT account_id,debit,credit,memo FROM entry_lines WHERE entry_id=? ORDER BY id',(entry['id'],)))
                reversed_lines=[{'account_id':line['account_id'],'debit':round2(line['credit']),'credit':round2(line['debit']),'memo':'Reversal: '+(line['memo'] or '')} for line in source_lines]
                ref=f"REV-{entry['reference']}-{os.urandom(2).hex().upper()}"
                reverse_id,_=post_entry(c,{'date':entry['closing_date'],'description':f'Reversal of {entry["reference"]}: {entry["description"]}','reference':ref,'lines':reversed_lines},'closing')
                c.execute("INSERT INTO closing_entries(entry_id,closing_date,stage,is_reversed) VALUES(?,?,'reversal',0)",(reverse_id,entry['closing_date']))
                c.execute('UPDATE closing_entries SET is_reversed=1 WHERE entry_id=?',(entry['id'],))
                reversed_count+=1
        return jsonify({'ok':True,'reversed_entries':reversed_count,'preserved_originals':True})
    except (ValueError,*DBIntegrityError) as e:
        c.rollback(); return err(str(e))
    finally: c.close()

@app.get('/api/health')
def health(): return jsonify({'status':'ok'})

if __name__=='__main__':
    if USE_POSTGRES: init_platform_db()
    else: init_db()
    app.run(host='0.0.0.0',port=int(os.environ.get('PORT',5000)),debug=False)
