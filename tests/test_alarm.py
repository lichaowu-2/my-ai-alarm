import contextlib
import http.client
import io
import json
import socket
import tempfile
import threading
import time
import unittest
from concurrent.futures import Future
from datetime import datetime, timedelta, timezone, tzinfo
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

import alarm
import model
import platform_io as system
import web
from engine import Engine
from model import Clock, Store, configuration, change, upcoming, WORDS
from sound import Audio, Volume, background, synth, render, tone, phrase
from web import allowed


def ready(result):
    f = Future()
    f.set_result(result)
    return f


class Zone(tzinfo):
    def utcoffset(self,d):
        wall = d.replace(tzinfo=None)
        spring = datetime(2026,3,8,2)
        fall = datetime(2026,11,1,1)
        if spring <= wall < spring+timedelta(hours=1):
            return timedelta(hours=d.fold)
        if fall <= wall < fall+timedelta(hours=1):
            return timedelta(hours=1-d.fold)
        return timedelta(hours=int(spring<wall<fall))

    def dst(self,d):
        return self.utcoffset(d)

    def fromutc(self,d):
        wall = d.replace(tzinfo=None)
        if datetime(2026,3,8,2)<=wall<datetime(2026,11,1,1):
            return d+timedelta(hours=1)
        return d.replace(fold=int(datetime(2026,11,1,1)<=wall<datetime(2026,11,1,2)))


class FakeClock(Clock):
    zone = timezone.utc


