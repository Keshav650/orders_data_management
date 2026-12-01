import json
import socket
import tempfile
import threading
import time
import unittest
import io
import zipfile
import sqlite3
from pathlib import Path
from unittest.mock import Mock,patch
from urllib.request import Request,build_opener,ProxyHandler
from urllib.error import HTTPError
import workspace_hub as hub
import launch_all

class LauncherTests(unittest.TestCase):
    def test_panel_open_does_not_start_apps(self):
        with patch('sys.argv',['launch_all.py','--no-browser']),patch.object(launch_all,'metadata',return_value={'app':'business-workspace'}),patch.object(launch_all,'post') as post:
            launch_all.main();post.assert_not_called()

class ServiceTests(unittest.TestCase):
    def test_running_apps_are_reused_and_unknown_ports_not_replaced(self):
        manager=hub.Services()
        with patch.object(manager,'probe',return_value=dict(state='running')),patch('workspace_hub.subprocess.Popen') as spawn:
            manager._start_one('amazon');spawn.assert_not_called()
        with patch.object(manager,'probe',return_value=dict(state='conflict',message='Other service')),patch('workspace_hub.subprocess.Popen') as spawn:
            manager._start_one('amazon');spawn.assert_not_called();self.assertEqual(manager.errors['amazon'],'Other service')
        with self.assertRaises(ValueError):manager.start(['arbitrary-script'])
        self.assertNotIn(8766,[s['port'] for s in hub.SERVICES.values()])
    def test_existing_starting_child_is_reused(self):
        manager=hub.Services();child=Mock();child.poll.return_value=None;manager.children['amazon']=child
        with patch.object(manager,'probe',side_effect=[dict(state='stopped'),dict(state='running')]),patch('workspace_hub.check_default'),patch('workspace_hub.subprocess.Popen') as spawn:
            manager._start_one('amazon');spawn.assert_not_called()
    def test_start_all_stop_all_process_lifecycle(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);configs={}
            for key,config in hub.SERVICES.items():
                with socket.socket() as s:s.bind(('127.0.0.1',0));port=s.getsockname()[1]
                configs[key]=dict(config,port=port);(root/key).mkdir();(root/key/'app.py').write_bytes((Path(__file__).parent/'fake_workspace_service.py').read_bytes())
            with patch.dict(hub.SERVICES,configs,clear=True),patch('workspace_hub.check_default'),patch('workspace_hub.data_root',return_value=root/'data'):
                manager=hub.Services(root,timeout=10)
                try:
                    manager.start();deadline=time.monotonic()+15
                    while manager.starting and time.monotonic()<deadline:time.sleep(.1)
                    self.assertTrue(all(s['state']=='running' for s in manager.status()['services']),manager.errors)
                    pids={k:v.pid for k,v in manager.children.items()};manager.start()
                    while manager.starting and time.monotonic()<deadline:time.sleep(.1)
                    self.assertEqual(pids,{k:v.pid for k,v in manager.children.items()})
                    result=manager.stop_apps(['amazon']);self.assertEqual(result['stopped'],['amazon'])
                    manager.children['amazon'].wait(timeout=8)
                    self.assertTrue(all(manager.probe(k)['state']=='running' for k in ('flipkart','meesho','inventory')))
                    result=manager.stop_apps();self.assertEqual(len(result['stopped']),3);self.assertEqual(result['errors'],{})
                    for child in manager.children.values():child.wait(timeout=8)
                finally:
                    for child in manager.children.values():
                        if child.poll() is None:child.terminate();child.wait(timeout=8)

class HubHttpTests(unittest.TestCase):
    def test_workspace_backups_do_not_require_running_apps(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);central=root/'data';cloud=root/'backups';path=central/'inventory/inventory.sqlite3';path.parent.mkdir(parents=True)
            with sqlite3.connect(path) as db:db.execute('CREATE TABLE example(value TEXT)');db.execute("INSERT INTO example VALUES ('saved')")
            db.close()
            from manage_data import full_backup
            result=full_backup(central,cloud)
            with patch('workspace_hub.backup_root',return_value=cloud),patch('workspace_hub.database',return_value=path):
                status=hub.backup_status();self.assertEqual(status['latest']['databases'],1)
                content,filename=hub.backup_archive()
                self.assertRegex(filename,r'^workspace-backup-\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}-IST\.zip$')
                with zipfile.ZipFile(io.BytesIO(content)) as archive:
                    self.assertIn('inventory/inventory.sqlite3',archive.namelist());self.assertIn('manifest.json',archive.namelist())
                snapshot=hub.stock_backups().create();self.assertTrue(snapshot['ok'])
                self.assertTrue(hub.backup_status()['stock']['ok'])
                manifest=Path(result['directory'])/'manifest.json';value=json.loads(manifest.read_text());value['files']={'../../escape.sqlite3':{}};manifest.write_text(json.dumps(value))
                with self.assertRaises(ValueError):hub.backup_archive()

    def test_status_links_and_mutation_protection(self):
        manager=Mock();manager.status.return_value=dict(app='business-workspace',services=[]);manager.start.return_value=dict(starting=True);manager.stop_apps.return_value=dict(stopped=[],errors={})
        server=hub.make_server(0,manager);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start();http=build_opener(ProxyHandler({}));url=f'http://127.0.0.1:{server.server_port}'
        try:
            token=json.load(http.open(url+'/api/meta'))['token']
            for path in ('/','/app.js','/style.css','/api/status'):
                with http.open(url+path) as r:self.assertEqual(r.status,200)
            def post(token=None,origin=None):
                headers={'Content-Type':'application/json'}
                if token:headers['X-Workspace-Token']=token
                if origin:headers['Origin']=origin
                return http.open(Request(url+'/api/start',data=b'{}',headers=headers))
            with self.assertRaises(HTTPError) as error:post()
            self.assertEqual(error.exception.code,403);error.exception.close();manager.start.assert_not_called()
            with self.assertRaises(HTTPError) as error:post(token,'https://example.com')
            self.assertEqual(error.exception.code,403);error.exception.close()
            with post(token) as r:self.assertTrue(json.load(r)['starting'])
            manager.start.assert_called_once_with(None)
            with patch('workspace_hub.full_backup',return_value=dict(databases=4,verified=True)) as backup:
                with self.assertRaises(HTTPError) as error:http.open(Request(url+'/api/backup/all',data=b'{}',headers={'Content-Type':'application/json'}))
                self.assertEqual(error.exception.code,403);error.exception.close();backup.assert_not_called()
                with http.open(Request(url+'/api/backup/all',data=b'{}',headers={'Content-Type':'application/json','X-Workspace-Token':token})) as r:self.assertEqual(json.load(r)['databases'],4)
                backup.assert_called_once_with()
        finally:server.shutdown();server.server_close();thread.join()

if __name__=='__main__':unittest.main()
