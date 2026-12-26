"""In-memory protocol tests. No listening server."""
from pathlib import Path
import io, json, sys, tempfile, types, uuid
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from host import Handler, Store

class Wire:
    def __init__(self, packet):
        self.data=io.BytesIO(packet)
        self.output=bytearray()
    def makefile(self,*a): return self.data
    def settimeout(self,*a): pass
    def sendall(self,data): self.output.extend(data)

def post(path,payload,expected,origin="http://test.invalid",key="simulation"):
    data=json.dumps(payload).encode()
    request=(f"POST {path} HTTP/1.0\r\nHost: test.invalid\r\nOrigin: {origin}\r\n"
             f"X-Host-Key: {key}\r\nContent-Type: application/json\r\nContent-Length: {len(data)}\r\n\r\n")
    w=Wire(request.encode()+data)
    Handler(w,("synthetic",0),server)
    head,body=bytes(w.output).split(b"\r\n\r\n",1)
    if int(head.split()[1])!=expected: raise RuntimeError('protocol status')
    return json.loads(body)
with tempfile.TemporaryDirectory() as folder:
    server=types.SimpleNamespace(authority='test.invalid',key='simulation',store=Store(folder))
    post('/state',{},403,key="wrong")
    post('/state',{},403,origin="http://other.invalid")
    post('/unknown',{},404)
    s=post('/state',{},200)
    m=dict(thread=s["thread"],revision=0,id=str(uuid.uuid4()),text="记住暗号：花瓣")
    first=post("/send",m,200)
    if first!=post("/send",m,200):raise RuntimeError("duplicate")
    post("/send",dict(m,id=str(uuid.uuid4())),409)
    post("/send",dict(m,token="fake"),400)
    print("PASS: in-memory HTTP handler, origin, session, route, replay, revision, unexpected field")
