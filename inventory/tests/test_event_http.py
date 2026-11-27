"""Real save-button API -> transactional outbox -> isolated stock worker."""
import base64
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from urllib.error import URLError
from urllib.request import build_opener,ProxyHandler,Request
from core import connect,save_product,save_listing,post_stock,snapshot,today
from marketplace_stock import configure_automation


class ImportEventHttpTests(unittest.TestCase):
    def test_meesho_save_updates_stock_with_no_stock_server_and_reimport_is_safe(self):
        project=Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);stock=root/'inventory/inventory.sqlite3';when=today()
            with closing(connect(stock)) as db:
                pid=save_product(db,dict(sku='TEST',name='Test',unit='piece'))
                post_stock(db,dict(kind='opening',request_id='OPEN',reference='OPEN',occurred_on=when,items=[dict(product_id=pid,quantity=20,unit_cost='100')]))
                save_listing(db,dict(account_id='meesho-main',seller_sku='sc-6 (pack of 2)',components=[dict(product_id=pid,units=2)]))
                configure_automation(db,dict(enabled=True,start_on=when))
            with socket.socket() as listener:listener.bind(('127.0.0.1',0));port=listener.getsockname()[1]
            env=dict(os.environ,ORDER_RECON_DATA_DIR=str(root),INVENTORY_BACKUP_DIR=str(root/'backups'))
            options=dict(cwd=project/'meesho',env=env,stdin=subprocess.DEVNULL)
            if os.name=='nt':options['creationflags']=subprocess.CREATE_NO_WINDOW
            with (root/'server.log').open('wb') as log:
                process=subprocess.Popen([sys.executable,str(project/'meesho/app.py'),'--port',str(port)],stdout=log,stderr=log,**options)
                http=build_opener(ProxyHandler({}));base='http://127.0.0.1:'+str(port)
                def post(path,value):
                    with http.open(Request(base+path,data=json.dumps(value).encode(),headers={'Content-Type':'application/json'}),timeout=30) as response:return json.load(response)
                try:
                    for _ in range(80):
                        try:
                            with http.open(base+'/api/accounts',timeout=1):break
                        except (URLError,OSError):
                            if process.poll() is not None:raise AssertionError('Fixture server failed to start')
                            time.sleep(.1)
                    else:self.fail('Fixture server startup timed out')
                    def upload(status):
                        content=f'Sub Order No,Order Date,SKU,Quantity,Reason for Credit Entry\n999999999999999999_1,{when},SC-6 (PACK OF 2),1,{status}\n'.encode()
                        preview=post('/api/import/preview',dict(name='orders.csv',kind='orders',payload=base64.b64encode(content).decode()))
                        return post('/api/import/commit',dict(tokens=[preview['token']]))
                    result=upload('READY_TO_SHIP');self.assertEqual(result['stock']['state'],'updated',result)
                    with closing(connect(stock)) as db:self.assertEqual(snapshot(db)['products'][0]['reserved'],2)
                    result=upload('SHIPPED');self.assertEqual(result['stock']['changed'],1,result)
                    with closing(connect(stock)) as db:
                        p=snapshot(db)['products'][0];self.assertEqual((p['sellable'],p['reserved']),(18,0))
                    result=upload('SHIPPED');self.assertEqual(result['stock']['changed'],0,result)
                    with closing(connect(stock)) as db:self.assertEqual(snapshot(db)['products'][0]['sellable'],18)
                finally:
                    if process.poll() is None:
                        try:post('/api/stop',{})
                        except (OSError,URLError):process.terminate()
                    try:process.wait(timeout=10)
                    except subprocess.TimeoutExpired:process.kill();process.wait(timeout=5)


if __name__=='__main__':unittest.main()