class Suite(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        patcher = patch.object(tempfile,"tempdir",str(self.home.resolve()))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.store = Store(self.home)
        self.clock = FakeClock()
        self.t = self.clock.stamp("2026-12-21","07:59")
        self.c = configuration(dict(rounds=3,interval_minutes=1))
        self.sound = Mock(fallback=False)
        self.sound.play.return_value = ready(True)
        self.e = self.engine()
        with self.store.transaction(self.t) as s:
            self.s = s

    def engine(self):
        return Engine(self.c,self.clock,self.sound,lambda:self.t)

    def update(self,op="add",**p):
        change(self.s,dict(op=op,version=self.s["version"],**p),self.t,self.clock)

    def add(self,at="08:00",**fields):
        self.update(fields=dict(at=at,**fields))
        return self.s["alarms"][-1]

    def tick(self,seconds=0):
        self.t += seconds
        self.e.tick(self.s)
        return self.s["active"]

    def control(self,op):
        self.e.control(self.s,op,self.s["active"]["id"])

    def test_schedule(self):
        a=self.add(days=[1,3])
        def day():
            return upcoming(self.clock,a,self.t)[1]
        self.assertEqual(day(),"2026-12-21")
        self.update("skip",id=1)
        self.assertEqual(day(),"2026-12-23")
        self.update("skip",id=1,undo=True)
        self.update("once",id=1,date=day(),at="09:00")
        self.assertEqual(upcoming(self.clock,a,self.t)[0],self.t+3660)
        b=self.add("07:00")
        self.assertEqual(b["date"],"2026-12-22")
        self.assertIsNone(self.tick(60))
        self.assertTrue(self.tick(3600))

    def test_midnight(self):
        self.t=self.clock.stamp("2026-12-21","23:58")
        for at in ["23:59","00:00","00:01"]:
            self.add(at)
        for i in range(3):
            self.assertEqual(self.tick(60)["alarm"]["id"],i+1)
        self.assertFalse(self.s["alarms"][0]["enabled"])
        self.update("edit",id=1,fields={"enabled":True})
        self.assertEqual(self.s["alarms"][0]["date"],"2026-12-22")

    def test_dst(self):
        self.clock.zone=Zone()
        for day,at,expected in [("2026-03-08","02:30","03:00"),("2026-11-01","01:30","01:30")]:
            self.t=self.clock.stamp(day,"00:00")
            a=self.add(at,days=[7])
            t=upcoming(self.clock,a,self.t)[0]
            self.assertEqual(self.clock.local(t).strftime("%H:%M"),expected)
            self.assertEqual(self.clock.local(t).fold,0)
            self.assertNotEqual(upcoming(self.clock,a,t+1)[1],day)

    def test_zone_switch(self):
        a=self.add(days=[1,2])
        self.clock.zone=timezone(timedelta(hours=-1))
        self.assertEqual(upcoming(self.clock,a,self.t)[0],self.t+3660)

    def test_overlap(self):
        self.add()
        self.add("08:01")
        first=self.tick(60)
        second=self.tick(60)
        self.assertEqual(self.s["events"][-1]["reason"],"replaced")
        with self.assertRaises(ValueError):
            self.e.control(self.s,"stop",first["id"])
        self.assertNotEqual(first["id"],second["id"])
        self.control("stop")
        self.assertIsNone(self.tick(60))
        self.assertEqual(self.sound.play.call_count,2)

    def test_rounds(self):
        self.add()
        r=self.tick(60)
        self.control("snooze")
        with self.assertRaises(ValueError):
            self.control("snooze")
        self.tick(599)
        self.assertEqual(len(r["log"]),1)
        self.tick(1)
        self.tick(60)
        self.assertEqual([x["gain"] for x in r["log"]],[55,78,100])
        self.assertNotEqual(r["log"][0]["line"],r["log"][1]["line"])
        self.control("snooze")
        self.tick(600)
        self.tick(60)
        self.tick(60)
        self.assertEqual(len(r["log"]),6)
        self.assertIsNone(self.tick(60))
        self.assertEqual(self.s["events"][-1]["reason"],"unanswered")

    def test_limit_and_stop(self):
        self.add(count=1)
        self.tick(60)
        self.control("snooze")
        self.tick(600)
        with self.assertRaises(ValueError):
            self.control("snooze")
        self.tick(1)
        self.control("stop")
        self.assertIsNone(self.tick(1000))
        self.assertEqual(self.sound.play.call_count,2)

    def test_stop_in_sleep(self):
        self.add()
        self.tick(60)
        self.control("snooze")
        self.control("stop")
        self.assertIsNone(self.tick(601))

    @patch("sound.io.volume",return_value=None)
    def test_cancel_both_segments(self,_):
        for segment in (1,2):
            audio=Audio(self.c,self.store)
            entered=threading.Event()
            calls=[]
            def fake(path,device,cancel):
                calls.append(path)
                if len(calls)==segment:
                    entered.set()
                    cancel.wait(2)
                return True
            with patch("sound.io.play",side_effect=fake),patch("sound.synth",return_value=tone()):
                result=audio.play("one","hello",40)
                self.assertTrue(entered.wait(2))
                audio.stop().result(.5)
                result.result(.5)
                self.assertEqual(len(calls),segment)

    def test_restart_retry(self):
        self.add()
        r=self.tick(60)
        self.store.save("alarms.json",self.s)
        with Store(self.home).transaction(self.t) as restored:
            self.s=restored
        self.e=self.engine()
        self.sound.play.return_value=ready(False)
        self.assertEqual(self.tick(10)["id"],r["id"])
        self.tick(1)
        self.tick(2)
        self.assertEqual(self.sound.play.call_count,3)
        with system.exclusive(self.home/"instance"):
            with self.assertRaises(OSError):
                with system.exclusive(self.home/"instance"):
                    pass

    def test_late(self):
        self.add()
        self.add("08:09")
        r=self.tick(660)
        self.assertEqual(len(self.s["missed"]),1)
        self.assertEqual(r["alarm"]["id"],2)
        self.control("stop")
        self.tick()
        self.assertEqual(self.sound.play.call_args.args[0],"notice")

    def test_fallback(self):
        self.c["voice"]=["custom","{out}"]
        def good(line,path,*args):
            render(path,tone(),100)
            return ""
        def empty(args,*rest):
            Path(args[1]).touch()
            return ""
        for err in [lambda *a:None,TimeoutError(),empty]:
            with patch("sound.io.command",side_effect=err),patch("sound.io.system_voice",side_effect=good):
                self.assertTrue(synth(self.c,"hi",threading.Event()))
        with patch("sound.io.command",return_value=None),patch("sound.io.system_voice",return_value=None),patch("sound.io.volume",return_value=None),patch("sound.io.play",return_value=True) as play:
            self.assertTrue(Audio(self.c,self.store).play("notice2","x",55).result())
            self.assertEqual(play.call_count,1)
        with patch("platform_io.command",side_effect=[None,""]) as run:
            self.assertTrue(system.try_players([["a"],["b"]],threading.Event()))
            self.assertEqual(run.call_count,2)

    def test_volume(self):
        def mixer(value=None,device=""):
            if value:
                current[:]=value
            return current.copy()
        with patch("sound.io.volume",side_effect=mixer):
            for human,user,want in [(False,False,[10,1]),(True,False,[40,0]),(False,True,[35,0])]:
                current=[10,1]
                Volume(self.store).boost(self.c,"")
                self.assertEqual(current,[60,0])
                if user:
                    current[:]=[35,0]
                Volume(self.store).restore(human)
                self.assertEqual(current,want)

    def test_alarm_interrupts_preview_and_restores_in_order(self):
        audio=Audio(self.c,self.store)
        actions=[]
        entered=threading.Event()
        def player(path,device,cancel):
            if not entered.is_set():
                entered.set()
                cancel.wait(2)
            return True
        audio.volume.boost=lambda *args:actions.append("boost")
        audio.volume.restore=lambda *args:actions.append("restore")
        with patch("sound.io.play",side_effect=player),patch("sound.synth",return_value=None):
            audio.play("test","preview",55)
            self.assertTrue(entered.wait(2))
            audio.play("real","wake",55).result(2)
            audio.stop().result(2)
        self.assertEqual(actions,["boost","restore","boost","restore"])

    def test_output_disappears(self):
        self.c["device"]="usb"
        audio=Audio(self.c,self.store)
        with patch("sound.io.devices",return_value=["usb"]),patch("sound.io.volume",return_value=None),patch("sound.synth",return_value=None),patch("sound.io.play",side_effect=[False,True]) as play:
            self.assertTrue(audio.play("real","wake",40).result(2))
            self.assertEqual([x.args[1] for x in play.call_args_list],["usb",""])
            self.assertTrue(audio.fallback)

    def test_skipped_once_and_reenable(self):
        a=self.add()
        self.update("skip",id=1)
        self.assertIsNone(upcoming(self.clock,a,self.t)[0])
        self.assertIsNone(self.tick(61))
        self.assertFalse(a["enabled"])
        self.update("edit",id=1,fields={"enabled":True})
        self.assertEqual(a["date"],"2026-12-22")

    def test_next_replaces_sleep(self):
        self.add()
        self.add("08:01")
        self.tick(60)
        self.control("snooze")
        self.assertEqual(self.tick(60)["alarm"]["id"],2)
        self.control("stop")
        self.assertIsNone(self.tick(600))
        self.assertEqual([x["reason"] for x in self.s["events"]],["replaced","stopped"])

    def test_missed_batch_and_boundary(self):
        for at in ("08:00","08:01","08:08"):
            self.add(at)
        self.assertEqual(self.tick(660)["alarm"]["id"],3)
        self.control("stop")
        self.tick(1)
        self.tick(1)
        self.assertEqual(len(self.s["missed"]),2)
        self.assertEqual(self.sound.play.call_count,2)
        self.assertEqual(self.sound.play.call_args.args[0],"notice")

    def test_dispatch_validation_and_conflict(self):
        app=alarm.App(self.store)
        with patch("alarm.io.probes",return_value={}) as probe:
            for fields in [dict(at="24:00"),dict(at="08:00",days=[0]),dict(at="08:00",minutes=9),
                           dict(at="08:00",count=6),dict(at="08:00",level=-1)]:
                with self.assertRaises(ValueError):
                    app.dispatch(dict(op="add",version=0,fields=fields))
            app.dispatch(dict(op="add",version=0,fields=dict(at="07:00")))
            with self.assertRaisesRegex(ValueError,"stale"):
                app.dispatch(dict(op="remove",id=1,version=0))
            self.assertEqual(len(app.dispatch(dict(op="list"))["alarms"]),1)
            probe.assert_called_once()

    def test_live_text_and_whole_group(self):
        self.c["phrases"]=[["a","b {label}"],["c","{wrong}","d"],[],["{time} {label}","{wrong}","{date} {weekday}"]]
        a=self.add(label="coffee",level=0)
        for i,expected in [(0,"a b coffee"),(1,"c d"),(3,"08:00 coffee 2026-12-21 星期一"),(4,"08:01 coffee 2026-12-21 星期一")]:
            self.assertEqual(phrase(self.c,self.clock,a,i,self.t+(i-2)*60),expected)

    def test_factory_lines_are_all_spoken(self):
        for language in ("zh","en"):
            c=configuration(dict(language=language))
            for level in range(3):
                said=" ".join(phrase(c,self.clock,dict(level=level,label="L"),i,self.t) for i in range(4))
                for group in c["phrases"][level:]:
                    for line in group:
                        tail=line.rsplit("}",1)[-1]
                        self.assertIn(tail or "L",said)

    def test_login_entry_uses_pythonw(self):
        folder=self.home/"py"
        folder.mkdir()
        for name in ("python.exe","pythonw.exe"):
            (folder/name).touch()
        with patch("platform_io.WIN",True),patch("platform_io.sys.executable",str(folder/"python.exe")),patch("platform_io.ps",return_value="") as ps:
            self.assertTrue(system.startup("on"))
            self.assertIn("-Execute '"+str(folder/"pythonw.exe")+"'",ps.call_args.args[0])
            (folder/"pythonw.exe").unlink()
            system.startup("on")
            self.assertIn("-Execute '"+str(folder/"python.exe")+"'",ps.call_args.args[0])

    def test_autostart_off_without_entry(self):
        with patch("platform_io.WIN",True),patch("platform_io.ps",return_value="") as ps:
            self.assertTrue(system.startup("off"))
            self.assertIn("if ($task) {Unregister-ScheduledTask",ps.call_args.args[0])

    def test_run_errors_are_logged_and_capped(self):
        (self.home/"error.log").write_bytes(b"x"*150000)
        with patch("alarm.Store",return_value=self.store),patch.object(alarm.App,"run",side_effect=OSError("disk gone")):
            with self.assertRaises(OSError):
                alarm.main(["run"])
        text=(self.home/"error.log").read_bytes()
        self.assertIn(b"disk gone",text)
        self.assertLessEqual(len(text),100000)

    def test_edit_later_after_ringing_today(self):
        a=self.add(days=[1,2])
        self.tick(60)
        self.control("stop")
        self.update("edit",id=1,fields={"at":"07:30"})
        self.assertEqual(upcoming(self.clock,a,self.t)[1],"2026-12-22")
        self.update("edit",id=1,fields={"at":"08:05"})
        self.assertEqual(upcoming(self.clock,a,self.t)[1],"2026-12-21")
        self.assertTrue(self.tick(300))

    def test_days_edit_after_ringing_early(self):
        for days,want in (([1,2,3],"2026-12-22"),([],"2026-12-22")):
            self.t=self.clock.stamp("2026-12-21","06:59")
            a=self.add(days=[1,2])
            self.update("once",id=a["id"],date="2026-12-21",at="07:00")
            self.tick(60)
            self.control("stop")
            self.update("edit",id=a["id"],fields={"at":"08:00","days":days,"enabled":True})
            self.assertEqual(upcoming(self.clock,a,self.t)[1],want)
            self.update("remove",id=a["id"])
        self.t=self.clock.stamp("2026-12-21","06:59")
        a=self.add(days=[1,2])
        self.update("once",id=a["id"],date="2026-12-21",at="07:00")
        self.tick(60)
        self.control("stop")
        self.update("edit",id=a["id"],fields={"days":[1,3]})
        b=self.add("08:00",days=[1])
        self.assertEqual(self.tick(3600)["alarm"]["id"],b["id"])
        self.control("stop")
        self.assertIsNone(self.tick(60))

    def test_one_time_reopened_after_ringing_early(self):
        self.t=self.clock.stamp("2026-12-21","06:59")
        a=self.add()
        self.update("once",id=1,date="2026-12-21",at="07:00")
        self.tick(60)
        self.control("stop")
        self.assertFalse(a["enabled"])
        self.update("edit",id=1,fields={"enabled":True})
        self.assertEqual(a["date"],"2026-12-21")

    def test_test_after_silent_test_sets_volume(self):
        audio=Audio(self.c,self.store)
        audio.volume.boost=Mock()
        with patch("sound.io.play",return_value=True),patch("sound.synth",return_value=None):
            audio.play("test","x",55,silent=True).result(2)
            audio.volume.boost.assert_not_called()
            audio.play("test","x",55).result(2)
            audio.volume.boost.assert_called_once()

    def test_port_in_use_is_refused(self):
        class Other(ThreadingHTTPServer):
            allow_reuse_address=True
        other=Other(("127.0.0.1",0),BaseHTTPRequestHandler)
        self.addCleanup(other.server_close)
        with self.assertRaises(OSError):
            web.server(Mock(c=dict(port=other.server_port),token="key")).server_close()

    def test_second_run_is_not_logged(self):
        with patch("alarm.Store",return_value=self.store),system.exclusive(self.home/"run.lock"):
            with self.assertRaisesRegex(ValueError,"already running"):
                alarm.main(["run"])
        self.assertFalse((self.home/"error.log").exists())

    def test_snooze_keeps_volume_until_the_ring_ends(self):
        current=[]
        def mixer(value=None,device=""):
            if value:
                current[:]=value
            return current.copy()
        with patch("sound.io.volume",side_effect=mixer),patch("sound.io.play",return_value=True),patch("sound.synth",return_value=None):
            for reason,want in [("stopped",[40,0]),("unanswered",[10,1])]:
                current[:]=[10,1]
                audio=self.sound=Audio(self.c,self.store)
                self.e=self.engine()
                self.t=self.clock.stamp("2026-12-21" if reason=="stopped" else "2026-12-22","07:59")
                self.add()
                self.tick(60)
                self.e.playing.result(2)
                self.control("snooze")
                audio.tail.result(2)
                self.assertEqual(current,[60,0])
                if reason=="stopped":
                    self.control("stop")
                else:
                    self.e.finish(self.s,reason)
                audio.tail.result(2)
                self.assertEqual(current,want)

    def test_bom_and_reason_in_warning(self):
        app=alarm.App(self.store)
        path=self.home/"config.json"
        path.write_text(json.dumps(dict(language="en",interval_minutes=1)),encoding="utf-8-sig")
        app=alarm.App(self.store)
        self.assertEqual((app.c["language"],app.c["interval_minutes"]),("en",1))
        path.write_text('{"language":"en-US"}',encoding="utf8")
        with contextlib.redirect_stderr(io.StringIO()):
            app=alarm.App(self.store)
        self.assertIn("language: zh/en"," ".join(app.store.warnings))

    def test_bad_file_without_a_copy_says_why(self):
        (self.home/"config.json").write_text('{"language":"en-US"}',encoding="utf8")
        with self.assertRaisesRegex(ValueError,"language: zh/en"):
            alarm.App(self.store)

    def run_loop(self,steps,server=None):
        app=alarm.App(self.store)
        app.clock=app.engine.clock=self.clock
        app.engine.now=lambda:self.t
        app.audio=app.engine.audio=self.sound
        pending=iter(steps)
        def sleep(seconds):
            if seconds==.2:
                step=next(pending,None)
                if step is None:
                    raise KeyboardInterrupt
                step(app)
        with patch("alarm.web.server",side_effect=server),patch("alarm.background"),patch("alarm.time.sleep",side_effect=sleep),contextlib.redirect_stderr(io.StringIO()),contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(KeyboardInterrupt):
                app.run()
        return app

    def test_unwritable_alarm_file(self):
        self.add()
        self.store.save("alarms.json",self.s)
        self.t+=60
        alarm.App(self.store)  # settings and token exist before the disk fails
        locked=patch("model.atomic",side_effect=PermissionError(13,"locked"))
        locked.start()
        self.addCleanup(patch.stopall)
        seen=[]
        def look(app):
            self.t+=1
            seen.append(app.dispatch(dict(op="status")))
        def stop(app):
            app.dispatch(dict(op="stop",token=seen[0]["active"]["id"]))
        def add(app):
            with self.assertRaises(OSError):
                app.dispatch(dict(op="add",version=app.dispatch(dict(op="status"))["version"],fields=dict(at="09:00")))
        def unlock(app):
            locked.stop()
        app=self.run_loop([look]*6+[add,stop,look,look,unlock,look])
        self.assertEqual({x["active"]["id"] for x in seen[:6]},{seen[0]["active"]["id"]})
        self.assertTrue(seen[0]["warnings"])
        self.assertEqual(self.sound.play.call_count,1)
        self.assertEqual([x["active"] for x in seen[6:]],[None]*3)
        self.assertEqual(seen[-1]["warnings"],[])
        saved=json.loads((self.home/"alarms.json").read_text("utf8"))
        self.assertEqual((saved["active"],saved["events"][-1]["reason"],len(saved["alarms"])),(None,"stopped",1))
        self.assertIn("locked",(self.home/"error.log").read_text("utf8"))

    def test_port_taken_alarm_still_rings_and_page_comes_back(self):
        self.add()
        self.store.save("alarms.json",self.s)
        self.t+=60
        httpd=Mock()
        opened=[]
        def server(app):
            opened.append(len(seen))
            if len(opened)<4:
                raise OSError(48,"port busy")
            return httpd
        seen=[]
        def look(app):
            seen.append(app.dispatch(dict(op="status")))
        with patch.object(alarm,"RETRY",0,create=True):
            self.run_loop([look]*5,server)
        self.assertTrue(seen[0]["active"])
        self.sound.play.assert_called_once()
        self.assertEqual(len(opened),4)
        httpd.shutdown.assert_called_once()
        log=(self.home/"error.log").read_text("utf8")
        self.assertEqual(log.count("Traceback"),1)  # not one for each attempt
        for text in ("8767","port busy",str(self.home/"config.json")):
            self.assertIn(text,log)

    def other_program(self):
        """something else on the alarm's port; returns the port and what it was sent"""
        got=[]
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):
                pass
            def do_GET(self):
                got.append(self.path+str(self.headers))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"proof":"x"}')
            do_POST=do_GET
        httpd=ThreadingHTTPServer(("127.0.0.1",0),Handler)
        self.addCleanup(httpd.server_close)
        threading.Thread(target=httpd.serve_forever,daemon=True).start()
        self.addCleanup(httpd.shutdown)
        return httpd.server_port,got

    def command(self,*args):
        out,err=io.StringIO(),io.StringIO()
        with patch("alarm.Store",side_effect=lambda:Store(self.home)),patch("alarm.io.probes",return_value={}),contextlib.redirect_stdout(out),contextlib.redirect_stderr(err):
            alarm.main(list(args))
        return out.getvalue(),err.getvalue()

    def test_commands_without_page(self):
        port,got=self.other_program()
        (self.home/"config.json").write_text(json.dumps(dict(port=port,language="en",interval_minutes=1)),encoding="utf8")
        self.add()
        self.store.save("alarms.json",self.s)
        self.t+=60
        app=alarm.App(self.store)
        app.clock=app.engine.clock=self.clock
        app.engine.now=lambda:self.t
        app.audio=app.engine.audio=self.sound
        ringing,end=threading.Event(),threading.Event()
        tick=app.engine.tick
        def step(s):
            if end.is_set():
                raise KeyboardInterrupt
            tick(s)
            if s["active"]:
                ringing.set()
        app.engine.tick=step
        def work():
            with system.exclusive(self.home/"run.lock"),system.exclusive(self.home/"command.lock"):
                with self.assertRaises(KeyboardInterrupt):
                    app.run()
        thread=threading.Thread(target=work,daemon=True)
        self.addCleanup(thread.join,5)
        self.addCleanup(end.set)
        with contextlib.redirect_stderr(io.StringIO()):
            thread.start()
            self.assertTrue(ringing.wait(5))
        out,err=self.command("status")
        self.assertIn(str(port),err)
        self.assertIn("config.json",err)
        self.assertTrue(json.loads(out)["running"])
        self.command("snooze")
        with self.assertRaisesRegex(ValueError,"snooze unavailable"):
            self.command("snooze")
        with self.assertRaisesRegex(ValueError,"cannot test now"):
            self.command("test")
        out,_=self.command("add","--at","09:00")
        self.assertNotIn("not running",out)
        self.command("stop")
        s=json.loads((self.home/"alarms.json").read_text("utf8"))
        self.assertEqual((s["active"],s["events"][-1]["reason"],len(s["alarms"])),(None,"stopped",2))
        self.assertTrue(self.sound.stop.call_args_list[-1].args[0])
        with self.assertRaisesRegex(ValueError,"no running alarm"):
            self.command("stop")
        self.assertFalse((self.home/"request.json").exists())
        self.assertTrue(got)
        self.assertNotIn(app.token,"".join(got))

    @contextlib.contextmanager
    def ringing(self,broken,page=False):
        """a real run loop whose alarm rings although it cannot be saved. broken(name) tells
        which files run cannot write; "full" also keeps the commands from writing any.
        Yields the app and a function that repairs the disk"""
        if page:
            with socket.socket() as probe:
                probe.bind(("127.0.0.1",0))
                port=probe.getsockname()[1]
        else:
            port=self.other_program()[0]
        (self.home/"config.json").write_text(json.dumps(dict(port=port,language="en",interval_minutes=1)),encoding="utf8")
        self.add()
        self.store.save("alarms.json",self.s)
        self.t+=60
        app=alarm.App(self.store)
        app.clock=app.engine.clock=self.clock
        app.engine.now=lambda:self.t
        app.audio=app.engine.audio=self.sound
        fault,ringing,end=threading.Event(),threading.Event(),threading.Event()
        fault.set()
        real,tick=model.atomic,app.engine.tick
        def atomic(path,value):
            if fault.is_set() and (broken=="full" or (threading.current_thread() is thread and path.name.startswith(broken))):
                raise OSError(28,"no space")
            real(path,value)
        def step(s):
            if end.is_set():
                raise KeyboardInterrupt
            tick(s)
            if s["active"]:
                ringing.set()
        app.engine.tick=step
        def work():
            with system.exclusive(self.home/"run.lock"),system.exclusive(self.home/"command.lock"),contextlib.suppress(KeyboardInterrupt):
                app.run()
        thread=threading.Thread(target=work,daemon=True)
        with patch("model.atomic",atomic),patch("alarm.atomic",atomic),contextlib.redirect_stderr(io.StringIO()),contextlib.redirect_stdout(io.StringIO()):
            thread.start()
            try:
                self.assertTrue(ringing.wait(5))
                deadline=time.monotonic()+5
                while not self.store.unsaved and time.monotonic()<deadline:
                    time.sleep(.01)
                self.assertTrue(self.store.unsaved["active"])
                yield app,fault.clear
            finally:
                end.set()
                thread.join(5)

    def on_disk(self):
        return json.loads((self.home/"alarms.json").read_text("utf8"))

    def test_stop_works_when_nothing_can_be_saved(self):
        for broken,page in (("alarms.json",False),("full",False),("full",True)):
            with self.subTest(broken=broken,page=page):
                self.setUp()
                with self.ringing(broken,page) as (app,repair):
                    self.assertIsNone(self.on_disk()["active"])
                    self.command("snooze")
                    self.assertEqual(self.store.unsaved["active"]["phase"],"sleep")
                    with self.assertRaises(ValueError):
                        self.command("snooze")
                    self.assertEqual(self.store.unsaved["active"]["left"],2)
                    self.command("stop")
                    self.assertIsNone(self.store.unsaved["active"])
                    self.assertTrue(self.sound.stop.call_args.args[0])
                    with self.assertRaises(ValueError):
                        self.command("stop")
                    repair()
                    deadline=time.monotonic()+5
                    while self.store.unsaved and time.monotonic()<deadline:
                        time.sleep(.01)
                    self.assertEqual(self.on_disk()["events"][-1]["reason"],"stopped")
                left=[x.name for x in self.home.iterdir() if x.name.startswith(("request.","reply.")) and x.suffix!=".lock"]
                self.assertEqual(left,[])

    def test_stop_button_works_when_nothing_can_be_saved(self):
        with self.ringing("full",True) as (app,_):
            conn=http.client.HTTPConnection("127.0.0.1",app.c["port"],timeout=10)
            self.addCleanup(conn.close)
            host={"Origin":"http://127.0.0.1:"+str(app.c["port"])}
            conn.request("GET","/state")
            state=json.loads(conn.getresponse().read())
            self.assertTrue(state["active"])
            conn.request("POST","/action",json.dumps(dict(op="stop",token=state["active"]["id"])),host)
            response=conn.getresponse()
            self.assertEqual((response.status,response.read()),(200,b"{}"))
            conn.request("GET","/state")
            self.assertIsNone(json.loads(conn.getresponse().read())["active"])
            self.assertTrue(self.sound.stop.call_args.args[0])

    def test_accepted_edits_survive_a_write_fault(self):
        with self.ringing("alarms.json") as (app,repair):
            accepted=1
            with contextlib.suppress(OSError,ValueError):  # refusing is fine, forgetting is not
                self.command("add","--at","09:00")
                accepted+=1
            repair()
            self.command("add","--at","10:00")
            accepted+=1
            time.sleep(.5)
            self.assertEqual(len(self.on_disk()["alarms"]),accepted)
            self.assertTrue(self.on_disk()["active"])

    def test_old_request_does_not_stop_a_later_alarm(self):
        (self.home/"request.stop").touch()
        self.add()
        self.store.save("alarms.json",self.s)
        self.t+=60
        seen=[]
        self.run_loop([lambda app:seen.append(app.dispatch(dict(op="status"))["active"])]*2)
        self.assertTrue(all(seen))
        self.assertFalse((self.home/"request.stop").exists())

    def test_damaged_active_session_uses_the_copy(self):
        self.add()
        self.tick(60)
        good=json.loads(json.dumps(self.s))
        def damage(**fields):
            return lambda r:r.update(fields)
        for change in (damage(until="broken"),damage(until=float("nan")),damage(next=None),damage(index=-9),damage(limit="3"),
                       damage(due=1e300),damage(phase="x"),damage(log=[{}]),damage(alarm={}),lambda r:r["alarm"].update(level=7),
                       lambda r:r.pop("left")):
            self.store.save("alarms.json",good)
            bad=json.loads(json.dumps(good))
            change(bad["active"])
            (self.home/"alarms.json").write_text(json.dumps(bad),encoding="utf8")
            store=Store(self.home)
            engine=self.engine()
            for _ in range(2):
                with contextlib.redirect_stderr(io.StringIO()),store.transaction(self.t,True) as s:
                    self.assertEqual(s["active"]["id"],good["active"]["id"])
                    self.assertEqual(s["active"]["until"],good["active"]["until"])
                    engine.tick(s)
            self.assertTrue(store.warnings)

    def test_text_that_cannot_be_saved_uses_the_copy(self):
        self.add()
        self.tick(60)
        good=json.loads(json.dumps(self.s))
        for where in ("active","alarms","history"):
            self.store.save("alarms.json",good)
            bad=json.loads(json.dumps(good))
            a=bad["active"]["alarm"] if where=="active" else bad["alarms"][0] if where=="alarms" else bad["history"][0]["after"]
            a["label"]="\ud800"
            (self.home/"alarms.json").write_text(json.dumps(bad),encoding="utf8")
            store=Store(self.home)
            engine=self.engine()
            for _ in range(2):
                with contextlib.redirect_stderr(io.StringIO()),store.transaction(self.t,True) as s:
                    self.assertEqual(s,good)
                    engine.tick(s)
                good=json.loads(json.dumps(s))
            self.assertTrue(store.warnings)

    def waiting(self):
        """a run without a page that does nothing by itself, and the ways to send it commands"""
        self.add()
        self.add("08:01")
        self.store.save("alarms.json",self.s)
        app=alarm.App(self.store)
        app.clock,app.engine,app.audio=self.clock,self.e,self.sound
        def tick(seconds=0):
            self.t+=seconds
            with app.data(True) as s:
                self.e.tick(s)
            app.requested()
        def send(op,**p):
            def files():
                return {x for x in self.home.glob("request.*") if x.suffix!=".lock"}
            before=files()
            f=background(alarm.leave,app,dict(op=op,**p))
            deadline=time.monotonic()+5
            while not files()-before and time.monotonic()<deadline:
                time.sleep(.01)
            self.assertFalse(f.done())
            return f
        def finish(f):
            """run looks again and again, because Windows may refuse to remove a file that is being looked at"""
            deadline=time.monotonic()+15
            while not f.done() and time.monotonic()<deadline:
                app.requested()
                time.sleep(.01)
            return f.result(0)
        return app,tick,send,finish

    def test_stop_does_not_reach_an_alarm_that_began_after_it(self):
        for full in (False,True):
            with self.subTest(full=full):
                self.setUp()
                app,tick,send,finish=self.waiting()
                tick(60)
                with patch("alarm.atomic",side_effect=OSError(28,"full")) if full else contextlib.nullcontext():
                    stop=send("stop")
                    tick(60)
                    with self.assertRaises(ValueError):
                        finish(stop)
                    self.assertEqual(self.on_disk()["active"]["alarm"]["id"],2)
                    finish(send("stop"))
                self.assertIsNone(self.on_disk()["active"])

    def test_run_loop_refuses_a_stop_sent_while_an_alarm_begins(self):
        self.add()
        self.store.save("alarms.json",self.s)
        self.t+=60
        tick=Engine.tick
        def step(engine,s):
            if not s["active"]:
                (self.home/"request.stop").touch()
            tick(engine,s)
        seen=[]
        def look(app):
            seen.append(app.dispatch(dict(op="status"))["active"])
        with patch.object(Engine,"tick",step):
            self.run_loop([look,look,lambda app:(self.home/"request.stop").touch(),look])
        self.assertTrue(seen[0] and seen[1])
        self.assertIsNone(seen[2])
        self.assertEqual(self.on_disk()["events"][-1]["reason"],"stopped")

    def test_late_clean_up_leaves_the_next_request_alone(self):
        app,tick,send,finish=self.waiting()
        tick(60)
        answer=app.answer
        later=[]
        def slow(*args):
            done=answer(*args)
            with self.assertRaisesRegex(ValueError,"结果不明"):
                snooze.result(5)
            alarm.ANSWER=10
            later.append(send("stop"))
            return done
        with patch.object(alarm,"ANSWER",.5):
            snooze=send("snooze")
            with patch.object(app,"answer",slow):
                app.requested()
        self.assertFalse(later[0].done())
        finish(later[0])
        self.assertIsNone(self.on_disk()["active"])
        self.assertEqual([x.name for x in self.home.iterdir() if x.name.startswith("re") and x.suffix!=".lock"],[])

    def test_no_answer_after_an_edit_is_not_called_not_done(self):
        app,tick,send,_=self.waiting()
        with patch.object(alarm,"ANSWER",.5):
            remove=send("remove",id=1,version=self.s["version"])
            with patch("alarm.atomic",side_effect=SystemExit),contextlib.suppress(SystemExit):
                app.requested()  # run ends after saving, before it can reply
            with self.assertRaisesRegex(ValueError,"结果不明.*list"):
                remove.result(5)
            self.assertEqual(len(self.on_disk()["alarms"]),1)
            with self.assertRaisesRegex(ValueError,"没办成"):
                send("status").result(5)

    def test_another_output_is_unmuted_as_well(self):
        self.c["device"]="usb"
        for lost in ("while snoozing","while ringing"):
            with self.subTest(lost):
                self.setUp()
                self.c["device"]="usb"
                level,outputs,heard={"usb":[10,1],"":[10,1]},["usb"],[]
                def mixer(value=None,device=""):
                    if value:
                        level[device]=value
                    return list(level[device])
                def play(path,device,cancel):
                    if device and device not in outputs:
                        return False
                    heard.append((device,list(level[device])))
                    return True
                with patch("sound.io.volume",side_effect=mixer),patch("sound.io.play",side_effect=play),patch("sound.io.devices",side_effect=lambda:list(outputs)),patch("sound.synth",return_value=None):
                    audio=self.sound=Audio(self.c,self.store)
                    self.e=self.engine()
                    self.add()
                    self.tick(60)
                    self.e.playing.result(2)
                    if lost=="while snoozing":
                        self.control("snooze")
                        audio.tail.result(2)
                    outputs.clear()
                    self.tick(600 if lost=="while snoozing" else 60)
                    self.e.playing.result(2)
                    self.assertEqual(heard,[("usb",[60,0]),("",[60,0])])
                    level[""]=[25,0]  # from here on it is the user's
                    self.control("snooze")
                    audio.tail.result(2)
                    self.tick(600)
                    self.e.playing.result(2)
                    self.assertEqual(heard[-1],("",[25,0]))

    def test_saved_edit_with_unwritable_copy_is_a_warning(self):
        self.add()
        self.store.save("alarms.json",self.s)
        real=model.atomic
        def atomic(path,value):
            if path.name=="alarms.json.good":
                raise PermissionError(13,"locked")
            real(path,value)
        with patch("model.atomic",atomic):
            out,_=self.command("remove","1")
            self.assertIn("alarms.json is saved, but its backup copy cannot be written",out)
            self.assertEqual(json.loads(self.command("list")[0]),[])
            self.assertIn("backup copy",self.command("status")[0])
        self.assertNotIn("backup copy",self.command("status")[0])
        self.assertEqual(json.loads((self.home/"alarms.json.good").read_text("utf8"))["alarms"],[])

    def test_manual_volume_survives_snooze(self):
        current=[]
        def mixer(value=None,device=""):
            if value:
                current[:]=value
            return current.copy()
        with patch("sound.io.volume",side_effect=mixer),patch("sound.io.play",return_value=True),patch("sound.synth",return_value=None):
            for before,manual in (([10,1],[25,0]),([10,1],[60,1]),([80,0],[20,0])):
                self.setUp()
                current[:]=before
                audio=self.sound=Audio(self.c,self.store)
                self.e=self.engine()
                self.add()
                self.add("08:21")
                self.tick(60)
                self.e.playing.result(2)
                for _ in range(2):
                    current[:]=manual
                    self.control("snooze")
                    audio.tail.result(2)
                    self.tick(600)
                    self.e.playing.result(2)
                    self.assertEqual(current,manual)
                self.control("stop")
                audio.tail.result(2)
                self.assertEqual(current,manual)
                self.tick(60)  # the next alarm sets the volume up again
                self.e.playing.result(2)
                self.assertEqual(current,[60,0])

    def test_volume_is_tried_again_after_snooze_if_it_could_not_be_raised(self):
        current=[10,1]
        def mixer(value=None,device=""):
            if value and working:
                current[:]=value
            return current.copy()
        with patch("sound.io.volume",side_effect=mixer),patch("sound.io.play",return_value=True),patch("sound.synth",return_value=None):
            audio=self.sound=Audio(self.c,self.store)
            self.e=self.engine()
            self.add()
            working=False
            self.tick(60)
            self.e.playing.result(2)
            self.control("snooze")
            working=True
            self.tick(600)
            self.e.playing.result(2)
            self.assertEqual(current,[60,0])

    def test_restart_as_snooze_ends_goes_on_with_the_next_round(self):
        self.add()
        self.tick(60)
        self.control("snooze")
        self.e=self.engine()
        self.assertEqual([x["gain"] for x in self.tick(600)["log"]],[55,78])

    def test_order_of_days_does_not_matter(self):
        a=self.add(days=[5,1])
        self.update("skip",id=1)
        self.update("edit",id=1,fields={"days":[1,5],"label":"x"})
        self.assertEqual((a["skip"],a["days"]),("2026-12-21",[1,5]))

    def test_stop_says_what_to_do_when_run_does_not_respond(self):
        self.add()
        self.tick(60)
        self.store.save("alarms.json",self.s)
        (self.home/"config.json").write_text(json.dumps(dict(port=self.other_program()[0],language="en")),encoding="utf8")
        with system.exclusive(self.home/"run.lock"),system.exclusive(self.home/"command.lock"),patch("alarm.atomic",side_effect=OSError(28,"disk full")),patch.object(alarm,"ANSWER",.5,create=True):
            with self.assertRaisesRegex(ValueError,"Ctrl\\+C.*Stop-ScheduledTask MyAIAlarm"):
                self.command("stop")

    def test_command_line_recognises_the_page(self):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1",0))
            port=probe.getsockname()[1]
        app=Mock(c=dict(port=port),token="key")
        httpd=web.server(app)
        self.addCleanup(httpd.server_close)
        threading.Thread(target=httpd.serve_forever,daemon=True).start()
        self.addCleanup(httpd.shutdown)
        self.assertTrue(alarm.answers(app))
        self.assertFalse(alarm.answers(Mock(c=dict(port=port),token="other")))

    def test_run_waits_for_another_command(self):
        checking,finish,started=threading.Event(),threading.Event(),threading.Event()
        def checks(*args):
            checking.set()
            finish.wait(5)
            return []
        def start(call,*args):
            f=Future()
            def work():
                try:
                    f.set_result(call(*args))
                except Exception as e:
                    f.set_exception(e)
            threading.Thread(target=work,daemon=True).start()
            return f
        # output is redirected once here, because redirecting is not safe across threads
        with patch("alarm.Store",side_effect=lambda:Store(self.home)),patch("alarm.checks",side_effect=checks),patch.object(alarm.App,"run",side_effect=started.set),contextlib.redirect_stdout(io.StringIO()):
            add=start(alarm.main,["add","--at","09:00"])
            self.assertTrue(checking.wait(5))
            run=start(alarm.main,["run"])
            self.assertFalse(started.wait(1))
            finish.set()
            add.result(5)
            run.result(5)
        self.assertTrue(started.is_set())

    def test_second_run_is_refused_at_once(self):
        before=time.monotonic()
        with system.exclusive(self.home/"run.lock"),system.exclusive(self.home/"command.lock"):
            with self.assertRaisesRegex(ValueError,"already running"):
                self.command("run")
        self.assertLess(time.monotonic()-before,3)

    def test_reminder_when_nothing_is_running(self):
        (self.home/"config.json").write_text('{"language":"en"}',encoding="utf8")
        for args in (["add","--at","09:00"],["edit","1","--label","x"],["check"]):
            self.assertIn("The alarm program is not running",self.command(*args)[0])

    def test_once_errors_tell_past_from_not_scheduled(self):
        self.add(days=[1,2])
        for day,at,message in [("2026-12-20","09:00","already passed"),("2026-12-21","07:00","already passed"),
                               ("2026-12-23","09:00","does not ring on that date"),("YYYY-MM-DD","09:00","date: YYYY-MM-DD")]:
            with self.assertRaisesRegex(ValueError,message) as caught:
                self.update("once",id=1,date=day,at=at)
            if "YYYY" not in message:
                self.assertTrue(all(str(caught.exception) in WORDS[x] for x in WORDS))
        self.update("once",id=1,date="2026-12-22",at="09:00")

    def test_readme_has_no_date_that_expires(self):
        for name in ("README.md","README.zh-CN.md"):
            text=(Path(alarm.__file__).parent/name).read_text("utf8")
            self.assertNotRegex(text,r"--date \d")
            self.assertIn("--date YYYY-MM-DD",text)

    def test_unusable_commands_are_reported(self):
        (self.home/"ok.exe").touch()
        (self.home/"v.bat").touch()
        c=configuration(dict(voice=[str(self.home/"v.bat"),"{out}"],phone_start=["no-such-program"],phone_stop=[str(self.home/"ok.exe")]))
        which=lambda name:name if Path(name).is_file() else None
        with patch("platform_io.WIN",True),patch("platform_io.shutil.which",side_effect=which),patch("platform_io.probes",return_value={}):
            lines=[x for x in alarm.checks(c,dict(alarms=[])) if x.startswith("✗")]
        self.assertEqual(len(lines),2,lines)
        self.assertRegex(lines[0],"voice.*\\.bat")
        self.assertRegex(lines[1],"phone_start.*not found: no-such-program")

    def test_full_disk_leaves_no_files_behind(self):
        real=tempfile.NamedTemporaryFile
        class Full:
            def __init__(self,**kwargs):
                self.f=real(**kwargs)
                self.name,self.failed=self.f.name,False
            def write(self,text):
                return len(text)
            def flush(self):
                raise OSError(28,"full")
            def close(self):
                self.f.close()
                if not self.failed:
                    self.failed=True
                    raise OSError(28,"full")
            def __enter__(self):
                return self
            def __exit__(self,*args):
                self.close()
        before=sorted(self.home.iterdir())
        with patch("model.tempfile.NamedTemporaryFile",Full):
            for _ in range(3):
                with self.assertRaises(OSError):
                    self.store.save("alarms.json",self.s)
        self.assertEqual(sorted(self.home.iterdir()),before)

    def test_tone_on_a_full_disk(self):
        full=OSError(28,"No space left on device")
        audio=Audio(self.c,self.store)
        audio.keep_tone()
        kept=(self.home/"tone.wav").read_bytes()
        for target in ("sound.render","sound.tempfile.TemporaryDirectory"):
            with patch(target,side_effect=full),patch("sound.synth",return_value=tone()),patch("sound.io.volume",return_value=None),patch("sound.io.play",return_value=True) as play:
                audio.keep_tone()
                self.assertTrue(audio.play(target,"wake",55).result(5))
                self.assertEqual([x.args[0] for x in play.call_args_list],[self.home/"tone.wav"])
        self.assertEqual((self.home/"tone.wav").read_bytes(),kept)
        self.assertEqual(list(self.home.glob("*.tmp")),[])

    def test_full_disk_still_unmutes_and_restores(self):
        current=[10,1]
        def mixer(value=None,device=""):
            if value:
                current[:]=value
            return current.copy()
        volume=Volume(self.store)
        with patch("sound.io.volume",side_effect=mixer),patch("model.atomic",side_effect=OSError(28,"full")):
            with contextlib.suppress(OSError):
                volume.boost(self.c,"")
            self.assertEqual(current,[60,0])
            with contextlib.suppress(OSError):
                volume.restore()
            self.assertEqual(current,[10,1])

    def test_broken_volume_files_do_not_stop_run(self):
        for text in ("","[]",'{"old":1}','{"old":[1,"a"],"target":[60,0],"device":""}'):
            for name in ("volume.json","volume.json.good"):
                (self.home/name).write_text(text,encoding="utf8")
            with contextlib.redirect_stderr(io.StringIO()),patch("sound.io.volume",side_effect=AssertionError):
                Volume(self.store).restore()
            self.assertEqual(json.loads((self.home/"volume.json").read_text("utf8")),{})
            self.assertFalse(self.store.warnings)

    def test_begin_drops_stale_playback(self):
        self.add()
        self.e.playing=ready(True)
        self.assertEqual(self.tick(60)["index"],1)

    def test_stop_after_phone_handoff(self):
        self.c.update(phone_start=["start"],phone_stop=["stop"])
        self.add()
        with patch("engine.background",return_value=ready(None)) as bg:
            self.tick(60)
            self.control("stop")
            self.assertEqual([x.args[1] for x in bg.call_args_list],[["start"],["stop"],["stop"]])

    def test_volume_and_login_query_get_ten_seconds(self):
        with patch("platform_io.WIN",True),patch("platform_io.ps",return_value=None) as ps:
            system.volume()
            system.startup()
        self.assertEqual([x.kwargs.get("timeout") for x in ps.call_args_list],[10,10])

    def test_slept_past_the_limit(self):
        for phase,day in (("sleep","2026-12-21"),("ring","2026-12-22"),("phone","2026-12-23")):
            if phase=="phone":
                self.c.update(phone_start=["start"],phone_stop=["stop"])
            self.t=self.clock.stamp(day,"07:59")
            self.add()
            with patch("engine.background",return_value=ready("")):
                self.tick(60)
                if phase=="sleep":
                    self.control("snooze")
                self.sound.play.reset_mock()
                self.assertIsNone(self.tick(7200),phase)
                self.assertEqual(self.s["events"][-1]["reason"],"missed")
                self.assertEqual(self.s["missed"][-1],day+" 08:00")
                self.sound.play.assert_not_called()
                self.tick(1)
                self.assertEqual(self.sound.play.call_args.args[0],"notice")

    def test_check_reads_volume(self):
        for value,mark in (([40,0],"✓ Volume readable"),(None,"✗ Volume readable")):
            with patch("platform_io.volume",return_value=value),patch("platform_io.startup",return_value=True),patch("platform_io.command",return_value=None):
                lines=alarm.checks(self.c,dict(alarms=[]))
            self.assertTrue(any(x.startswith(mark) for x in lines),lines)

    def test_heard_question_does_not_hold_run_lock(self):
        free=[]
        def answer(prompt):
            with system.exclusive(self.home/"run.lock"),system.exclusive(self.home/"command.lock"):
                free.append(True)
        with patch("alarm.Store",return_value=self.store),patch.object(alarm.App,"dispatch",return_value=dict(warnings=[],version=0)),patch("builtins.input",side_effect=answer):
            alarm.main(["test"])
        self.assertEqual(free,[True])

    def test_server_rejects_foreign_requests(self):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1",0))
            port=probe.getsockname()[1]
        app=Mock(c=dict(port=port),token="key")
        app.dispatch.return_value={}
        httpd=web.server(app)
        self.addCleanup(httpd.server_close)
        threading.Thread(target=httpd.serve_forever,daemon=True).start()
        self.addCleanup(httpd.shutdown)
        def status(method,headers):
            conn=http.client.HTTPConnection("127.0.0.1",port,timeout=5)
            try:
                body="{}" if "X-Token" in headers else None  # unread bodies reset the socket on Windows
                conn.request(method,"/action" if method=="POST" else "/state",body,headers)
                response=conn.getresponse()
                response.read()
                return response.status
            finally:
                conn.close()
        self.assertEqual(status("GET",{"Host":"evil"}),403)
        self.assertEqual(status("POST",{"Origin":"http://evil"}),403)
        self.assertEqual(status("POST",{}),403)
        self.assertEqual(status("POST",{"X-Token":"key"}),200)
        app.dispatch.assert_called_once()

    def test_backup(self):
        self.add()
        self.store.save("alarms.json",self.s)
        (self.home/"alarms.json").write_text("{",encoding="utf8")
        with contextlib.redirect_stderr(io.StringIO()),self.store.transaction(self.t) as s:
            self.assertEqual(s,self.s)
            self.assertTrue(self.store.warnings)

    def test_cli(self):
        with patch("alarm.App") as app,contextlib.redirect_stderr(io.StringIO()):
            for args in (["test","--sil"],["bad"]):
                with self.assertRaises(SystemExit):
                    alarm.main(args)
            app.assert_not_called()
        self.add()
        self.store.save("alarms.json",self.s)
        with patch("alarm.Store",return_value=self.store),patch("sound.io.play",side_effect=AssertionError),patch("sound.io.volume",side_effect=AssertionError):
            alarm.main(["test","--silent"])
        with self.store.transaction(self.t) as s:
            self.assertEqual(s,self.s)

    def test_phone(self):
        self.c.update(phone_start=["start"],phone_stop=["stop"])
        self.add()
        with patch("engine.background",return_value=ready(None)) as bg:
            self.assertEqual(self.tick(60)["phase"],"computer")
            self.assertEqual(bg.call_count,2)
            self.sound.play.assert_called_once()

    def test_phone_snooze(self):
        self.c.update(phone_start=["start"],phone_stop=["stop"])
        self.add()
        with patch("engine.background",return_value=ready("")) as bg:
            self.assertEqual(self.tick(60)["phase"],"phone")
            self.control("snooze")
            self.assertEqual(self.tick(600)["phase"],"computer")
            self.assertEqual(bg.call_count,2)

    def test_limits(self):
        for i in range(20):
            self.add()
        with self.assertRaises(ValueError):
            self.add()
        self.c["phrases"]=[["{bad}"],[],[],[]]
        with patch("platform_io.probes",return_value={"volume":(None,"")}):
            lines=alarm.checks(self.c,dict(alarms=[]))
            self.assertNotIn("✓",lines[0])
            self.assertIn("✗",lines[1])

    def test_web(self):
        host="127.0.0.1:8767"
        for h,o,key,expect in [(host,None,"",False),(host,None,"key",True),("evil",None,"key",False),
                                (host,"http://evil","key",False),(host,"http://"+host,"",True)]:
            headers={"Host":h,"X-Token":key}
            if o:
                headers["Origin"]=o
            self.assertEqual(allowed(headers,8767,"key",True),expect)
        self.add()
        with self.assertRaisesRegex(ValueError,"stale"):
            change(self.s,dict(op="remove",id=1,version=0),self.t,self.clock)
