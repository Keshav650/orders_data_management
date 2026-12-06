"""Runs in a fresh process so marketplace modules cannot collide."""
import base64,csv,io,json,sqlite3,sys,tempfile,threading,zipfile
from pathlib import Path
from urllib.request import Request,build_opener,ProxyHandler
from urllib.error import HTTPError
root=Path(__file__).resolve().parent.parent;platform=sys.argv[1];sys.path.insert(0,str(root/platform));sys.path.insert(1,str(root))
from app import make_server
http=build_opener(ProxyHandler({}))
with tempfile.TemporaryDirectory() as folder:
    path=Path(folder)/(platform+'.sqlite3');server=make_server(path,0);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start();url=f'http://127.0.0.1:{server.server_port}'
    def call(route,body=None,account=None):
        headers={}
        if account:headers['X-Selling-Account']=account
        if body is not None:headers['Content-Type']='application/json'
        with http.open(Request(url+route,data=None if body is None else json.dumps(body).encode(),headers=headers),timeout=20) as r:return json.load(r)
    try:
        main=platform+'-main';assert call('/api/accounts')[0]['id']==main
        second=call('/api/accounts/create',dict(name='Second seller'))['id']
        assert call('/api/products',account=second)==[]
        for route in ('/account-panel.js','/account-panel.css'):
            with http.open(url+route) as r:assert r.status==200
        if platform=='flipkart':
            headers=['order_item_id','order_id','order_date','order_item_status','sku','product_title','quantity'];row=['100','OD100','2026-01-01','DELIVERED','A','A',1]
        elif platform=='amazon':
            headers=['amazon-order-id','order-item-id','purchase-date','order-status','sku','quantity','item-price'];row=['OD100','100','2026-01-01','Shipped','A',1,'100']
        else:
            headers=['Sub Order No','Order Date','SKU','Quantity','Reason for Credit Entry','Supplier Listed Price (Incl. GST + Commission)'];row=['100','2026-01-01','A',1,'DELIVERED','100']
        out=io.StringIO();w=csv.writer(out);w.writerow(headers);w.writerow(row);encoded=base64.b64encode(out.getvalue().encode()).decode()
        body=dict(name='orders.csv',kind='orders',**({'data':encoded} if platform=='flipkart' else {'payload':encoded}))
        preview=call('/api/import/preview',body,main);token=preview['token'];commit=dict(token=token) if platform=='flipkart' else dict(tokens=[token])
        try:call('/api/import/commit',commit,second);raise AssertionError('Cross-account preview was accepted')
        except HTTPError as e:assert e.code==400;e.close()
        if platform!='meesho':
            assert preview['account_check']['requires_confirmation']
            try:call('/api/import/commit',commit,main);raise AssertionError('Unverified upload was saved without confirmation')
            except HTTPError as e:assert e.code==400;e.close()
            commit['confirm_account']=True
        call('/api/import/commit',commit,main)
        preview=call('/api/import/preview',body,second);token=preview['token']
        if platform!='meesho':
            assert any('exact file' in warning for warning in preview['account_check']['warnings'])
        call('/api/import/commit',dict(token=token,confirm_account=True) if platform=='flipkart' else dict(tokens=[token],confirm_account=True),second)
        for account,cost in ((main,'100'),(second,'200')):
            if platform=='flipkart':call('/api/product',dict(sku='A',cost=cost,packaging='5'),account)
            else:call('/api/products',dict(updates=[dict(sku='A',cost=cost,packaging='5')],effective_date='0001-01-01'),account)
            report=call('/api/report?mode=custom&start=2026-01-01&end=2026-01-31&as_of=2026-02-01',account=account)
            assert len(report['orders'])==1
        assert call('/api/products',account=main)[0]['cost']!=call('/api/products',account=second)[0]['cost']
        with http.open(url+'/api/backup?account='+second) as r:
            assert second in r.headers['Content-Disposition'];backup=Path(folder)/'backup.sqlite3';backup.write_bytes(r.read())
        db=sqlite3.connect(backup);table='fk_orders' if platform=='flipkart' else 'orders' if platform=='amazon' else 'order_events';assert db.execute('SELECT COUNT(*) FROM '+table).fetchone()[0]==1;db.close()
        try:call('/api/products?account='+main,account=second);raise AssertionError('Account mismatch accepted')
        except HTTPError as e:assert e.code==400;e.close()
        call('/api/accounts/rename',dict(id=second,name='Renamed seller'));assert any(a['id']==second and a['name']=='Renamed seller' for a in call('/api/accounts'))
        with http.open(url+'/api/accounts/backup') as response:archive=zipfile.ZipFile(io.BytesIO(response.read()))
        manifest=json.loads(archive.read('manifest.json'));assert len(manifest['accounts'])==2
        assert any(a['id']==second and a['name']=='Renamed seller' for a in manifest['accounts'])
        assert 'accounts.sqlite3' in archive.namelist();archive.close()
        print(platform+': account data, same IDs/SKUs, previews, costs, backups and rename isolation passed')
    finally:server.shutdown();server.server_close();thread.join()
