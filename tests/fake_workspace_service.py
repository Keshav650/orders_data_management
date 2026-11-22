"""Disposable HTTP app used only in the hub's process lifecycle test."""
import argparse,json,threading
from pathlib import Path
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
parser=argparse.ArgumentParser();parser.add_argument('--port',type=int);parser.add_argument('--host',default='127.0.0.1');args=parser.parse_args();key=Path(__file__).resolve().parent.name
class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def do_GET(self):
        value=dict(app='inventory-workspace') if key=='inventory' else [dict(id=key+'-main')]
        payload=json.dumps(value).encode();self.send_response(200);self.send_header('Content-Length',str(len(payload)));self.end_headers();self.wfile.write(payload)
    def do_POST(self):
        self.rfile.read(int(self.headers.get('Content-Length',0)));payload=b'{"stopped":true}';self.send_response(200);self.send_header('Content-Length',str(len(payload)));self.end_headers();self.wfile.write(payload);threading.Thread(target=self.server.shutdown,daemon=True).start()
server=ThreadingHTTPServer(('127.0.0.1',args.port),Handler)
try:server.serve_forever()
finally:server.server_close()
