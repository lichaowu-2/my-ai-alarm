import hmac
import json
import os
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from model import ROOT


def allowed(headers,port,token,write):
    host = headers.get("Host")
    if host not in (f"127.0.0.1:{port}",f"localhost:{port}"):
        return False
    if not write:
        return True
    if "Origin" in headers:
        return headers["Origin"]=="http://"+host
    return secrets.compare_digest(headers.get("X-Token","").encode(),token.encode())


def proof(token,nonce):
    return hmac.new(token.encode(),nonce.encode(),"sha256").hexdigest()


def server(app):
    port = app.c["port"]
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):
            pass

        def reply(self,value,status=200,html=False):
            body = value if html else json.dumps(value).encode()
            self.send_response(status)
            self.send_header("Content-Type",("text/html" if html else "application/json")+"; charset=utf-8")
            self.send_header("X-Frame-Options","DENY")
            self.send_header("Content-Security-Policy","frame-ancestors 'none'")
            self.send_header("Cache-Control","no-store")
            self.send_header("Content-Length",str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def drain(self,limit=1<<20):
            """Read a refused body, or Windows resets the connection before the reply arrives."""
            try:
                left = min(int(self.headers.get("Content-Length","0")),limit)
            except ValueError:
                return
            self.connection.settimeout(2)
            while left>0:
                block = self.rfile.read1(min(left,65536))
                if not block:
                    break
                left -= len(block)

        def do_GET(self):
            if not allowed(self.headers,port,app.token,False):
                return self.reply({},403)
            if self.path=="/":
                return self.reply((ROOT/"index.html").read_bytes(),html=True)
            if self.path.startswith("/hello?"):  # shows the command line who we are before it sends the token
                return self.reply({"proof":proof(app.token,self.path[7:])})
            if self.path!="/state":
                return self.reply({},404)
            try:
                self.reply(app.dispatch({"op":"status"}))
            except Exception as e:
                self.reply({"error":str(e)},503)

        def do_POST(self):
            if self.path!="/action" or not allowed(self.headers,port,app.token,True):
                self.drain()
                return self.reply({},403)
            try:
                self.connection.settimeout(2)
                size = int(self.headers["Content-Length"])
                if not 0<size<=65536:
                    self.drain()
                    raise ValueError("invalid length")
                p = json.loads(self.rfile.read(size))
                self.reply(app.dispatch(p))
            except Exception as e:
                self.reply({"error":str(e)},409 if str(e)=="stale" else 400)
    class Server(ThreadingHTTPServer):
        # on Windows address reuse lets two programs share a port, so Stop could reach the wrong one
        allow_reuse_address = os.name != "nt"
    return Server(("127.0.0.1",port),Handler)
