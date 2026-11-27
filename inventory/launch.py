"""Start or stop the local inventory application without a visible terminal helper."""
import argparse,json,os,subprocess,sys,time,webbrowser
from pathlib import Path
from urllib.request import build_opener,ProxyHandler,Request
from urllib.error import URLError
from http.client import RemoteDisconnected

ROOT=Path(__file__).resolve().parent;URL='http://127.0.0.1:8780';HTTP=build_opener(ProxyHandler({}))
def running():
    try:
        with HTTP.open(URL+'/api/meta',timeout=2) as r:
            if json.load(r).get('app')!='inventory-workspace':raise RuntimeError('Port 8780 belongs to another app')
        return True
    except URLError as exc:
        if isinstance(exc.reason,(ConnectionRefusedError,TimeoutError)):return False
        raise
    except (ConnectionResetError,RemoteDisconnected,TimeoutError):return False
def main():
    parser=argparse.ArgumentParser();parser.add_argument('--stop',action='store_true');parser.add_argument('--no-browser',action='store_true');args=parser.parse_args()
    active=running()
    if args.stop:
        if active:
            with HTTP.open(Request(URL+'/api/stop',data=b'{}',headers={'Content-Type':'application/json'}),timeout=5):pass
            for _ in range(40):
                time.sleep(.2)
                if not running():break
            else:raise RuntimeError('Server has not stopped yet')
        print('Stock & Accounts stopped. Saved data is preserved.');return
    if not active:
        (ROOT/'data').mkdir(exist_ok=True)
        kwargs=dict(cwd=ROOT,stdin=subprocess.DEVNULL)
        if os.name=='nt':kwargs['creationflags']=subprocess.CREATE_NO_WINDOW
        else:kwargs['start_new_session']=True
        with (ROOT/'data/server.log').open('ab') as log:child=subprocess.Popen([sys.executable,str(ROOT/'app.py')],stdout=log,stderr=log,**kwargs)
        for _ in range(60):
            if running():break
            if child.poll() is not None:raise RuntimeError('Startup failed. See inventory/data/server.log')
            time.sleep(.2)
        else:raise RuntimeError('Startup timed out. See inventory/data/server.log')
    print('Stock & Accounts: '+URL)
    if not args.no_browser:webbrowser.open(URL)
if __name__=='__main__':main()
