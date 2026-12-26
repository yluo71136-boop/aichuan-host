"""Optional Linux smoke test. Uses an externally installed Codex and a fake Responses peer.

Run in a disposable development environment. Accepts no prompts, URLs or credentials.
"""
from __future__ import annotations
import fcntl
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import select
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from host import Store, serve

PROMPTS = ("paper crane 73", "what was the previous phrase?")
ANSWERS = ("noted 821", "paper crane 73")
MODEL = "demo-offline"
ENV = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}


def check(ok, message="smoke test failed"):
    if not ok:
        raise RuntimeError(message)


def loopback_only(parent):
    check(os.readlink("/proc/self/ns/net") != parent)
    names = [s.split(":")[0].strip() for s in Path("/proc/net/dev").read_text().splitlines()[2:]]
    check(names == ["lo"], "an isolated network namespace is required")
    with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as sock:
        flags = fcntl.ioctl(sock,0x8913,struct.pack("16sH22x",b"lo",0))
        fcntl.ioctl(sock,0x8914,struct.pack("16sH22x",b"lo",struct.unpack("16sH22x",flags)[1]|1))


@contextmanager
def running(http):
    with http:
        runner=threading.Thread(target=http.serve_forever,kwargs={"poll_interval":0.05},daemon=True)
        runner.start()
        try:
            yield http
        finally:
            http.shutdown()
            runner.join()


class Simulated(BaseHTTPRequestHandler):
    def log_message(self, *args): pass

    def do_POST(self):
        i=len(self.server.received)
        self.server.received.append(False)
        length=int(self.headers.get("Content-Length",0))
        check(i < 2 and self.path=="/v1/responses" and 0<length<2_000_000)
        req=json.loads(self.rfile.read(length))
        data=json.dumps(req["input"])
        check(req["model"]==MODEL and req["stream"] is True and req["store"] is False)
        check(PROMPTS[i] in data)
        if i:
            check(PROMPTS[0] in data and ANSWERS[0] in data, "previous pair not resumed")
        text=ANSWERS[i]
        part=dict(type="output_text",text=text,annotations=[])
        item=dict(type="message",id="msg_"+str(i),role="assistant",status="completed",content=[part])
        done=dict(object="response",id="resp_"+str(i),model=MODEL,status="completed",output=[item],
                  usage=dict(input_tokens=8,output_tokens=2,total_tokens=10))
        events=[
            ("response.created",dict(response=dict(done,status="in_progress",output=[]))),
            ("response.output_item.added",dict(item=dict(item,status="in_progress",content=[]),output_index=0)),
            ("response.output_text.delta",dict(item_id=item["id"],output_index=0,content_index=0,delta=text)),
            ("response.output_item.done",dict(item=item,output_index=0)),
            ("response.completed",dict(response=done))]
        self.send_response(200)
        self.send_header("Content-Type","text/event-stream")
        self.end_headers()
        for n,(name,fields) in enumerate(events):
            line=json.dumps(dict(type=name,sequence_number=n,**fields))
            self.wfile.write(("event: "+name+"\ndata: "+line+"\n\n").encode())
        self.server.received[i]=True


