"""Consistent local snapshots placed in a cloud-sync folder; remote sync is unverified."""
import hashlib
import json
import sqlite3
import threading
import uuid
from datetime import datetime,timezone
from pathlib import Path

class Backups:
    def __init__(self,db_path,directory):
        self.db_path=Path(db_path);self.directory=Path(directory);self.lock=threading.Lock()
        self.status_path=self.db_path.parent/'backup-status.json'
    def status(self):
        try:value=json.loads(self.status_path.read_text(encoding='utf-8'))
        except (OSError,ValueError):value=dict(ok=False,error='No verified backup yet')
        return value|dict(directory=str(self.directory),remote_sync_verified=False)
    def create(self):
        with self.lock:
            result=dict(ok=False,attempted_at=datetime.now(timezone.utc).isoformat(),remote_sync_verified=False)
            previous=self.status()
            result.update({k:previous[k] for k in ('saved_at','file','sha256') if k in previous})
            try:
                self.directory.mkdir(parents=True,exist_ok=True)
                stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')
                destination=self.directory/f'inventory-{stamp}-{uuid.uuid4().hex[:8]}.sqlite3'
                temporary=destination.with_suffix('.sqlite3.tmp')
                src=sqlite3.connect(self.db_path.resolve().as_uri()+'?mode=ro',uri=True,timeout=30)
                dst=sqlite3.connect(temporary)
                try:
                    src.backup(dst)
                    if dst.execute('PRAGMA quick_check').fetchone()[0]!='ok':raise ValueError('Snapshot integrity check failed')
                finally:dst.close();src.close()
                temporary.replace(destination)
                checksum=hashlib.sha256(destination.read_bytes()).hexdigest()
                result.update(ok=True,saved_at=datetime.now(timezone.utc).isoformat(),file=destination.name,sha256=checksum)
                destination.with_suffix('.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
            except (OSError,sqlite3.Error,ValueError) as exc:result.update(ok=False,error=str(exc))
            self.status_path.parent.mkdir(parents=True,exist_ok=True)
            temp_status=self.status_path.with_suffix('.tmp');temp_status.write_text(json.dumps(result),encoding='utf-8');temp_status.replace(self.status_path)
            return self.status()
