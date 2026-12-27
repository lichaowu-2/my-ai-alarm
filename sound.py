import contextlib
import math
import os
import re
import struct
import sys
import tempfile
import threading
import time
import wave
from concurrent.futures import Future
from pathlib import Path

import platform_io as io
from model import WORDS, bad


def background(fn, *args):
    f = Future()
    def work():
        try:
            f.set_result(fn(*args))
        except Exception as e:
            f.set_exception(e)
    threading.Thread(target=work,daemon=True).start()
    return f


def phrase(c, clock, a, index, now):
    group = min(3,a["level"]+index)
    lines = [x for x in c["phrases"][group] if x.strip() and not bad(x)]
    if not lines:
        return ""
    dt = clock.local(now)
    weekday = WORDS[c["language"]]["weekdays"][dt.weekday()]
    return " ".join(x.format(time=dt.strftime("%H:%M"), date=dt.date(), weekday=weekday, label=a["label"])
                    for x in lines)


def tone():
    rate = 16000
    samples = [int(20000*(i/24000)*min(1,(24000-i)/400)*math.sin(2*math.pi*740*i/rate))
               for i in range(24000)]
    return rate,1,struct.pack("<24000h",*samples)


def render(path, pcm, gain):
    rate, channels, data = pcm
    with wave.open(str(path),"wb") as w:
        w.setparams((channels,2,rate,0,"NONE",""))
        w.writeframes(b"".join(struct.pack("<h",int(x*gain/100)) for x, in struct.iter_unpack("<h",data)))


@contextlib.contextmanager
def scratch():
    """a temporary folder, or None if the disk is too full for one"""
    try:
        folder = tempfile.TemporaryDirectory()
    except OSError:
        yield None
        return
    with folder as name:
        yield Path(name)


def synth(c,line,cancel):
    if not line:
        return
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder)/"speech.wav"
        for custom in ([True,False] if c["voice"] else [False]):
            if cancel.is_set():
                return
            path.unlink(missing_ok=True)
            try:
                if custom:
                    result = io.command([x.replace("{out}",str(path)) for x in c["voice"]],line,c["timeout"],cancel)
                else:
                    result = io.system_voice(line,path,c["timeout"],cancel)
                if result is not None:
                    with wave.open(str(path)) as w:
                        data = w.readframes(w.getnframes())
                        if data and w.getsampwidth()==2 and w.getframerate()>0:
                            return w.getframerate(),w.getnchannels(),data
            except (OSError,ValueError,wave.Error,EOFError,TimeoutError):
                continue


def pending(state):
    if state != {}:
        for pair in (state["old"],state["target"]):
            if len(pair)!=2 or not all(type(x) is int for x in pair):
                raise ValueError("bad volume")
        if not isinstance(state["device"],str):
            raise ValueError("bad device")


class Volume:
    def __init__(self,store):
        self.store = store
        self.unsaved = None

    def load(self):
        if self.unsaved:
            return self.unsaved
        try:
            return self.store.load("volume.json",{},pending)
        except OSError:
            return {}
        except (ValueError,KeyError,TypeError,AttributeError):
            # it only serves to put the volume back, so it must not keep the alarm from running
            print("volume.json and its copy are unreadable; starting it again, the volume is left as it is",file=sys.stderr)
            self.store.warnings = {x for x in self.store.warnings if not x.startswith("volume.json")}
            with contextlib.suppress(OSError):
                self.store.save("volume.json",{})
            return {}

    def restore(self,human=False):
        state = self.load()
        if state:
            device = state["device"]
            current = io.volume(device=device)
            if current is None:
                return
            if current == state["target"]:
                old = state["old"]
                target = [max(40,old[0]),0] if human else old
                if io.volume(target,device)!=target:
                    return
            self.unsaved = None
            self.store.save("volume.json",{})

    def boost(self,c,device):
        """True if the volume is now high enough to be heard"""
        old = io.volume(device=device)
        if old and (old[0]<40 or old[1]):
            target = [c["boost"],0]
            state = dict(old=old,target=target,device=device)
            try:
                self.store.save("volume.json",state)
                self.unsaved = None
            except OSError:  # full disk: unmute anyway and remember the old volume in memory
                self.unsaved = state
            old = io.volume(target,device)
        return bool(old and old[0]>=40 and not old[1])


