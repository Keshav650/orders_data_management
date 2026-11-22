"""Account registry and request routing. Reconciliation databases stay isolated."""
import sqlite3
import threading
import uuid
import io
import json
import tempfile
import zipfile
from contextlib import closing
from pathlib import Path
from data_paths import marketplace_folder

class Accounts:
    def __init__(self,default_db,platform):
        self.default_db=Path(default_db).resolve();self.platform=platform;self.main=platform+'-main'
        self.registry=self.default_db.parent/(platform+'-accounts.sqlite3');self.lock=threading.Lock()
        self.registry.parent.mkdir(parents=True,exist_ok=True)
        with closing(self.connection()) as db:
            with db:
                db.execute('CREATE TABLE IF NOT EXISTS accounts(id TEXT PRIMARY KEY,name TEXT NOT NULL,name_key TEXT NOT NULL UNIQUE,created_at TEXT DEFAULT CURRENT_TIMESTAMP)')
                db.execute('INSERT OR IGNORE INTO accounts(id,name,name_key) VALUES (?,?,?)',(self.main,'Main account','main account'))
    def connection(self):
        db=sqlite3.connect(self.registry,timeout=30);db.row_factory=sqlite3.Row;return db
    def list(self):
        with closing(self.connection()) as db:
            return [dict(r)|dict(marketplace=self.platform,is_default=r['id']==self.main) for r in db.execute('SELECT id,name,created_at FROM accounts ORDER BY created_at,id')]
    def resolve(self,account=None):
        account=account or self.main
        with closing(self.connection()) as db:
            if not db.execute('SELECT 1 FROM accounts WHERE id=?',(account,)).fetchone():raise ValueError('Unknown selling account. Reload and select an account.')
        path=self.default_db if account==self.main else self.default_db.parent/'accounts'/self.platform/(account+'.sqlite3')
        return account,path
    def request(self,headers,query):
        header=headers.get('X-Selling-Account');param=query.get('account')
        if header and param and header!=param:raise ValueError('Selling-account selection does not match this request')
        return self.resolve(header or param)
    @staticmethod
    def name(value):
        name=str(value or '').strip()
        if not name or len(name)>80:raise ValueError('Account name must contain 1–80 characters')
        return name
    def create(self,name,initialize):
        name=self.name(name);aid=self.platform+'-'+uuid.uuid4().hex
        path=self.default_db.parent/'accounts'/self.platform/(aid+'.sqlite3')
        with self.lock,closing(self.connection()) as db:
            with db:
                if db.execute('SELECT 1 FROM accounts WHERE name_key=?',(name.casefold(),)).fetchone():raise ValueError('That account name already exists')
                path.parent.mkdir(parents=True,exist_ok=True)
                initialize(path)
                db.execute('INSERT INTO accounts(id,name,name_key) VALUES (?,?,?)',(aid,name,name.casefold()))
        return dict(id=aid,name=name,marketplace=self.platform,is_default=False)
    def rename(self,aid,name):
        self.resolve(aid);name=self.name(name)
        with self.lock,closing(self.connection()) as db:
            with db:
                other=db.execute('SELECT id FROM accounts WHERE name_key=?',(name.casefold(),)).fetchone()
                if other and other['id']!=aid:raise ValueError('That account name already exists')
                db.execute('UPDATE accounts SET name=?,name_key=? WHERE id=?',(name,name.casefold(),aid))
        return dict(id=aid,name=name)
    def archive(self):
        with self.lock,tempfile.TemporaryDirectory() as temp:
            folder=Path(temp);registry=folder/'accounts.sqlite3'
            with closing(sqlite3.connect(self.registry.resolve().as_uri()+'?mode=ro',uri=True)) as src,closing(sqlite3.connect(registry)) as dst:src.backup(dst)
            with closing(sqlite3.connect(registry)) as db:rows=db.execute('SELECT id,name FROM accounts ORDER BY id').fetchall()
            output=io.BytesIO();manifest=[]
            with zipfile.ZipFile(output,'w',zipfile.ZIP_DEFLATED) as archive:
                archive.write(registry,'accounts.sqlite3')
                for aid,name in rows:
                    source=self.default_db if aid==self.main else self.default_db.parent/'accounts'/self.platform/(aid+'.sqlite3')
                    destination=folder/(aid+'.sqlite3')
                    with closing(sqlite3.connect(source.resolve().as_uri()+'?mode=ro',uri=True)) as src,closing(sqlite3.connect(destination)) as dst:
                        src.backup(dst)
                        if dst.execute('PRAGMA quick_check').fetchone()[0]!='ok':raise ValueError('Backup integrity check failed for '+name)
                    filename='databases/'+aid+'.sqlite3';archive.write(destination,filename);manifest.append(dict(id=aid,name=name,file=filename,is_default=aid==self.main))
                archive.writestr('manifest.json',json.dumps(dict(platform=self.platform,accounts=manifest),indent=2))
            return output.getvalue()

def read_accounts(root,platform):
    """Inventory discovery never writes marketplace data or creates registries."""
    folder=marketplace_folder(root,platform);registry=folder/(platform+'-accounts.sqlite3')
    if not registry.exists():return [dict(id=platform+'-main',name='Main account',marketplace=platform,path=folder/(platform+'.sqlite3'))]
    with closing(sqlite3.connect(registry.resolve().as_uri()+'?mode=ro',uri=True)) as db:
        return [dict(id=aid,name=name,marketplace=platform,path=folder/(platform+'.sqlite3') if aid==platform+'-main' else folder/'accounts'/platform/(aid+'.sqlite3')) for aid,name in db.execute('SELECT id,name FROM accounts ORDER BY created_at,id')]
