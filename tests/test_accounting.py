import os, sys, tempfile, unittest, sqlite3
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import app as accounting

class AccountingCycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        accounting.DB_PATH=os.path.join(self.tmp.name,'test.sqlite3')
        accounting.init_db()
        self.client=accounting.app.test_client()
        self.accounts={r['code']:r['id'] for r in self.client.get('/api/accounts').get_json()}
        self.client.put('/api/business',json={'business_type':'Demonstration','name':'Demo Books','period_start':'2026-01-01','period_end':'2026-03-31'})

    def tearDown(self): self.tmp.cleanup()

    def entry(self,ref,desc,lines,typ='transaction'):
        return self.client.post('/api/entries',json={'date':'2026-01-15','description':desc,'reference':ref,'lines':lines})
    def line(self,code,debit=0,credit=0): return {'account_id':self.accounts[code],'debit':debit,'credit':credit}

    def test_end_to_end_accounting_cycle(self):
        cases=[
          ('T-001','Capital introduced',[self.line('1000',debit=10000),self.line('3000',credit=10000)]),
          ('T-002','Merchandise purchased',[self.line('5000',debit=2000),self.line('1000',credit=2000)]),
          ('T-003','Cash sales',[self.line('1000',debit=5000),self.line('4000',credit=5000)]),
          ('T-004','Rent paid',[self.line('6000',debit=500),self.line('1000',credit=500)]),
        ]
        for ref,desc,lines in cases:
            response=self.entry(ref,desc,lines); self.assertEqual(response.status_code,201,response.get_json())
        bad=self.entry('BAD','Unbalanced',[self.line('1000',debit=10),self.line('3000',credit=9)])
        self.assertEqual(bad.status_code,400)
        adj=self.client.post('/api/adjustments',json={'adjustment_type':'Closing Stock','date':'2026-03-31','description':'Instructor supplied stock adjustment','lines':[self.line('1200',debit=300),self.line('4120',credit=300)]})
        self.assertEqual(adj.status_code,201,adj.get_json())
        for key in ('trial-balance','adjusted-trial-balance'):
            report=self.client.get('/api/report/'+key).get_json()
            self.assertTrue(report['balanced']); self.assertAlmostEqual(report['totals']['debit'],report['totals']['credit'])
        trading=self.client.get('/api/report/trading').get_json(); self.assertAlmostEqual(trading['totals']['gross_profit'],3300)
        pl=self.client.get('/api/report/profit-loss').get_json(); self.assertAlmostEqual(pl['totals']['net_profit'],2800)
        bs=self.client.get('/api/report/balance-sheet').get_json(); self.assertTrue(bs['totals']['balanced']); self.assertAlmostEqual(bs['totals']['assets'],12800)
        close=self.client.post('/api/close'); self.assertEqual(close.status_code,200,close.get_json())
        self.assertEqual(self.client.post('/api/close').status_code,400)
        post=self.client.get('/api/report/post-closing').get_json(); self.assertTrue(post['balanced']); self.assertAlmostEqual(post['totals']['debit'],post['totals']['credit'])
        self.assertFalse(any('Sales Revenue' in r[1] or 'Rent Expense' in r[1] for r in post['rows']))
        for key in ('journal','ledger','trial-balance','adjusted-trial-balance','trading','profit-loss','balance-sheet','closing','post-closing'):
            pdf=self.client.get(f'/api/report/{key}/pdf')
            self.assertEqual(pdf.status_code,200,(key,pdf.status_code))
            self.assertTrue(pdf.data.startswith(b'%PDF'),key)
        ledger=self.client.get('/api/report/ledger').get_json()
        self.assertTrue(any(row[3]=='Opening balance' for row in ledger['rows']))
        self.assertTrue(any(row[3]=='Closing balance' for row in ledger['rows']))
        # A posted close locks source data. Reopening creates reversals and preserves original journals.
        self.assertEqual(self.entry('T-005','Additional capital',[self.line('1000',debit=50),self.line('3000',credit=50)]).status_code,400)
        close_rows=self.client.get('/api/report/closing').get_json()['rows']
        self.assertGreater(len(close_rows),0)
        reopened=self.client.post('/api/reset-closing',json={}).get_json()
        self.assertTrue(reopened['preserved_originals']); self.assertGreater(reopened['reversed_entries'],0)
        close_rows=self.client.get('/api/report/closing').get_json()['rows']
        self.assertTrue(any(row[2]=='Reversal' for row in close_rows))
        post=self.client.get('/api/report/post-closing').get_json(); self.assertEqual(post['status'],'not_closed'); self.assertFalse(post['balanced'])
        self.assertEqual(self.entry('T-005','Additional capital',[self.line('1000',debit=50),self.line('3000',credit=50)]).status_code,201)

    def test_perpetual_stock_weighted_average_auto_journals_and_reversal(self):
        item=self.client.post('/api/stock/items',json={'sku':'SKU-101','name':'Widget','unit':'pc','inventory_account_id':self.accounts['1210'],'sales_account_id':self.accounts['4000'],'cogs_account_id':self.accounts['5020']})
        self.assertEqual(item.status_code,201,item.get_json())
        item_id=item.get_json()['id']
        def stock_entry(ref,kind,qty,price,counter):
            return self.client.post('/api/entries',json={'date':'2026-01-15','reference':ref,'description':ref,'branch_id':1,'stock':{'type':kind,'item_id':item_id,'quantity':qty,'unit_price':price,'counter_account_id':self.accounts[counter]}})
        self.assertEqual(stock_entry('PUR-1','purchase',10,100,'2000').status_code,201)
        self.assertEqual(stock_entry('PUR-2','purchase',10,200,'2000').status_code,201)
        self.assertEqual(stock_entry('SALE-1','sale',5,300,'1100').status_code,201)
        too_many=stock_entry('SALE-BAD','sale',30,300,'1100')
        self.assertEqual(too_many.status_code,400)
        summary=self.client.get('/api/stock').get_json()
        row=next(r for r in summary['balances'] if r['item_id']==item_id)
        self.assertAlmostEqual(row['quantity'],15)
        self.assertAlmostEqual(row['weighted_average_cost'],150)
        self.assertAlmostEqual(row['stock_value'],2250)
        trading=self.client.get('/api/report/trading').get_json()
        self.assertAlmostEqual(trading['totals']['cogs'],750)
        self.assertAlmostEqual(trading['totals']['gross_profit'],750)
        pl=self.client.get('/api/report/profit-loss').get_json()
        self.assertAlmostEqual(pl['totals']['net_profit'],750)
        self.assertTrue(self.client.get('/api/report/trial-balance').get_json()['balanced'])
        entries=self.client.get('/api/entries').get_json(); sale=next(e for e in entries if e['reference']=='SALE-1')
        reversed_result=self.client.post(f"/api/entries/{sale['id']}/reverse",json={})
        self.assertEqual(reversed_result.status_code,201,reversed_result.get_json())
        entries=self.client.get('/api/entries').get_json(); sale=next(e for e in entries if e['reference']=='SALE-1')
        self.assertTrue(sale['reversed']); self.assertTrue(any(e.get('reversal_of')==sale['id'] for e in entries))
        summary=self.client.get('/api/stock').get_json(); row=next(r for r in summary['balances'] if r['item_id']==item_id)
        self.assertAlmostEqual(row['quantity'],20); self.assertAlmostEqual(row['stock_value'],3000)
        self.assertEqual(self.client.delete(f"/api/entries/{sale['id']}").status_code,405)

    def test_transaction_and_adjustment_forms_hide_optional_comment_fields(self):
        response=self.client.get('/static/app.js');js=response.get_data(as_text=True);response.close()
        self.assertNotIn('Line memo',js)
        self.assertNotIn('line-memo',js)
        self.assertNotIn('name="notes"',js)
        self.assertIn('name="description"',js)

    def test_csv_import_duplicate_and_validation(self):
        csv='date,description,account_code,debit,credit,reference\n2026-01-01,DEMO owner deposit,1000,100,0,IMP-1\n2026-01-01,DEMO owner deposit,3000,0,100,IMP-1\n'
        r=self.client.post('/api/import',json={'csv':csv}).get_json(); self.assertEqual(r['inserted'],1); self.assertEqual(r['errors'],[])
        r2=self.client.post('/api/import',json={'csv':csv}).get_json(); self.assertEqual(r2['inserted'],0); self.assertTrue(r2['errors'])
        outside=csv.replace('2026-01-01','2025-12-31').replace('IMP-1','OUT-1')
        r3=self.client.post('/api/import',json={'csv':outside}).get_json(); self.assertEqual(r3['inserted'],0); self.assertTrue(r3['errors'])

    def test_all_ten_adjustment_types_and_core_reports(self):
        business=self.client.get('/api/bootstrap').get_json()['business']
        self.assertEqual(business['period_start'],'2026-01-01')
        self.assertEqual(business['period_end'],'2026-03-31')
        self.assertEqual(self.entry('BASE-1','Owner capital',[self.line('1000',debit=1000),self.line('3000',credit=1000)]).status_code,201)
        cases=[
          ('Closing Stock','1200','4120'),
          ('Outstanding Expenses','6000','2100'),
          ('Outstanding Income','4110','4100'),
          ('Prepaid Expenses','1300','6000'),
          ('Income Received in Advance','4100','2200'),
          ('Depreciation','6030','1510'),
          ('Bad Debts','6040','1100'),
          ('Provision for Doubtful Debts','6050','1110'),
          ('Interest on Capital','6060','3000'),
          ('Interest on Drawings','3100','6070'),
        ]
        for n,(typ,dr,cr) in enumerate(cases,1):
            response=self.client.post('/api/adjustments',json={'adjustment_type':typ,'date':'2026-03-31','description':f'Test adjustment {typ}','reference':f'ADJ-{n:02d}','lines':[self.line(dr,debit=25),self.line(cr,credit=25)]})
            self.assertEqual(response.status_code,201,(typ,response.get_json()))
        all_adjustments=self.client.get('/api/adjustments').get_json()
        self.assertEqual(len(all_adjustments['rows']),10)
        journal=self.client.get('/api/report/journal').get_json()
        self.assertAlmostEqual(journal['totals']['debit'],journal['totals']['credit'])
        self.assertEqual(len(journal['rows']),22)
        ledger=self.client.get('/api/report/ledger').get_json()
        self.assertTrue(any(r[3]=='Opening balance' for r in ledger['rows']))
        self.assertTrue(any(r[3]=='Closing balance' for r in ledger['rows']))
        for key in ('trial-balance','adjusted-trial-balance'):
            result=self.client.get('/api/report/'+key).get_json()
            self.assertTrue(result['balanced'],result)
            self.assertAlmostEqual(result['totals']['debit'],result['totals']['credit'])
        trading=self.client.get('/api/report/trading').get_json()
        self.assertAlmostEqual(trading['totals']['gross_profit'],25)
        pl=self.client.get('/api/report/profit-loss').get_json()
        self.assertAlmostEqual(pl['totals']['net_profit'],-50)
        bs=self.client.get('/api/report/balance-sheet').get_json()
        self.assertTrue(bs['totals']['balanced'],bs['totals'])
        self.assertAlmostEqual(bs['totals']['assets'],bs['totals']['liabilities_equity'])
        close=self.client.post('/api/close',json={})
        self.assertEqual(close.status_code,200,close.get_json())
        stages=[r[2] for r in self.client.get('/api/report/closing').get_json()['rows']]
        self.assertIn('Drawings',stages)
        post=self.client.get('/api/report/post-closing').get_json()
        self.assertTrue(post['balanced'],post); self.assertAlmostEqual(post['totals']['debit'],post['totals']['credit'])
        # Printing is wired to the browser print dialog, and the UI exposes the print control.
        ui=self.client.get('/').get_data(as_text=True)
        js_response=self.client.get('/static/app.js'); js=js_response.get_data(as_text=True); js_response.close()
        self.assertIn('id="printReport"',js)
        self.assertIn('window.print()',js)
        self.assertEqual(ui[:15].lower().count('<!doctype html>'),1)

    def test_reopen_preserves_close_journals_and_reclose_allowed(self):
        self.entry('R-1','Owner capital',[self.line('1000',debit=1000),self.line('3000',credit=1000)])
        self.entry('R-2','Service income',[self.line('1000',debit=500),self.line('4000',credit=500)])
        close=self.client.post('/api/close',json={})
        self.assertEqual(close.status_code,200,close.get_json())
        self.assertGreaterEqual(len(close.get_json()['posted']),4)
        self.assertEqual(self.client.post('/api/close',json={}).status_code,400)
        before=self.client.get('/api/report/closing').get_json()['rows']
        self.assertTrue(any(r[2]=='Trading Accounts' for r in before))
        self.assertTrue(any(r[2]=='Trading Result' for r in before))
        self.assertTrue(any(r[2]=='Income Summary' for r in before))
        self.assertTrue(any(r[2]=='Capital Transfer' for r in before))
        stage_totals={}
        for row in before:
            stage_totals.setdefault(row[1],[0,0]); stage_totals[row[1]][0]+=row[5]; stage_totals[row[1]][1]+=row[6]
        for ref,(debit,credit) in stage_totals.items(): self.assertAlmostEqual(debit,credit,msg=ref)
        post=self.client.get('/api/report/post-closing').get_json()
        self.assertTrue(post['balanced']); self.assertTrue(post['closed'])
        names=[r[1] for r in post['rows']]
        self.assertNotIn('Sales Revenue',names); self.assertNotIn('Drawings',names); self.assertNotIn('Income Summary',names)
        reversed_result=self.client.post('/api/reset-closing',json={})
        self.assertEqual(reversed_result.status_code,200,reversed_result.get_json())
        self.assertTrue(reversed_result.get_json()['preserved_originals'])
        after=self.client.get('/api/report/closing').get_json()['rows']
        self.assertGreater(len(after),len(before))
        self.assertTrue(any(row[2]=='Reversal' for row in after))
        self.assertFalse(self.client.get('/api/report/post-closing').get_json()['closed'])
        # Source changes are allowed only after the reversal journals have reopened the books.
        self.assertEqual(self.entry('R-3','More owner capital',[self.line('1000',debit=100),self.line('3000',credit=100)]).status_code,201)

    def test_additive_migration_preserves_existing_closing_records(self):
        legacy_path=os.path.join(self.tmp.name,'legacy.sqlite3')
        old_schema=accounting.SCHEMA.replace("stage TEXT NOT NULL DEFAULT 'legacy', is_reversed INTEGER NOT NULL DEFAULT 0, posted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP","posted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP")
        db=sqlite3.connect(legacy_path); db.executescript(old_schema)
        db.execute('INSERT INTO business(id,name) VALUES(1,?)',('Preserved Business',))
        cur=db.execute('INSERT INTO entries(reference,entry_date,description,entry_type) VALUES(?,?,?,?)',('OLD-CLOSE','2026-03-31','Existing close','closing'))
        db.execute('INSERT INTO closing_entries(entry_id,closing_date) VALUES(?,?)',(cur.lastrowid,'2026-03-31'))
        db.commit(); db.close()
        previous=accounting.DB_PATH; accounting.DB_PATH=legacy_path
        try:
            accounting.init_db()
            db=sqlite3.connect(legacy_path)
            self.assertEqual(db.execute('SELECT count(*) FROM entries').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT reference FROM entries').fetchone()[0],'OLD-CLOSE')
            columns={r[1] for r in db.execute('PRAGMA table_info(closing_entries)')}
            self.assertIn('stage',columns); self.assertIn('is_reversed',columns)
            self.assertEqual(db.execute('SELECT stage,is_reversed FROM closing_entries').fetchone(),('legacy',0))
            self.assertEqual(db.execute('SELECT name FROM business').fetchone()[0],'Preserved Business')
            self.assertTrue(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='stock_items'").fetchone())
            self.assertTrue(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='transaction_reversals'").fetchone())
            db.close()
        finally: accounting.DB_PATH=previous

    def test_auth_setup_password_hash_session_csrf_and_logout(self):
        previous=accounting.AUTH_REQUIRED; accounting.AUTH_REQUIRED=True
        try:
            status=self.client.get('/api/auth/status').get_json()
            self.assertTrue(status['needs_setup'])
            self.assertEqual(self.client.get('/api/bootstrap').status_code,401)
            csrf=status['csrf_token']
            payload={'email':'owner@example.com','password':'long-test-password-12','business_name':'Owner Company','country':'Pakistan','base_currency':'PKR','timezone':'Asia/Karachi'}
            registered=self.client.post('/api/register',json=payload,headers={'X-CSRF-Token':csrf})
            self.assertEqual(registered.status_code,200,registered.get_json())
            db=accounting.connect(); record=db.execute('SELECT password_hash FROM users WHERE username=?',('owner@example.com',)).fetchone(); db.close()
            self.assertNotEqual(record['password_hash'],'long-test-password-12')
            self.assertEqual(self.client.get('/api/bootstrap').status_code,200)
            team=self.client.post('/api/team',json={'email':'viewer@example.com','password':'viewer-temp-pass-2026','role':'viewer'},headers={'X-CSRF-Token':registered.get_json()['csrf_token']})
            self.assertEqual(team.status_code,201,team.get_json())
            self.assertEqual(len(self.client.get('/api/team').get_json()),2)
            viewer=accounting.app.test_client(); vstatus=viewer.get('/api/auth/status').get_json()
            vlogin=viewer.post('/api/login',json={'email':'viewer@example.com','password':'viewer-temp-pass-2026'},headers={'X-CSRF-Token':vstatus['csrf_token']})
            self.assertEqual(vlogin.status_code,200,vlogin.get_json())
            self.assertEqual(viewer.get('/api/bootstrap').status_code,200)
            forbidden=viewer.post('/api/entries',json={'date':'2026-01-15','description':'Viewer should not post','lines':[self.line('1000',debit=1),self.line('3000',credit=1)]},headers={'X-CSRF-Token':vlogin.get_json()['csrf_token']})
            self.assertEqual(forbidden.status_code,403)
            self.assertEqual(self.client.post('/api/logout',json={}).status_code,403)
            logout=self.client.post('/api/logout',json={},headers={'X-CSRF-Token':registered.get_json()['csrf_token']})
            self.assertEqual(logout.status_code,200)
            self.assertEqual(self.client.get('/api/bootstrap').status_code,401)
            fresh=self.client.get('/api/auth/status').get_json()
            login=self.client.post('/api/login',json={'email':'owner@example.com','password':'long-test-password-12'},headers={'X-CSRF-Token':fresh['csrf_token']})
            self.assertEqual(login.status_code,200,login.get_json())
            self.assertEqual(self.client.get('/api/bootstrap').status_code,200)
        finally:
            accounting.AUTH_REQUIRED=previous

    def test_business_setup_branches_fx_conversion_and_branch_reports(self):
        response=self.client.post('/api/branches',json={'code':'UK01','name':'London office','country':'United Kingdom','currency_code':'GBP','timezone':'Europe/London'})
        self.assertEqual(response.status_code,201,response.get_json())
        branch=response.get_json()['id']
        bad=self.client.post('/api/entries',json={'date':'2026-01-15','description':'Wrong local debit credit','branch_id':branch,'currency_code':'GBP','exchange_rate':350,'lines':[self.line('1000',debit=100),self.line('4000',credit=90)]})
        self.assertEqual(bad.status_code,400)
        no_rate=self.client.post('/api/entries',json={'date':'2026-01-15','description':'Missing rate','branch_id':branch,'currency_code':'GBP','lines':[self.line('1000',debit=100),self.line('4000',credit=100)]})
        self.assertEqual(no_rate.status_code,400)
        posted=self.client.post('/api/entries',json={'date':'2026-01-15','description':'London sale','reference':'UK-1','branch_id':branch,'currency_code':'GBP','exchange_rate':'350','lines':[self.line('1000',debit=100),self.line('4000',credit=100)]})
        self.assertEqual(posted.status_code,201,posted.get_json())
        db=accounting.connect(); row=db.execute('SELECT currency_code,exchange_rate FROM entries WHERE reference=?',('UK-1',)).fetchone(); amount=db.execute('SELECT debit,original_debit FROM entry_lines WHERE entry_id=? ORDER BY id LIMIT 1',(posted.get_json()['id'],)).fetchone();db.close()
        self.assertEqual(row['currency_code'],'GBP');self.assertAlmostEqual(float(row['exchange_rate']),350)
        self.assertAlmostEqual(float(amount['debit']),35000);self.assertAlmostEqual(float(amount['original_debit']),100)
        local=self.client.get(f'/api/entries').get_json(); found=next(x for x in local if x['reference']=='UK-1')
        self.assertEqual(found['branch_code'],'UK01');self.assertEqual(found['currency_code'],'GBP');self.assertEqual(found['lines'][0]['debit'],100)
        trial=self.client.get(f'/api/report/trial-balance?branch_id={branch}').get_json()
        self.assertTrue(trial['balanced']); self.assertAlmostEqual(trial['totals']['debit'],35000)
        self.assertIn('GBP',self.client.get('/api/bootstrap').get_json()['branches'][1]['currency_code'])

    def test_postgres_adapter_qmark_translation_and_schema_contract(self):
        class Cursor:
            def __init__(self,conn): self.conn=conn
            def __enter__(self): return self
            def __exit__(self,*args): return False
            def executemany(self,sql,params): self.conn.sql=sql; self.conn.params=list(params); self.conn.calls.append(sql)
        class FakeConnection:
            def __init__(self): self.sql=None; self.params=None; self.calls=[]; self.commits=0; self.rollbacks=0; self.closed=False
            def execute(self,sql,params=()): self.sql=sql; self.params=params; self.calls.append(sql); return Cursor(self)
            def cursor(self): return Cursor(self)
            def commit(self): self.commits+=1
            def rollback(self): self.rollbacks+=1
            def close(self): self.closed=True
        raw=FakeConnection(); adapter=accounting.PostgresConnection(raw)
        adapter.set_schema('tenant_'+'a'*20)
        self.assertEqual(raw.sql,'SET search_path TO "tenant_'+'a'*20+'"')
        with self.assertRaises(ValueError): adapter.set_schema('tenant_ok; DROP SCHEMA public')
        adapter.execute('SELECT id FROM entries WHERE reference=? AND entry_date>=?',('R-1','2026-01-01'))
        self.assertEqual(raw.sql,'SELECT id FROM entries WHERE reference=%s AND entry_date>=%s')
        self.assertEqual(raw.params,('R-1','2026-01-01'))
        with adapter:
            adapter.executemany('INSERT INTO entry_lines(entry_id,account_id) VALUES(?,?)',[(1,2),(1,3)])
        self.assertEqual(raw.sql,'INSERT INTO entry_lines(entry_id,account_id) VALUES(%s,%s)')
        self.assertEqual(raw.commits,1); self.assertFalse(raw.closed)
        with self.assertRaises(RuntimeError):
            with adapter: raise RuntimeError('rollback check')
        self.assertEqual(raw.rollbacks,1); self.assertFalse(raw.closed)
        for table in ('business','branches','accounts','entries','entry_lines','stock_items','stock_movements','transaction_reversals','adjustments','accounting_periods','closing_entries','users'): 
            self.assertIn(f'CREATE TABLE IF NOT EXISTS {table}',accounting.POSTGRES_SCHEMA)
        self.assertIn('NUMERIC(18,2)',accounting.POSTGRES_SCHEMA)

    def test_rejects_duplicate_reference_and_negative_amount(self):
        first=self.entry('DUP-1','First',[self.line('1000',debit=10),self.line('3000',credit=10)])
        self.assertEqual(first.status_code,201)
        dup=self.entry('DUP-1','Duplicate',[self.line('1000',debit=10),self.line('3000',credit=10)])
        self.assertEqual(dup.status_code,400)
        neg=self.entry('NEG-1','Negative',[self.line('1000',debit=-1),self.line('3000',credit=1)])
        self.assertEqual(neg.status_code,400)

if __name__=='__main__': unittest.main(verbosity=2)
