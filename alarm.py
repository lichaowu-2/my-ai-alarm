import argparse
import http.client
import json
import os
import secrets
import sys
import time
import traceback
from contextlib import contextmanager, suppress

import platform_io as io
import web
from engine import Engine
from model import VERSION, Clock, Store, WORDS, DEFAULT, configuration, change, bad, require
from model import AlreadyRunning, UNCOPIED, upcoming, atomic, read_json
from sound import Audio, background, phrase


RETRY = 15  # seconds between attempts to open the page
CONTROLS = ("stop","snooze")
ANSWER = 10  # seconds a command waits for run
# files between a command and run while there is no page: each command has its own request.<number>
REQUESTS = (".json",".stop",".snooze")  # the last two are empty, for a disk too full to write the first


def commands(c):
    found = [(k,io.unusable(c[k])) for k in ("voice","phone_start","phone_stop") if c[k]]
    return ["✗ "+k+" — "+why for k,why in found if why]


def checks(c,state):
    results = io.probes()
    invalid = [x for g in c["phrases"] for x in g if bad(x)]
    if any(not any(x.strip() and not bad(x) for x in g) for g in c["phrases"]):
        invalid.append("empty phrase group")
    results["Phrases"] = (not invalid,"fix placeholders: "+repr(invalid))
    lines = []
    for name,(value,fix) in results.items():
        if value is None:
            lines.append(name+" — "+WORDS[c["language"]]["unknown"])
        else:
            lines.append(("✓ "+name) if value else ("✗ "+name+" — "+fix))
    lines.extend(commands(c))
    if c["phone_start"]:
        lines.append("Phone untested — try both commands manually")
    lines.append("Next: "+str(min((a["next"] for a in state["alarms"] if a["next"]),default="-")))
    return lines


def failed(c,state):
    return [x for x in checks(c,state) if x.startswith("✗")]


def note(home,error):
    text = time.strftime("%Y-%m-%d %H:%M:%S ")+"".join(
        traceback.format_exception(type(error),error,error.__traceback__))
    path = home/"error.log"
    try:
        old = path.read_bytes() if path.exists() else b""
        path.write_bytes((old+text.encode("utf8","replace"))[-100000:])
    except OSError:
        pass


