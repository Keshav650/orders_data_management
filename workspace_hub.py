"""Local home page and fixed-service launcher. Never starts or stops LAN mode."""
import argparse
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
import io
import zipfile
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError,URLError
from urllib.request import Request,build_opener,ProxyHandler
from data_paths import PROJECT,data_root,backup_root,database,check_default
from manage_data import full_backup
from inventory.backups import Backups

PORT=8790
SERVICES={
 'amazon':dict(name='Amazon',port=8775,route='/api/accounts',description='Orders, settlements, advertising and profit.',letter='a'),
 'flipkart':dict(name='Flipkart',port=8770,route='/api/accounts',description='Orders, returns, settlements and payment review.',letter='f'),
 'meesho':dict(name='Meesho',port=8765,route='/api/accounts',description='Orders, payments, costs and reconciliation.',letter='m'),
 'inventory':dict(name='Stock & Accounts',port=8780,route='/api/meta',description='Shared stock, purchases, supplier payments and business expenses.',letter='s'),
}

def stock_backups():
    return Backups(database('inventory'),Path(os.environ.get('INVENTORY_BACKUP_DIR',str(backup_root()/'inventory'))))

def backup_status():
    root=backup_root()/'all-databases';latest=None
    for manifest in sorted(root.glob('*/manifest.json'),reverse=True):
        if not manifest.resolve().is_relative_to(root.resolve()):continue
        try:
            value=json.loads(manifest.read_text(encoding='utf-8'));files=value['files']
            if not files:continue
            latest=dict(directory=str(manifest.parent),saved_at=value['created_at'],databases=len(files));break
        except (OSError,ValueError,KeyError,TypeError):continue
    return dict(directory=str(backup_root()),latest=latest,stock=stock_backups().status(),remote_sync_verified=False)

def backup_archive():
    latest=backup_status()['latest']
    if not latest:raise ValueError('Create a full workspace backup first')
    folder=Path(latest['directory']);manifest=folder/'manifest.json';value=json.loads(manifest.read_text(encoding='utf-8'))
    output=io.BytesIO()
    with zipfile.ZipFile(output,'w',zipfile.ZIP_DEFLATED) as archive:
        archive.write(manifest,'manifest.json')
        for relative in value['files']:
            source=(folder/relative).resolve()
            if not source.is_relative_to(folder.resolve()):raise ValueError('Invalid backup manifest path')
            archive.write(source,Path(relative).as_posix())
    saved_at=datetime.fromisoformat(value['created_at']).astimezone(timezone(timedelta(hours=5,minutes=30)))
    filename=f'workspace-backup-{saved_at:%Y-%m-%d_%H-%M-%S}-IST.zip'
    return output.getvalue(),filename