class Audio:
    def __init__(self,c,store):
        self.c = c
        self.volume = Volume(store)
        self.lock = threading.Lock()
        self.cancel = threading.Event()
        self.cache = {}
        self.beep = tone()
        self.spare = store.home/"tone.wav"
        self.device = ""
        self.fallback = False
        self.session = None
        self.raised = None  # session and output whose volume is set up; from then on it is the user's to change
        self.tail = None
        self.started = None
        self.spoken = ""

    def keep_tone(self):
        """save the alert tone now, so that there is something to play if the disk fills up later"""
        fresh = self.spare.with_suffix(".tmp")
        try:
            render(fresh,self.beep,100)
            os.replace(fresh,self.spare)
        except OSError:
            with contextlib.suppress(OSError):
                fresh.unlink()

    def enqueue(self,fn):
        previous = self.tail
        def ordered():
            if previous:
                try:
                    previous.result()
                except Exception:
                    pass
            return fn()
        self.tail = background(ordered)
        return self.tail

    def prepare(self,line):
        cached = self.cache.get(line)
        if cached is None or (cached.done() and (cached.exception() or not cached.result())):
            if len(self.cache)>=6:
                self.cache.pop(next(iter(self.cache)))
            self.cache[line] = background(synth,self.c,line,threading.Event())
        return self.cache[line]

    def unmute(self,session):
        """before the first sound of a session on each output"""
        if session!="notice" and self.raised!=(session,self.device):
            with contextlib.suppress(OSError,ValueError):
                if self.volume.boost(self.c,self.device):
                    self.raised = session,self.device

    def stop(self,human=False,restore=True):
        self.cancel.set()
        self.session = None
        def finish():
            with self.lock:
                if restore:
                    self.raised = None
                    self.volume.restore(human)
        return self.enqueue(finish)

    def play(self,session,line,gain,live=None,silent=False):
        if self.session is not None and self.session != session:
            self.stop()
        self.cancel.set()
        event = self.cancel = threading.Event()
        first = self.session != session
        self.session = None if silent else session  # a silent test must not count as set up
        self.started = None
        self.spoken = ""
        voice = None if silent else self.prepare(line)
        def work():
            with self.lock, scratch() as folder:
                if event.is_set():
                    return False
                if first and not silent:
                    requested = self.c["device"]
                    self.device = requested if requested and requested in io.devices() else ""
                    self.fallback = requested != self.device
                    self.unmute(session)
                def output(pcm):
                    path = folder and folder/"round.wav"
                    try:
                        if not path:
                            raise OSError("no temporary folder")
                        render(path,pcm,gain)
                    except OSError:
                        if pcm is not self.beep or not self.spare.is_file():
                            raise
                        path = self.spare
                    if event.is_set():
                        return False
                    self.started = self.started or time.time()
                    if silent:
                        return True
                    if self.device:
                        if io.play(path,self.device,event):
                            return True
                        if event.is_set():
                            return False
                        self.device = ""
                        self.fallback = True
                        self.unmute(session)
                    return io.play(path,"",event)
                ok = False if session=="notice" else output(self.beep)
                if silent or event.is_set():
                    return ok
                future = voice
                actual = live() if live else line
                if actual != line:
                    future = self.prepare(actual)
                while not future.done():
                    if event.wait(.05):
                        return ok
                if live and live() != actual:
                    actual = live()
                    future = self.prepare(actual)
                    while not future.done():
                        if event.wait(.05):
                            return ok
                try:
                    pcm = future.result()
                    if pcm and not event.is_set():
                        self.spoken = actual
                        return output(pcm) or ok
                except OSError:  # full disk: the tone alone has to do
                    self.spoken = ""
                return ok
        return self.enqueue(work)
