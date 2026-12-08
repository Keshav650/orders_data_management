"""Inventory workspace. Localhost only; physical database stays outside OneDrive."""
import argparse
import base64
import json
import os
import secrets
import sqlite3
import threading
import time
from contextlib import closing
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs,urlparse
from core import connect,snapshot,save_product,save_listing,post_stock,marketplace_accounts,marketplace_candidates,export_stock,today,sync_accounts
from backups import Backups
from data_paths import database,backup_root,check_default,data_root
from manage_data import full_backup
from stock_events import dispatch as dispatch_stock_events
import business
import marketplace_stock
import return_tracking

ROOT=Path(__file__).resolve().parent
DB=database('inventory')
DATA=DB.parent
BACKUP_DIR=Path(os.environ.get('INVENTORY_BACKUP_DIR',str(backup_root()/'inventory')))
PORT=8780

def make_server(db_path=DB,port=PORT,backup_dir=BACKUP_DIR):
    with closing(connect(db_path)):pass
    backups=Backups(db_path,backup_dir);stop=threading.Event();token=secrets.token_urlsafe(32)
    def run_automatic(bootstrap=False):
        if Path(db_path).resolve()!=DB.resolve():return dict(state='not_configured',changed=0)
        return dispatch_stock_events(bootstrap=bootstrap)
    class Handler(BaseHTTPRequestHandler):
        def setup(self):super().setup();self.connection.settimeout(30)
        def send(self,value,status=200,kind='application/json; charset=utf-8',filename=None):
            payload=json.dumps(value,ensure_ascii=False).encode() if isinstance(value,(dict,list)) else value
            self.send_response(status);self.send_header('Content-Type',kind);self.send_header('Content-Length',str(len(payload)))
            self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff')
            self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self'; style-src 'self'; frame-ancestors 'none'")
            if filename:self.send_header('Content-Disposition',f'attachment; filename="{filename}"')
            self.end_headers()
            try:self.wfile.write(payload)
            except (BrokenPipeError,ConnectionResetError,ConnectionAbortedError):pass
        def allowed(self,post=False):
            valid={f'127.0.0.1:{self.server.server_port}',f'localhost:{self.server.server_port}'}
            if self.headers.get('Host','').lower() not in valid:self.send(dict(error='Unrecognized server address'),403);return False
            if post:
                if self.headers.get('Origin') and self.headers['Origin'] not in {'http://'+h for h in valid}:self.send(dict(error='Cross-site changes are not allowed'),403);return False
                if self.headers.get('Content-Type','').split(';')[0]!='application/json':self.send(dict(error='Expected JSON'),415);return False
                if self.path!='/api/stop' and self.headers.get('X-Inventory-Token')!=token:self.send(dict(error='Reload the workspace before making changes'),403);return False
            return True
        def do_GET(self):
            if not self.allowed():return
            try:
                parsed=urlparse(self.path);path=parsed.path;q={k:v[0] for k,v in parse_qs(parsed.query).items()}
                if path in ('/','/app.js','/business.js','/style.css'):
                    name='index.html' if path=='/' else path[1:];mime={'index.html':'text/html','app.js':'text/javascript','business.js':'text/javascript','style.css':'text/css'}[name]
                    self.send((ROOT/'static'/name).read_bytes(),kind=mime+'; charset=utf-8');return
                if path=='/api/meta':self.send(dict(app='inventory-workspace',today=today(),token=token,db_path=str(db_path),data_root=str(data_root()),backup_root=str(backup_root())));return
                if path=='/api/backup/status':self.send(backups.status());return
                if path=='/api/candidates':self.send(marketplace_candidates(ROOT.parent));return
                with closing(connect(db_path,read_only=True)) as db:
                    if path=='/api/stock':
                        result=snapshot(db,q.get('as_of'))
                        accounts={account['id']:account for account in [*result['accounts'],*marketplace_accounts(ROOT.parent)]}
                        result['accounts']=sorted(accounts.values(),key=lambda account:(account['marketplace'],account['name']))
                        for listing in result['listings']:
                            listing['account_name']=accounts[listing['account_id']]['name']
                        self.send(result)
                    elif path=='/api/business':
                        result=business.report(db,q.get('as_of'));result['valuation']=business.valuation(db,result['as_of']);result['marketplace_returns']=return_tracking.report(db,result['as_of'],ROOT.parent);self.send(result)
                    elif path=='/api/marketplace/preview':self.send(marketplace_stock.preview(db,ROOT.parent,q.get('since')))
                    elif path=='/api/stock-sync':self.send(marketplace_stock.automation_status(db))
                    elif path=='/api/stock-sync/cutover':self.send(marketplace_stock.cutover_queue(db,ROOT.parent))
                    elif path=='/api/bill/attachment':
                        row=db.execute('SELECT filename,attachment FROM bills WHERE id=?',(q.get('id'),)).fetchone()
                        if not row or not row['attachment']:raise ValueError('Attachment not found')
                        extension=row['filename'].rsplit('.',1)[-1].lower()
                        self.send(row['attachment'],kind='application/octet-stream',filename='purchase-bill.'+extension)
                    elif path=='/api/export':self.send(export_stock(db,q.get('as_of')),kind='text/csv; charset=utf-8',filename='inventory-stock.csv')
                    elif path=='/api/backup/download':
                        result=backups.create()
                        if not result['ok']:raise ValueError(result.get('error','Backup failed'))
                        self.send((Path(backup_dir)/result['file']).read_bytes(),kind='application/octet-stream',filename=result['file'])
                    else:self.send(dict(error='Not found'),404)
            except (ValueError,OSError,sqlite3.Error,KeyError) as exc:self.send(dict(error=str(exc)),400)
        def do_POST(self):
            if not self.allowed(True):return
            try:
                size=int(self.headers.get('Content-Length','0'))
                if size<=0 or size>8*1024*1024:raise ValueError('Request is empty or too large (maximum 8 MB)')
                value=json.loads(self.rfile.read(size))
                if not isinstance(value,dict):raise ValueError('Expected an object')
                if self.path=='/api/stop':
                    self.send(dict(stopped=True));stop.set();threading.Thread(target=self.server.shutdown,daemon=True).start();return
                if self.path=='/api/backup':self.send(backups.create());return
                if self.path=='/api/backup/all':self.send(full_backup());return
                with closing(connect(db_path)) as db:
                    if self.path=='/api/product':result=dict(id=save_product(db,value))
                    elif self.path=='/api/listing':
                        sync_accounts(db,ROOT.parent)
                        result=dict(id=save_listing(db,value))
                    elif self.path=='/api/movement':result=post_stock(db,value)
                    elif self.path=='/api/business':result=business.write(db,value)
                    elif self.path=='/api/bill/preview':self.send(business.import_csv(db,value));return
                    elif self.path=='/api/marketplace/apply':result=marketplace_stock.apply(db,ROOT.parent,value)
                    elif self.path=='/api/returns/meesho/import':result=return_tracking.import_meesho(db,value)
                    elif self.path=='/api/returns/inspect':result=return_tracking.inspect(db,value)
                    elif self.path=='/api/returns/opening':result=return_tracking.close_as_opening(db,value)
                    elif self.path=='/api/returns/pre-cutover':result=return_tracking.record_pre_cutover(db,value)
                    elif self.path=='/api/returns/sync':
                        only=(value['account_id'],value['item_id']) if 'account_id' in value else None
                        result=return_tracking.sync_inspections(db,ROOT.parent,only)
                    elif self.path=='/api/stock-sync/cutover':result=marketplace_stock.configure_cutover(db,value)
                    elif self.path=='/api/stock-sync/cutover/review':result=marketplace_stock.review_cutover(db,ROOT.parent,value)
                    elif self.path=='/api/stock-sync/settings':
                        result=marketplace_stock.configure_automation(db,value)
                        if value['enabled']:threading.Thread(target=run_automatic,daemon=True).start()
                    else:self.send(dict(error='Not found'),404);return
                if self.path in ('/api/listing','/api/movement') or self.path=='/api/business' and value.get('action') not in ('update_stock_cost','link_expense_supplier'):
                    result['stock']=run_automatic()
                if self.path in ('/api/stock-sync/cutover','/api/stock-sync/cutover/review'):
                    result['stock']=run_automatic()
                try:result['backup']=backups.create()
                except (OSError,sqlite3.Error) as exc:result['backup']=dict(ok=False,error=str(exc))
                self.send({'saved':True,**result})
            except (ValueError,OSError,sqlite3.Error,KeyError,TypeError) as exc:self.send(dict(error=str(exc)),400)
    server=ThreadingHTTPServer(('127.0.0.1',port),Handler);server.daemon_threads=True
    def background():
        # Recover durable work once at startup. The hourly wake is for backup
        # only; marketplace tracking has no recurring scan or refresh timer.
        run_automatic(bootstrap=True)
        while not stop.is_set():
            try:backups.create()
            except (OSError,sqlite3.Error,ValueError):pass
            if stop.wait(3600):break
    thread=threading.Thread(target=background,daemon=True);thread.start()
    server.backup_stop=stop
    server.backup_thread=thread
    return server

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--db',type=Path,default=DB);parser.add_argument('--port',type=int,default=PORT);parser.add_argument('--backup-dir',type=Path,default=BACKUP_DIR);args=parser.parse_args()
    check_default(args.db,'inventory')
    server=make_server(args.db,args.port,args.backup_dir)
    print(f'Inventory workspace: http://127.0.0.1:{server.server_port}',flush=True)
    try:server.serve_forever()
    except KeyboardInterrupt:pass
    finally:server.backup_stop.set();server.server_close()