class Services:
    def __init__(self,root=PROJECT,timeout=60):
        self.root=Path(root);self.timeout=timeout;self.http=build_opener(ProxyHandler({}));self.children={};self.errors={};self.starting=set();self.lock=threading.Lock();self.jobs=threading.Lock();self.stopping=False
    def probe(self,key):
        config=SERVICES[key];url='http://127.0.0.1:'+str(config['port'])
        try:
            with self.http.open(url+config['route'],timeout=1.5) as response:value=json.load(response)
            valid=isinstance(value,dict) and value.get('app')=='inventory-workspace' if key=='inventory' else isinstance(value,list) and any(isinstance(a,dict) and a.get('id')==key+'-main' for a in value)
            if not valid:return dict(state='conflict',message='This port belongs to another application. It was left untouched.')
            return dict(state='running',message='Ready to open',accounts=len(value) if isinstance(value,list) else None)
        except HTTPError:
            return dict(state='conflict',message='Another service or a protected endpoint is using this port. It was left untouched.')
        except (URLError,TimeoutError,ConnectionError,OSError,ValueError):
            with socket.socket() as s:
                s.settimeout(.3)
                occupied=s.connect_ex(('127.0.0.1',config['port']))==0
            return dict(state='conflict' if occupied else 'stopped',message='Port is busy but the expected app did not respond.' if occupied else 'Not running')
    def status(self):
        with ThreadPoolExecutor(max_workers=4) as pool:states=dict(zip(SERVICES,pool.map(self.probe,SERVICES)))
        result=[]
        for key,config in SERVICES.items():
            state=states[key]
            if key in self.starting and state['state']!='running':state=dict(state='starting',message='Starting the local app…')
            elif state['state']=='stopped' and key in self.errors:state=dict(state='error',message=self.errors[key])
            result.append(dict(id=key,url='http://127.0.0.1:'+str(config['port']),**config,**state))
        return dict(app='business-workspace',services=result,starting=bool(self.starting),stopping=self.stopping,data_root=str(data_root()),backup_root=str(backup_root()))
    def _start_one(self,key):
        try:
            child=self.children.get(key)
            state=self.probe(key)
            if state['state']=='running':self.errors.pop(key,None);return
            if state['state']=='conflict' and (child is None or child.poll() is not None):raise ValueError(state['message'])
            check_default(database(key),key)
            if child is None or child.poll() is not None:
                folder=data_root()/'logs';folder.mkdir(parents=True,exist_ok=True)
                args=[sys.executable,str(self.root/key/'app.py'),'--port',str(SERVICES[key]['port'])]
                if key in ('amazon','meesho'):args+=['--host','127.0.0.1']
                kwargs=dict(cwd=self.root/key,stdin=subprocess.DEVNULL,start_new_session=os.name!='nt')
                if os.name=='nt':kwargs['creationflags']=subprocess.CREATE_NO_WINDOW
                with (folder/(key+'-workspace.log')).open('ab') as log:child=subprocess.Popen(args,stdout=log,stderr=log,**kwargs)
                self.children[key]=child
            deadline=time.monotonic()+self.timeout
            while time.monotonic()<deadline:
                state=self.probe(key)
                if state['state']=='running':self.errors.pop(key,None);return
                if child.poll() is not None:raise ValueError('Startup failed. Check '+str(data_root()/'logs'/(key+'-workspace.log')))
                time.sleep(.25)
            raise ValueError('Startup is taking longer than expected. Try again; a running startup process will be reused.')
        except Exception as exc:self.errors[key]=str(exc)
        finally:self.starting.discard(key)
    def start(self,keys=None):
        keys=list(SERVICES) if keys is None else keys
        if not keys or any(k not in SERVICES for k in keys):raise ValueError('Choose a known application')
        if not self.jobs.acquire(blocking=False):return dict(starting=True)
        self.starting.update(keys)
        def work():
            try:
                with ThreadPoolExecutor(max_workers=4) as pool:list(pool.map(self._start_one,keys))
            finally:self.jobs.release()
        threading.Thread(target=work,daemon=True).start();return dict(starting=True)
    def stop_apps(self,keys=None):
        keys=list(SERVICES) if keys is None else keys
        if not keys or any(k not in SERVICES for k in keys):raise ValueError('Choose a known application')
        if not self.jobs.acquire(blocking=False):raise ValueError('Wait for startup to finish before stopping the workspace')
        self.stopping=True
        try:
            stopped=[];errors={}
            for key in keys:
                config=SERVICES[key]
                if self.probe(key)['state']!='running':continue
                try:
                    request=Request('http://127.0.0.1:'+str(config['port'])+'/api/stop',data=b'{}',headers={'Content-Type':'application/json'})
                    with self.http.open(request,timeout=10) as response:
                        if not json.load(response).get('stopped'):raise ValueError('Shutdown was not confirmed')
                    stopped.append(key)
                except (OSError,ValueError) as exc:errors[key]=str(exc)
            return dict(stopped=stopped,errors=errors)
        finally:self.stopping=False;self.jobs.release()

