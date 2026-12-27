import secrets
import threading
import time

import platform_io as io
from model import WORDS, occurrences, upcoming, require
from sound import background, phrase


class Engine:
    def __init__(self,c,clock,audio,now=time.time):
        self.c,self.clock,self.audio,self.now = c,clock,audio,now
        self.interval = c["interval_minutes"]*60
        self.playing = self.phone = self.pending = None
        self.phone_cancel = threading.Event()
        self.restart = True
        self.fresh = False  # an alarm has begun; alarm.py resets it
        self.words = WORDS[c["language"]]

    def log(self,s,r,reason):
        event = dict(id=r["id"],alarm=r["alarm"]["id"],due=r["due"],actual=r["actual"],
                     end=self.now(),reason=reason,rounds=r["log"],fallback=r.get("fallback",False))
        s["events"] = (s["events"]+[event])[-100:]

    def phone_stop(self):
        self.phone_cancel.set()
        self.phone = None
        return background(io.command,self.c["phone_stop"],"",self.c["timeout"])

    def finish(self,s,reason):
        r = s["active"]
        self.capture(r,ending=True)
        if self.c["phone_stop"] and (r["phase"]=="phone" or reason=="stopped"):
            self.phone_stop()
        self.audio.stop(reason=="stopped")
        self.playing = None
        self.log(s,r,reason)
        s["active"] = None

    def capture(self,r,ending=False):
        if not self.playing or not r["log"]:
            return
        r["fallback"] = bool(self.audio.fallback)
        if isinstance(self.audio.started,(int,float)):
            r["log"][-1]["started"] = self.audio.started
            if ending and (not self.playing.done() or
                           (not self.playing.exception() and self.playing.result())):
                r["actual"] = r["actual"] or self.audio.started
        if isinstance(self.audio.spoken,str):
            r["log"][-1]["spoken"] = self.audio.spoken

    def control(self,s,op,token):
        r = s["active"]
        require(r and r["id"]==token,"stale")
        if op=="stop":
            self.finish(s,"stopped")
            return
        require(op=="snooze" and r["phase"]!="sleep" and r["left"]>0,"snooze unavailable")
        if r["phase"]=="phone":
            self.phone_stop()
        self.capture(r,ending=True)
        self.audio.stop(restore=False)
        self.playing = None
        r["left"] -= 1
        if r["index"]>=r["limit"]:
            r["limit"] += 3
        r.update(phase="sleep",next=self.now()+60*r["alarm"]["minutes"],until=None)

    def begin(self,s,a,t,now,miss):
        r = dict(id=secrets.token_hex(12),alarm=a.copy(),due=t,actual=None,log=[],left=a["count"],
                 index=0,limit=self.c["rounds"],phase="computer",next=now,until=None)
        if now-t>120:
            self.log(s,r,"missed")
            miss.append(self.clock.local(t).strftime("%Y-%m-%d %H:%M"))
            return
        if s["active"]:
            self.finish(s,"replaced")
        self.playing = None
        s["active"] = r
        self.fresh = True
        if self.c["phone_start"]:
            self.audio.stop()
            self.phone_cancel = threading.Event()
            self.phone = background(io.command,self.c["phone_start"],"",self.c["timeout"],self.phone_cancel)
            r.update(phase="phone",next=now+self.c["phone_minutes"]*60)

    def tick(self,s):
        now = self.now()
        due = []
        miss = []
        for a in s["alarms"]:
            start = min(now,s["cursor"])
            due.extend((t,a["id"],key,a) for t,key in occurrences(self.clock,a,start,now))
            if a["skip"] and self.clock.stamp(a["skip"],a["changes"].get(a["skip"],a["at"]))<=now:
                a["done"] = (a["done"]+[a["skip"]])[-32:]
                a["skip"] = None
                if not a["days"]:
                    a["enabled"] = False
                s["version"] += 1
        for t,_,key,a in sorted(due):
            a["done"] = (a["done"]+[key])[-32:]
            a["changes"].pop(key,None)
            if not a["days"]:
                a["enabled"] = False
            s["version"] += 1
            self.begin(s,a,t,now,miss)
        today = str(self.clock.local(now).date())
        for a in s["alarms"]:
            a["changes"] = {k:v for k,v in a["changes"].items() if k>=today}
        if now-s["cursor"]>=15 or now<s["cursor"] or due:
            s["cursor"] = now
        if miss:
            s["missed"] = (s["missed"]+miss)[-100:]
            self.pending = self.words["miss"]+" "+", ".join(miss)
        r = s["active"]
        restarting,self.restart = self.restart,False
        if not r:
            if self.pending:
                self.audio.play("notice",self.pending,55)
                self.pending = None
            for a in s["alarms"]:
                t,_ = upcoming(self.clock,a,now)
                if t and t-now<=90:
                    self.audio.prepare(phrase(self.c,self.clock,a,0,t))
            return
        if r["phase"]=="phone":
            failed = not self.phone or (self.phone.done() and self.phone.result() is None)
            if not failed and now<r["next"]:
                return
            self.phone_stop()
            r.update(phase="computer",next=min(now,r["next"]))
        if r["phase"]=="sleep":
            if now<r["next"]:
                return
            r["phase"]="computer"
            restarting = False  # no round was cut off, so go on with the next one
        if r["until"] is None:
            r["until"]=r["next"]+(r["limit"]-r["index"])*self.interval
        self.capture(r)
        if self.playing and self.playing.done():
            try:
                success = self.playing.result()
            except Exception:
                success = False
            self.playing = None
            r["fallback"] = self.audio.fallback
            r["log"][-1]["played"] = success
            if success:
                r["actual"] = r["actual"] or r["log"][-1].get("started",r["log"][-1]["time"])
            else:
                r["index"] -= 1
                r["next"] = now+2
        if now>=r["until"]:
            late = now-r["until"]>120
            self.finish(s,"missed" if late else "unanswered" if r["actual"] else "error")
            if late:
                when = self.clock.local(r["due"]).strftime("%Y-%m-%d %H:%M")
                s["missed"] = (s["missed"]+[when])[-100:]
                self.pending = (self.pending+", " if self.pending else self.words["miss"]+" ")+when
            return
        if restarting and r["index"]:
            r["index"] -= 1
            r["next"] = now
        if now<r["next"] or r["index"]>=r["limit"]:
            return
        a,i = r["alarm"],r["index"]
        start = self.c["levels"][a["level"]]
        gain = min(100,round(start+(100-start)*i/max(1,self.c["rounds"]-1)))
        live = lambda: phrase(self.c,self.clock,a,i,self.now())
        line = live()
        r["log"] = (r["log"]+[dict(time=now,gain=gain,line=line,played=None)])[-500:]
        self.playing = self.audio.play(r["id"],line,gain,live)
        r.update(index=i+1,next=now+self.interval)
        if i+1<r["limit"]:
            self.audio.prepare(phrase(self.c,self.clock,a,i+1,r["next"]))