class App:
    def __init__(self,store):
        self.store = store
        self.c = configuration(store.load("config.json",DEFAULT,configuration))
        self.token = store.load("token.json",secrets.token_hex(32))
        self.clock = Clock()
        self.audio = Audio(self.c,store)
        self.engine = Engine(self.c,self.clock,self.audio)
        self.warnings = []
        self.running = False
        self.trial = None
        self.handled = {}

    @contextmanager
    def data(self,keep=False):
        with io.exclusive(self.store.home/"data.lock",True), self.store.transaction(time.time(),keep) as s:
            yield s

    def state(self,s):
        now = time.time()
        rows = []
        for a in s["alarms"]:
            t,key = upcoming(self.clock,a,now)
            rows.append(dict(a,next=self.clock.local(t).isoformat(" ") if t else None,
                             remaining=int(t-now) if t else None,day=key))
        return dict(version=s["version"],running=self.running,alarms=rows,active=s["active"],
                    last=s["events"][-1] if s["events"] else None,missed=s["missed"],
                    words=self.engine.words,phone=bool(self.c["phone_start"]),
                    warnings=list(self.store.warnings)+self.warnings,fallback=self.audio.fallback)

    def dispatch(self,p,probe=True):
        op = p["op"]
        with self.data(op in CONTROLS) as s:
            if op in ("list","status"):
                return self.state(s)
            if op in CONTROLS:
                self.engine.control(s,op,p["token"])
                return {}
            if op=="dismiss":
                s["missed"]=[]
                return {}
            if op=="test":
                require(not s["active"] and (not self.trial or self.trial.done()),"busy")
                line = phrase(self.c,self.clock,dict(level=1,label=""),0,time.time())
                silent = p.get("silent",False)
                self.trial = self.audio.play("test",line,self.c["levels"][1],silent=silent)
                trial = self.trial
            else:
                change(s,p,time.time(),self.clock)
                state = self.state(s)
        if op=="test":
            try:
                require(trial.result(),"playback failed")
            finally:
                with self.data() as s:
                    if not s["active"] and not silent and self.trial is trial:
                        self.audio.stop().result()
            return {}
        uncopied = [x for x in list(self.store.warnings) if x.endswith(UNCOPIED)]
        if not probe:
            return dict(state,warnings=uncopied)
        self.warnings = failed(self.c,state)
        return dict(warnings=uncopied+self.warnings)

    def say(self,key,error=""):
        return self.engine.words[key].format(port=self.c["port"],error=error,config=self.store.home/"config.json")

    def page(self,quiet):
        """open the page, or return None: the alarm has to run without it"""
        try:
            httpd = web.server(self)
        except OSError as e:
            if not quiet:
                problem = OSError(self.say("port",e))
                problem.__cause__ = e
                print(problem,file=sys.stderr,flush=True)
                note(self.store.home,problem)
            return None
        background(httpd.serve_forever)
        print(f"http://127.0.0.1:{self.c['port']}/",flush=True)
        return httpd

    def requested(self):
        """do what the command line asks while there is no page: only run knows the
        current state, because it may be unable to save it. The request then disappears if it
        was done or is renamed if not, which works on a full disk as well"""
        fresh,self.engine.fresh = self.engine.fresh,False
        for path in self.files(REQUESTS):
            try:
                if path.name not in self.handled:  # not again if it could not be removed
                    try:
                        p = read_json(path) if path.suffix==".json" else {"op":path.suffix[1:]}
                    except ValueError:
                        p = {}
                    self.handled[path.name] = self.answer(p,path.with_suffix(".reply"),fresh)
                if self.handled[path.name]:
                    path.unlink()
                else:
                    os.replace(path,path.with_suffix(".refused"))
                del self.handled[path.name]
            except FileNotFoundError:  # the command no longer waits
                self.handled.pop(path.name,None)
                with suppress(OSError):
                    path.with_suffix(".reply").unlink()
            except OSError:
                pass

    def files(self,suffixes):
        try:
            names = os.listdir(self.store.home)
        except OSError:
            return []
        return [self.store.home/x for x in names if x.startswith("request.") and x.endswith(suffixes)]

    def answer(self,p,reply,fresh):
        try:
            op = p["op"]
            require(op!="test","unknown request")
            if op in CONTROLS:
                r = self.dispatch({"op":"status"})["active"]
                require(r,"no running alarm")
                # it was sent before this alarm began, so it was not meant for it
                require(not fresh,"an alarm has just begun and was left alone; run the command again if you mean that one")
                p["token"] = r["id"]
            result = self.dispatch(p,False)
            done = True
        except Exception as e:
            result = {"error":str(e)}
            done = False
        with suppress(OSError):
            atomic(reply,result)
        return done

    def clear(self):
        """a request nobody waits for any more must not stop a later alarm"""
        for path in self.files((".reply",".refused")):
            with suppress(OSError):
                path.unlink()
        for path in self.files(REQUESTS):
            with suppress(OSError):
                os.replace(path,path.with_suffix(".refused"))

    def run(self):
        self.clear()
        try:
            self.audio.volume.restore()
        except (OSError,ValueError) as e:
            note(self.store.home,e)
        self.audio.keep_tone()
        self.warnings = commands(self.c)
        if self.warnings:
            print(*self.warnings,sep="\n",file=sys.stderr)
        self.running = True
        httpd = self.page(False)
        tried = time.monotonic()
        logged = None
        try:
            while True:
                if not httpd and time.monotonic()-tried>=RETRY:
                    httpd = self.page(True)
                    tried = time.monotonic()
                self.requested()
                error = None
                try:
                    with self.data(True) as s:
                        self.engine.tick(s)
                    error = self.store.failure
                    if self.engine.fresh:  # at once, so that only what was sent before is refused
                        self.requested()
                except Exception as e:
                    error = e
                    print(e,file=sys.stderr)
                    self.engine.restart = True
                    time.sleep(1)
                kind = error and (type(error),getattr(error,"errno",None))
                if error and kind!=logged:
                    note(self.store.home,error)
                logged = kind
                time.sleep(.2)
        finally:
            if httpd:
                httpd.shutdown()
                httpd.server_close()
            self.audio.stop().result()


def parser():
    p = argparse.ArgumentParser(allow_abbrev=False)
    p.add_argument("--version",action="version",version=VERSION)
    sub = p.add_subparsers(dest="op",required=True)
    for op in "run autostart add edit remove list skip once stop snooze status check test devices".split():
        q = sub.add_parser(op,allow_abbrev=False)
        if op in ("remove","edit","skip","once"):
            q.add_argument("id",type=int)
        if op in ("add","edit","once"):
            q.add_argument("--at",required=op!="edit")
        if op in ("add","edit"):
            q.add_argument("--days",type=int,nargs="*")
            q.add_argument("--level",choices=["soft","normal","loud"])
            q.add_argument("--label")
            q.add_argument("--minutes",type=int)
            q.add_argument("--count",type=int)
            q.add_argument("--enabled",action=argparse.BooleanOptionalAction)
        if op=="once":
            q.add_argument("--date",required=True)
        if op=="autostart":
            q.add_argument("mode",choices=["on","off"])
        if op=="skip":
            q.add_argument("--undo",action="store_true")
        if op=="test":
            q.add_argument("--silent",action="store_true")
    return p


def answers(app):
    """is it our run on that port? Another program there must not be sent the token"""
    nonce = secrets.token_hex(16)
    conn = http.client.HTTPConnection("127.0.0.1",app.c["port"],timeout=2)
    try:
        conn.request("GET","/hello?"+nonce)
        reply = json.loads(conn.getresponse().read(1000))
        return secrets.compare_digest(reply["proof"],web.proof(app.token,nonce))
    except (OSError,ValueError,KeyError,TypeError,http.client.HTTPException):
        return False
    finally:
        conn.close()