class LocalProcess:
    """One fresh stdio process per turn. Only the fixed fixture can invoke it."""
    def __init__(self,exe,folder,peer):
        self.cwd=str(folder/"empty")
        self.refs=[]
        self.env=dict(ENV, HOME=str(folder), CODEX_HOME=str(folder/"state"),
                      TMPDIR=str(folder/"tmp"), DEMO_PLACEHOLDER="local-fixture")
        self.args=[exe,"app-server","--listen","stdio://"]
        config={"model_provider":"demo_peer","project_doc_max_bytes":0,
                "check_for_update_on_startup":False,"analytics.enabled":False,
                "feedback.enabled":False,"web_search":"disabled"}
        peer_config=dict(name="local demonstration",base_url=f"http://127.0.0.1:{peer.server_port}/v1",
                         requires_openai_auth=False,env_key="DEMO_PLACEHOLDER",wire_api="responses",
                         supports_websockets=False,request_max_retries=0,stream_max_retries=0)
        config.update({"model_providers.demo_peer."+k:v for k,v in peer_config.items()})
        for k,v in config.items():
            self.args+=["-c",k+"="+json.dumps(v)]

    def __call__(self,turn):
        i=len(self.refs)
        check(i<2 and turn.revision==i and turn.text==PROMPTS[i] and
              turn.prior_ref==(self.refs[0] if i else None))
        with subprocess.Popen(self.args,env=self.env,cwd=self.cwd,stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,bufsize=0) as proc:
            try:
                return self.exchange(proc,turn)
            finally:
                proc.stdin.close()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()

    def exchange(self,proc,turn):
        deadline=time.monotonic()+15
        buffer=bytearray()

        def send(method,fields,num=None):
            request=dict(method=method,params=fields)
            if num is not None:
                request["id"]=num
            proc.stdin.write(json.dumps(request).encode()+b"\n")

        def read():
            while b"\n" not in buffer:
                left=deadline-time.monotonic()
                check(left>0 and select.select([proc.stdout],[],[],left)[0],"no reply")
                packet=os.read(proc.stdout.fileno(),32768)
                check(packet and len(buffer)+len(packet)<2_000_000,"invalid frame")
                buffer.extend(packet)
            end=buffer.index(b"\n")
            obj=json.loads(buffer[:end])
            del buffer[:end+1]
            check(type(obj) is dict and "error" not in obj and
                  obj.get("method") not in ("error","model/rerouted","serverRequest/resolved"))
            if "method" in obj:
                check("id" not in obj,"server request not allowed")
            return obj

        def call(method,fields,num):
            send(method,fields,num)
            while True:
                obj=read()
                if "method" not in obj:
                    check(obj.get("id")==num)
                    return obj["result"]
                check(obj["method"] not in ("turn/completed","item/started","item/completed"))

        call("initialize",dict(clientInfo=dict(name="host_demo",title="Local test",version="1.0")),1)
        send("initialized",{})
        options=dict(model=MODEL,modelProvider="demo_peer",cwd=self.cwd,
                     sandbox="read-only",approvalPolicy="untrusted")
        if turn.prior_ref:
            options["threadId"]=turn.prior_ref
        result=call("thread/resume" if turn.prior_ref else "thread/start",options,2)
        tid=result["thread"]["id"]
        check(tid and (not turn.prior_ref or tid==turn.prior_ref))
        check(result["model"]==MODEL and result["modelProvider"]=="demo_peer")
        self.refs.append(tid)
        started=call("turn/start",dict(threadId=tid,input=[dict(type="text",text=turn.text)]),3)
        turn_id=started["turn"]["id"]
        answers=[]
        while True:
            obj=read()
            name=obj["method"]
            fields=obj.get("params",{})
            if name in ("item/started","item/completed"):
                check(fields["threadId"]==tid and fields["turnId"]==turn_id)
                item=fields["item"]
                check(item["type"] in ("userMessage","agentMessage","reasoning"))
                if name=="item/completed" and item["type"]=="agentMessage":
                    answers.append(item["text"])
            if name=="turn/completed":
                final=fields["turn"]
                check(fields["threadId"]==tid and final["id"]==turn_id and not final.get("error"))
                check(final["status"]=="completed" and answers==[ANSWERS[turn.revision]])
                return tid,answers[0]


def post(http,path,payload):
    c=HTTPConnection("127.0.0.1",http.server_port,timeout=22)
    try:
        c.request("POST",path,json.dumps(payload),headers={"Origin":"http://"+http.authority,
                  "X-Host-Key":http.key,"Content-Type":"application/json"})
        res=c.getresponse()
        check(res.status==200,"host rejected synthetic request")
        return json.loads(res.read())
    finally:
        c.close()


def run(exe):
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp, running(ThreadingHTTPServer(("127.0.0.1",0), Simulated)) as peer:
        home=Path(tmp)
        for d in ("state","empty","tmp"):
            (home/d).mkdir(mode=0o700)
        peer.received=[]
        driver=LocalProcess(exe,home,peer)
        for i,text in enumerate(PROMPTS):
            with running(serve(Store(home/"demo",turn_handler=driver))) as http:
                state=post(http,"/state",{})
                check(state["revision"]==i and not state["pending"])
                msg=dict(id=str(uuid.uuid4()),thread=state["thread"],text=text,revision=i)
                out=post(http,"/send",msg)
                check(out["last_id"]==msg["id"] and out["messages"][-1]["content"]==ANSWERS[i])
                check(out==post(http,"/send",msg) and driver.refs[i] not in json.dumps(out))
        check(peer.received==[True,True] and len(driver.refs)==2 and driver.refs[0]==driver.refs[1])
        print("PASS: HTTP + SQLite + two stdio processes + one resumed thread + two simulated replies, no replay.")


if __name__=="__main__":
    if len(sys.argv)==2 and Path(sys.argv[1]).is_absolute():
        exe=str(Path(sys.argv[1]).resolve(strict=True))
        cmd=["/usr/bin/unshare","-Urn",sys.executable,"-I","-B",str(Path(__file__).resolve()),exe,
             os.readlink("/proc/self/ns/net")]
        raise SystemExit(subprocess.call(cmd,env=ENV,timeout=55))
    if len(sys.argv)!=3 or not sys.flags.isolated or not os.path.isabs(sys.argv[1]):
        raise SystemExit("Run python3 -I -B checks/app_server.py /absolute/path/to/codex on Linux.")
    os.umask(0o077)
    loopback_only(sys.argv[2])
    run(sys.argv[1])
