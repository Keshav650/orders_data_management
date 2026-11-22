"""Inspect, migrate and back up the shared local data directory."""
import argparse
import base64
import hashlib
import json
import os
import shutil
import socket
import sqlite3
import time
import uuid
from contextlib import closing
from datetime import datetime,timezone
from pathlib import Path
from urllib.request import build_opener,ProxyHandler,Request
from data_paths import PROJECT,PLATFORMS,data_root,database,backup_root,local_appdata

def contained(path,root):
    path=Path(path).resolve();root=Path(root).resolve()
    if not path.is_relative_to(root) or path==root:raise ValueError('Unsafe file target: '+str(path))
    return path

def sha(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for chunk in iter(lambda:f.read(1024*1024),b''):h.update(chunk)
    return h.hexdigest()

def inspect_database(path):
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro',uri=True,timeout=30)) as db:
        if db.execute('PRAGMA quick_check').fetchone()[0]!='ok':raise ValueError('Integrity check failed: '+str(path))
        result={}
        for name,sql in db.execute("SELECT name,sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall():
            quoted='"'+name.replace('"','""')+'"';h=hashlib.sha256();n=0
            info=db.execute('PRAGMA table_info('+quoted+')').fetchall()
            keys=[r[1] for r in sorted(info,key=lambda r:r[5]) if r[5]]
            ordering=','.join('"'+k.replace('"','""')+'"' for k in keys) if 'WITHOUT ROWID' in (sql or '').upper() else 'rowid'
            for row in db.execute('SELECT * FROM '+quoted+' ORDER BY '+ordering):
                n+=1
                for value in row:
                    content=value if isinstance(value,bytes) else repr(value).encode('utf-8')
                    h.update(type(value).__name__.encode()+b':'+str(len(content)).encode()+b':'+content+b';')
            result[name]=dict(rows=n,sha256=h.hexdigest(),schema=sql)
        return result

def verified_snapshot(source,destination):
    source=Path(source).resolve();destination=Path(destination).resolve()
    if source==destination or destination.exists():raise ValueError('Snapshot destination must be new: '+str(destination))
    destination.parent.mkdir(parents=True,exist_ok=True)
    with closing(sqlite3.connect(source.as_uri()+'?mode=ro',uri=True,timeout=30)) as src,closing(sqlite3.connect(destination)) as dst:src.backup(dst)
    before=inspect_database(source);after=inspect_database(destination)
    if before!=after:raise ValueError('Database content differs after copying: '+str(source))
    return dict(tables=after,sha256=sha(destination),bytes=destination.stat().st_size)

def plan(project=PROJECT,central=None,cloud=None,old_inventory=None,stamp=None):
    project=Path(project).resolve();central=Path(central or data_root()).resolve();cloud=Path(cloud or backup_root()).resolve()
    old_inventory=Path(old_inventory or (local_appdata()/'OrderDataRecon'/'inventory')).resolve()
    stamp=stamp or datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')+'-'+uuid.uuid4().hex[:6]
    if central.is_relative_to(project):raise ValueError('Working data must be outside this OneDrive project')
    if (central/'storage.json').exists():raise ValueError('Central storage is already migrated. Use status or backup instead.')
    entries=[];seen=set()
    for platform in PLATFORMS:
        folder=project/platform/'data'
        if not folder.exists():continue
        for source in sorted(folder.rglob('*')):
            if not source.is_file() or source.suffix.lower() not in ('.sqlite3','.sqlite','.db'):continue
            relative=source.relative_to(folder);kind='working' if platform!='inventory' and (relative.as_posix() in (platform+'.sqlite3',platform+'-accounts.sqlite3') or relative.parts[0]=='accounts') else 'archive'
            is_backup='backups' in relative.parts
            destination=central/platform/relative if kind=='working' else cloud/'legacy'/stamp/source.relative_to(project) if is_backup else central/'archive'/'project'/source.relative_to(project)
            entries.append(dict(source=str(source.resolve()),destination=str(destination.resolve()),kind='cloud-backup' if is_backup else kind,bytes=source.stat().st_size));seen.add(source.resolve())
    if old_inventory.exists():
        for source in sorted(old_inventory.rglob('*')):
            if not source.is_file() or source.suffix.lower() not in ('.sqlite3','.sqlite','.db'):continue
            destination=central/'inventory'/'inventory.sqlite3' if source.name=='inventory.sqlite3' and source.parent==old_inventory else central/'archive'/'old-inventory'/source.relative_to(old_inventory)
            entries.append(dict(source=str(source.resolve()),destination=str(destination.resolve()),kind='working' if destination==central/'inventory'/'inventory.sqlite3' else 'archive',bytes=source.stat().st_size));seen.add(source.resolve())
    folder=project/'data'
    if folder.exists():
        for source in sorted(folder.rglob('*')):
            if not source.is_file() or source.suffix.lower() not in ('.sqlite3','.sqlite','.db') or source.resolve() in seen or source.resolve().is_relative_to(cloud):continue
            entries.append(dict(source=str(source.resolve()),destination=str(cloud/'legacy'/stamp/source.relative_to(project)),kind='cloud-backup',bytes=source.stat().st_size))
    for item in entries:
        src=Path(item['source']);dst=Path(item['destination'])
        if not (src.is_relative_to(project) or src.is_relative_to(old_inventory)):raise ValueError('Unexpected source')
        contained(dst,cloud if item['kind']=='cloud-backup' else central)
        if dst.exists():raise ValueError('Destination already exists; refusing to overwrite: '+str(dst))
    return dict(central=str(central),cloud=str(cloud),project=str(project),old_inventory=str(old_inventory),stamp=stamp,files=entries)

def migrate(spec):
    central=Path(spec['central']);cloud=Path(spec['cloud']);project=Path(spec['project']);old_inventory=Path(spec['old_inventory'])
    working=[r for r in spec['files'] if r['kind']=='working'];required={p for p in PLATFORMS}
    present={Path(r['destination']).parent.name for r in working if Path(r['destination']).stem in PLATFORMS}
    if not required<=present:raise ValueError('Missing application database(s): '+', '.join(required-present))
    verified={};migration_backup=cloud/'migration'/spec['stamp'];stage=central/('.staging-'+spec['stamp'])
    # All working copies and recovery snapshots must verify before any old file moves.
    for item in working:
        destination=contained(item['destination'],central)
        staged=contained(stage/destination.relative_to(central),central)
        verified[str(destination.relative_to(central))]=verified_snapshot(item['source'],staged)
        recovery=contained(migration_backup/destination.relative_to(central),cloud)
        verified_snapshot(staged,recovery)
        print('Verified working database:',destination.relative_to(central),flush=True)
    for item in working:
        destination=contained(item['destination'],central);destination.parent.mkdir(parents=True,exist_ok=True)
        if destination.exists():raise ValueError('Refusing to replace existing working data')
        (stage/destination.relative_to(central)).replace(destination)
    manifest=dict(version=1,migrated_at=datetime.now(timezone.utc).isoformat(),files=verified,backup=str(migration_backup))
    central.mkdir(parents=True,exist_ok=True);(central/'storage.json').write_text(json.dumps(manifest,indent=2),encoding='utf-8')
    migration_backup.mkdir(parents=True,exist_ok=True);(migration_backup/'manifest.json').write_text(json.dumps(manifest,indent=2),encoding='utf-8')
    moved=[]
    for item in spec['files']:
        source=Path(item['source']).resolve()
        if item['kind']=='working':
            prefix=Path('old-inventory')/source.relative_to(old_inventory) if source.is_relative_to(old_inventory) else Path('project')/source.relative_to(project)
            destination=central/'archive'/'migrated-originals'/spec['stamp']/prefix
        else:destination=Path(item['destination'])
        contained(destination,cloud if item['kind']=='cloud-backup' else central)
        destination.parent.mkdir(parents=True,exist_ok=True)
        source_hash=sha(source)
        shutil.move(str(source),str(destination))
        if sha(destination)!=source_hash:raise ValueError('File hash changed during archive move')
        for suffix in ('-wal','-shm','-journal'):
            sidecar=Path(str(source)+suffix)
            if sidecar.exists():shutil.move(str(sidecar),str(destination)+suffix)
        metadata=source.with_suffix('.json')
        if metadata.exists() and item['kind']=='cloud-backup':shutil.move(str(metadata),str(destination.with_suffix('.json')))
        moved.append(dict(source=str(source),archived_as=str(destination)))
    (central/'migration-history.json').write_text(json.dumps(moved,indent=2),encoding='utf-8')
    for platform in PLATFORMS:
        folder=project/platform/'data';folder.mkdir(parents=True,exist_ok=True)
        (folder/'DATABASES_MOVED.txt').write_text('Working databases moved to:\n'+str(central/platform)+'\n\nCompleted backups:\n'+str(cloud)+'\n',encoding='utf-8')
    return manifest

def full_backup(central=None,cloud=None):
    central=Path(central or data_root()).resolve();cloud=Path(cloud or backup_root()).resolve()
    stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')+'-'+uuid.uuid4().hex[:6];target=cloud/'all-databases'/stamp;files={}
    for platform in PLATFORMS:
        folder=central/platform
        if not folder.exists():continue
        for source in sorted(folder.rglob('*.sqlite3')):
            relative=source.relative_to(central);files[str(relative)]=verified_snapshot(source,contained(target/relative,cloud))
    if not files:raise ValueError('No centralized working databases found')
    target.mkdir(parents=True,exist_ok=True);(target/'manifest.json').write_text(json.dumps(dict(created_at=datetime.now(timezone.utc).isoformat(),files=files,remote_sync_verified=False),indent=2),encoding='utf-8')
    return dict(directory=str(target),databases=len(files),verified=True,remote_sync_verified=False)

def stop_local_apps(include_running_team=False):
    # Only an already-running, authenticated team service may be included.
    team_headers={};ports=[(8775,'/api/accounts'),(8770,'/api/accounts'),(8765,'/api/accounts'),(8780,'/api/meta')]
    http=build_opener(ProxyHandler({}))
    with socket.socket() as probe:
        if probe.connect_ex(('127.0.0.1',8766))==0:
            if not include_running_team:raise ValueError('Meesho team server is running. Verify its current access settings before including it in migration.')
            value=json.loads((PROJECT/'meesho/data/team-access.json').read_text())
            encoded=base64.b64encode((value['username']+':'+value['password']).encode()).decode()
            team_headers={'Authorization':'Basic '+encoded}
            with http.open(Request('http://127.0.0.1:8766/api/team/status',headers=team_headers),timeout=15) as r:
                if json.load(r).get('team_mode') is not True:raise ValueError('Unexpected service on the team port')
            ports.insert(0,(8766,'/api/accounts'))
    active=[]
    for port,route in ports:
        with socket.socket() as probe:
            if probe.connect_ex(('127.0.0.1',port))!=0:continue
        headers=team_headers if port==8766 else {}
        with http.open(Request(f'http://127.0.0.1:{port}'+route,headers=headers),timeout=15) as r:json.load(r)
        endpoint='/api/team/stop' if port==8766 else '/api/stop'
        with http.open(Request(f'http://127.0.0.1:{port}'+endpoint,data=b'{}',headers=headers|{'Content-Type':'application/json'}),timeout=15) as r:
            if not json.load(r).get('stopped'):raise ValueError('Server did not confirm shutdown')
        for _ in range(60):
            with socket.socket() as probe:
                if probe.connect_ex(('127.0.0.1',port))!=0:break
            time.sleep(.2)
        else:raise ValueError('Server is still running: '+str(port))
        active.append(port)
    return active

def main():
    parser=argparse.ArgumentParser();parser.add_argument('action',choices=['status','plan','migrate','backup']);parser.add_argument('--apply',action='store_true');parser.add_argument('--include-running-team',action='store_true');args=parser.parse_args()
    if args.action=='status':
        print(json.dumps(dict(working_root=str(data_root()),backup_root=str(backup_root()),databases=[str(p) for platform in PLATFORMS for p in (data_root()/platform).rglob('*.sqlite3')]),indent=2));return
    if args.action=='backup':print(json.dumps(full_backup(),indent=2));return
    spec=plan()
    if args.action=='plan' or not args.apply:
        print(json.dumps(spec,indent=2));return
    active=stop_local_apps(args.include_running_team)
    (PROJECT/'data'/'central-storage-services.json').write_text(json.dumps(dict(ports=active)),encoding='utf-8')
    print('Stopped existing application ports:',active,flush=True)
    # Regenerate after shutdown so no final write or scheduled snapshot is omitted.
    spec=plan(stamp=spec['stamp']);result=migrate(spec)
    print(json.dumps(dict(migrated=len(result['files']),working_root=spec['central'],backup_root=spec['cloud']),indent=2))

if __name__=='__main__':main()