def leave(app,p):
    """have run do it without the page: run looks for these files on every pass.
    Returns None if it was done but run could not write the reply"""
    path = app.store.home/("request."+secrets.token_hex(8)+".json")
    reply,refused = path.with_suffix(".reply"),path.with_suffix(".refused")
    try:
        try:
            atomic(path,p)
        except OSError as e:
            try:
                require(p["op"] in CONTROLS,app.say("not done"))
                path = path.with_suffix("."+p["op"])
                path.touch()
            except OSError:
                raise ValueError(app.say("not done")) from e
        end = time.monotonic()+ANSWER
        while os.path.exists(path):
            # run may have done it and stopped before it could say so
            require(time.monotonic()<end,app.say("not done" if p["op"]=="status" else "unclear"))
            time.sleep(.05)
        result = None
        with suppress(OSError,ValueError):
            result = read_json(reply)
        require(not os.path.exists(refused),(result or {}).get("error","request rejected"))
        return result
    finally:
        for x in (path,reply,refused):
            with suppress(OSError):
                x.unlink()


def remote(app,p):
    wait = dict(test=300,stop=10,snooze=10).get(p["op"],30)
    conn = http.client.HTTPConnection("127.0.0.1",app.c["port"],timeout=wait)
    try:
        conn.request("POST","/action",json.dumps(p),{"X-Token":app.token})
        response = conn.getresponse()
        result = json.loads(response.read())
        require(response.status==200,result.get("error","request rejected"))
        return result
    finally:
        conn.close()


def main(argv=None):
    args = vars(parser().parse_args(argv))
    op = args["op"]
    if op=="devices":
        print("default",*io.devices(),sep="\n")
        return
    if op=="autostart":
        require(io.startup(args["mode"]),"could not change login entry")
        return
    store = Store()
    try:
        serve(store,op,args)
    except AlreadyRunning:
        raise
    except Exception as e:
        if op=="run":  # started at login there is no console to read this from
            note(store.home,e)
        raise


def hold(path,wait=False):
    lock = io.exclusive(path,wait)
    try:
        lock.__enter__()
    except OSError:
        return None
    return lock


def release(lock):
    if lock:
        lock.__exit__(None,None,None)


def serve(store,op,args):
    """run.lock means that a run exists; command.lock is held by run and by each command while it works"""
    with io.exclusive(store.home/"data.lock",True):
        app = App(store)
    ask = False
    lock = alone = None
    try:
        if op=="run":
            alone = hold(store.home/"run.lock",.5)  # other commands touch it for an instant, see below
            if not alone:
                raise AlreadyRunning("already running")
            lock = hold(store.home/"command.lock")
            if not lock:
                print(app.say("wait"),flush=True)
                lock = hold(store.home/"command.lock",300)
                require(lock,"another alarm.py command did not end within five minutes, so run did not start")
            return app.run()
        lock = hold(store.home/"command.lock")
        page = not lock and answers(app)
        if not page:
            probe = hold(store.home/"run.lock",.1)
            release(probe)
            app.running = not probe
            if app.running and not lock:
                print(app.say("no page"),file=sys.stderr)
        if op=="test":
            require(page or lock,"cannot test now: close run first, or wait for the other command to end")
        files = not page and not lock and app.running
        if files and op in CONTROLS:
            leave(app,dict(op=op))
            return
        call = (lambda p: remote(app,p)) if page else (lambda p: leave(app,p)) if files else app.dispatch
        try:
            state = call({"op":"status"})
            require(state,app.say("not done"))
        except ValueError:
            if not files or op not in ("status","list","check"):
                raise
            print(app.say("from disk"),file=sys.stderr)
            state = app.dispatch({"op":"status"})
        if op in ("status","list"):
            state.pop("words")
            print(json.dumps(state if op=="status" else state["alarms"],ensure_ascii=False,indent=2))
            return
        if op=="check":
            print(*dict.fromkeys(state["warnings"]+checks(app.c,state)),sep="\n")
            if not page and not app.running:
                print(app.say("not running"))
            return
        if op in CONTROLS:
            r = state["active"]
            require(r and page,"no running alarm")
            args["token"] = r["id"]
        if op in ("add","edit"):
            fields = {k:v for k,v in args.items() if k not in ("op","id") and v is not None}
            if "level" in fields:
                fields["level"] = ["soft","normal","loud"].index(fields["level"])
            args = dict(op=op,id=args.get("id"),fields=fields)
        result = call(dict(args,version=state["version"]))
        if files:  # run leaves the slow checks to us
            result = result and dict(warnings=result["warnings"]+failed(app.c,result)) or {}
        for warning in result.get("warnings",[]):
            print(warning)
        if op in ("add","edit") and not page and not app.running:
            print(app.say("not running"))
        ask = op=="test" and not args["silent"]
    finally:
        release(lock)
        release(alone)
    if ask:  # asked after releasing the lock, so run can start meanwhile
        input(app.engine.words["heard"]+" ")


if __name__=="__main__":
    if hasattr(sys.stdout,"reconfigure"):
        sys.stdout.reconfigure(encoding="utf8")
    try:
        main()
    except KeyboardInterrupt:
        pass
    except (ValueError,KeyError,OSError,TypeError,http.client.HTTPException) as e:
        sys.exit(str(e))
