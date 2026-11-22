"""One launcher for the hub and four localhost applications."""
import argparse,json,os,socket,subprocess,sys,time,webbrowser
from urllib.request import Request,build_opener,ProxyHandler
from urllib.error import URLError
from data_paths import PROJECT,data_root
URL='http://127.0.0.1:8790';HTTP=build_opener(ProxyHandler({}))
def metadata():
    try:
        with HTTP.open(URL+'/api/meta',timeout=3) as response:value=json.load(response)
        if value.get('app')!='business-workspace':raise RuntimeError('Port 8790 belongs to another app; it was left untouched')
        return value
    except (URLError,OSError,ValueError):
        with socket.socket() as s:
            s.settimeout(.3)
            if s.connect_ex(('127.0.0.1',8790))==0:raise RuntimeError('Port 8790 is busy or not responding; it was left untouched')
        return None
def post(path,value,meta):
    request=Request(URL+path,data=json.dumps(value).encode(),headers={'Content-Type':'application/json','X-Workspace-Token':meta['token']})
    with HTTP.open(request,timeout=30) as response:return json.load(response)
def main():
    parser=argparse.ArgumentParser();parser.add_argument('--no-browser',action='store_true');parser.add_argument('--wait',action='store_true');parser.add_argument('--stop',action='store_true');args=parser.parse_args()
    meta=metadata()
    if args.stop:
        if meta:post('/api/stop',dict(stop_apps=True),meta)
        print('Local workspace stopped. Meesho team mode is unchanged.');return
    if not meta:
        folder=data_root()/'logs';folder.mkdir(parents=True,exist_ok=True)
        kwargs=dict(cwd=PROJECT,stdin=subprocess.DEVNULL,start_new_session=os.name!='nt')
        if os.name=='nt':kwargs['creationflags']=subprocess.CREATE_NO_WINDOW
        with (folder/'workspace.log').open('ab') as log:child=subprocess.Popen([sys.executable,str(PROJECT/'workspace_hub.py')],stdout=log,stderr=log,**kwargs)
        for _ in range(60):
            meta=metadata()
            if meta:break
            if child.poll() is not None:raise RuntimeError('Workspace failed to start. Check '+str(folder/'workspace.log'))
            time.sleep(.2)
        else:raise RuntimeError('Workspace startup timed out')
    if not args.no_browser:webbrowser.open(URL)
    print('Business Workspace: '+URL,flush=True)
if __name__=='__main__':main()