def make_server(port=PORT,manager=None):
    manager=manager or Services();token=secrets.token_urlsafe(32)
    class Handler(BaseHTTPRequestHandler):
        def setup(self):super().setup();self.connection.settimeout(30)
        def send(self,value,status=200,kind='application/json; charset=utf-8',filename=None):
            payload=json.dumps(value).encode() if isinstance(value,(dict,list)) else value
            self.send_response(status);self.send_header('Content-Type',kind);self.send_header('Content-Length',str(len(payload)));self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff');self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self'; style-src 'self'; frame-ancestors 'none'")
            if filename:self.send_header('Content-Disposition',f'attachment; filename="{filename}"')
            self.end_headers()
            try:self.wfile.write(payload)
            except (BrokenPipeError,ConnectionError):pass
        def allowed(self,post=False):
            valid={f'localhost:{self.server.server_port}',f'127.0.0.1:{self.server.server_port}'}
            if self.headers.get('Host','').lower() not in valid:self.send(dict(error='Unknown server address'),403);return False
            if post:
                origin=self.headers.get('Origin')
                if origin and origin not in {'http://'+h for h in valid}:self.send(dict(error='Cross-site changes are not allowed'),403);return False
                if self.headers.get_content_type()!='application/json':self.send(dict(error='Expected JSON'),415);return False
                if not secrets.compare_digest(self.headers.get('X-Workspace-Token',''),token):self.send(dict(error='Reload the workspace before making changes'),403);return False
            return True
        def do_GET(self):
            if not self.allowed():return
            path=self.path.split('?',1)[0]
            if path=='/api/meta':self.send(dict(app='business-workspace',token=token));return
            if path=='/api/status':self.send(manager.status());return
            if path.startswith('/api/backup/'):
                try:
                    if path=='/api/backup/status':self.send(backup_status());return
                    if path=='/api/backup/download':
                        archive,filename=backup_archive()
                        self.send(archive,kind='application/zip',filename=filename);return
                    if path=='/api/backup/stock/download':
                        backups=stock_backups();name=backups.status().get('file','')
                        if not name or Path(name).name!=name:raise ValueError('Create a Stock & Accounts snapshot first')
                        self.send((backups.directory/name).read_bytes(),kind='application/octet-stream',filename='stock-accounts-backup.sqlite3');return
                except (OSError,ValueError,KeyError,TypeError,sqlite3.Error) as exc:self.send(dict(error=str(exc)),400);return
            if path in ('/','/app.js','/style.css'):
                name='index.html' if path=='/' else path[1:];mime='text/html' if path=='/' else 'text/javascript' if path.endswith('.js') else 'text/css'
                self.send((PROJECT/'workspace_static'/name).read_bytes(),kind=mime+'; charset=utf-8');return
            self.send(dict(error='Not found'),404)
        def do_POST(self):
            if not self.allowed(True):return
            try:
                size=int(self.headers.get('Content-Length',0))
                if not 0<size<=4096:raise ValueError('Invalid request size')
                body=json.loads(self.rfile.read(size))
                if not isinstance(body,dict):raise ValueError('Expected an object')
                if self.path=='/api/start':self.send(manager.start([body['service']] if body.get('service') else None))
                elif self.path=='/api/backup/all':self.send(full_backup())
                elif self.path=='/api/backup/stock':self.send(stock_backups().create())
                elif self.path=='/api/stop-apps':self.send(manager.stop_apps([body['service']]) if body.get('service') else manager.stop_apps())
                elif self.path=='/api/stop':
                    if body.get('stop_apps'):manager.stop_apps()
                    self.send(dict(stopped=True));threading.Thread(target=self.server.shutdown,daemon=True).start()
                else:self.send(dict(error='Not found'),404)
            except (OSError,ValueError,KeyError,TypeError,sqlite3.Error) as exc:self.send(dict(error=str(exc)),400)
    server=ThreadingHTTPServer(('127.0.0.1',port),Handler);server.daemon_threads=True;server.manager=manager
    return server

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--port',type=int,default=PORT);args=parser.parse_args();server=make_server(args.port)
    print('Cartwise: http://127.0.0.1:'+str(server.server_port),flush=True)
    try:server.serve_forever()
    except KeyboardInterrupt:pass
    finally:server.server_close()
