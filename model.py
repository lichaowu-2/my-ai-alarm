import json
import os
import re
import secrets
import sys
import tempfile
import threading
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path

VERSION = "1.0.2"
ROOT = Path(__file__).resolve().parent
HOME = Path(os.environ.get("MY_AI_ALARM_HOME") or Path.home() / ".my-ai-alarm")
WORDS = json.loads((ROOT / "words.json").read_text("utf-8-sig"))
DEFAULT = json.loads((ROOT / "config.example.json").read_text("utf-8-sig"))
DAY = timedelta(days=1)
LOCK = threading.RLock()
UNSAVED = "alarms.json cannot be saved; keeping the current state in memory until it can"
UNCOPIED = " is saved, but its backup copy cannot be written"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def bad(line):
    return re.search("[{}]", re.sub(r"\{(time|date|weekday|label)\}", "", line))


def configuration(raw):
    c = {**DEFAULT, **raw}
    require(c["language"] in WORDS, "language: zh/en")
    for k, low, high in [("port", 1, 65535), ("rounds", 1, 500),
                         ("interval_minutes", 1, 1440), ("boost", 40, 100),
                         ("timeout", 1, 120), ("phone_minutes", 1, 1440)]:
        require(type(c[k]) is int and low <= c[k] <= high, f"{k}: {low}-{high}")
    for k in ("voice", "phone_start", "phone_stop"):
        require(isinstance(c[k], list) and all(isinstance(x, str) for x in c[k]), k+" needs an argument array")
    require(not c["voice"] or any("{out}" in x for x in c["voice"]), "voice needs {out}")
    require(bool(c["phone_start"]) == bool(c["phone_stop"]), "set both phone commands")
    require(isinstance(c["device"], str), "device needs a name")
    require(isinstance(c["levels"],list) and len(c["levels"]) == 3 and all(type(x) is int and 1 <= x <= 100 for x in c["levels"]), "three levels 1-100")
    if c["phrases"] is None:
        c["phrases"] = WORDS[c["language"]]["phrases"]
    require(isinstance(c["phrases"],list) and len(c["phrases"]) == 4 and all(isinstance(g, list) and all(isinstance(x, str) for x in g)
                                             for g in c["phrases"]), "four phrase arrays required")
    return c


def validate(a):
    require(re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", str(a["at"]), re.ASCII), "time: HH:MM (00:00-23:59)")
    require(isinstance(a["days"], list) and all(type(x) is int and 1 <= x <= 7 for x in a["days"]), "days: 1-7")
    require(type(a["enabled"]) is bool, "enabled: boolean")
    require(isinstance(a["label"], str) and len(a["label"]) <= 200, "label: maximum 200 characters")
    for k, values in dict(level=range(3), minutes=[5,10,15,20,30], count=range(6)).items():
        require(type(a[k]) is int and a[k] in values, f"{k}: {list(values)}")


def moment(x):
    return type(x) in (int,float) and 0 <= x < 3e10  # false for NaN; later dates do not convert on Windows


def validate_active(r):
    """tick must be able to work with whatever passes, otherwise nothing rings any more"""
    require(isinstance(r,dict), "bad active session")
    validate(r["alarm"])
    require(type(r["alarm"]["id"]) is int and isinstance(r["id"],str) and r["phase"] in ("computer","phone","sleep") and
            moment(r["due"]) and moment(r["next"]) and
            all(r[k] is None or moment(r[k]) for k in ("actual","until")) and
            all(type(r[k]) is int for k in ("index","limit","left")) and
            0 <= r["index"] <= r["limit"] <= 1000 and r["left"] >= 0 and
            isinstance(r["log"],list) and all(isinstance(x,dict) and moment(x["time"]) for x in r["log"]), "bad active session")


def read_json(path):
    return json.loads(path.read_text("utf-8-sig"))


def atomic(path, obj):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf8") as f:
        tmp = Path(f.name)
        try:
            json.dump(obj, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        except Exception:
            try:
                f.close()  # on a full disk this fails as well
            except OSError:
                pass
            tmp.unlink()
            raise
    try:
        try:
            same = read_json(tmp) == obj
        except ValueError:
            same = False
        if not same:
            raise OSError("write verification failed")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


class Store:
    def __init__(self, home=HOME):
        self.home = home
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.warnings = set()
        self.unsaved = self.failure = None

    def save(self, name, value):
        """once the main file is replaced the change counts; load tries a failed copy again"""
        atomic(self.home/name, value)
        self.copy(name, value)

    def copy(self, name, value):
        try:
            atomic(self.home/(name+".good"), value)
        except OSError:
            self.warnings.add(name+UNCOPIED)
        else:
            self.warnings.discard(name+UNCOPIED)

    def load(self, name, initial, check=lambda x: None):
        path = self.home/name
        backup = self.home/(name+".good")
        if not path.exists() and not backup.exists():
            self.save(name, initial)
        try:
            obj = read_json(path)
            json.dumps(obj,ensure_ascii=False).encode("utf8")  # half a character (\ud800) reads but cannot be written
            check(obj)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            problem = f"{name} unreadable ({type(e).__name__}: {e})"
            if not backup.exists():
                raise ValueError(problem) from e
            msg = problem+", using last valid copy"
            if msg not in self.warnings:
                print(msg, file=sys.stderr)
            self.warnings.add(msg)
            obj = read_json(backup)
            check(obj)
        else:
            try:
                same = backup.read_bytes() == path.read_bytes()
            except OSError:
                same = False
            if same:
                self.warnings.discard(name+UNCOPIED)
            else:
                self.copy(name, obj)
        return obj

    @contextmanager
    def transaction(self, now, keep=False):
        with LOCK:
            def check(s):
                for key in initial:
                    require(type(s[key]) is type(initial[key]) or key == "active" or
                            (key=="cursor" and moment(s[key])), "bad state")
                if s["active"] is not None:
                    validate_active(s["active"])
                for a in s["alarms"]:
                    validate(a)
                    for k in ("id","since","date","skip","changes","done"):
                        require(k in a, "incomplete alarm")
                    require(isinstance(a["changes"],dict) and isinstance(a["done"],list) and
                            moment(a["since"]) and type(a["id"]) is int,"bad schedule")
                    if not a["days"]:
                        date.fromisoformat(a["date"])
                    if a["skip"]:
                        date.fromisoformat(a["skip"])
                    for d,t in a["changes"].items():
                        date.fromisoformat(d)
                        validate(dict(a,at=t))
            initial = dict(alarms=[], version=0, serial=0, cursor=now-1, active=None,
                           history=[], events=[], missed=[])
            if self.unsaved is None:
                s = self.load("alarms.json", initial, check)
            else:
                s = json.loads(json.dumps(self.unsaved))
            before = json.dumps(s)
            yield s
            changed = json.dumps(s) != before
            if changed or self.unsaved is not None:
                try:
                    self.save("alarms.json", s)
                except OSError as e:
                    if keep:
                        if self.unsaved is None:
                            print(UNSAVED, e, file=sys.stderr)
                        self.unsaved, self.failure = s, e
                        self.warnings.add(UNSAVED)
                    elif changed:
                        raise
                else:
                    self.unsaved = self.failure = None
                    self.warnings.discard(UNSAVED)


class AlreadyRunning(ValueError):
    pass


class Clock:
    zone = None

    def local(self, ts):
        return datetime.fromtimestamp(ts,self.zone).replace(tzinfo=None)

    def stamp(self, day, at):
        wall = datetime.fromisoformat(str(day)+"T"+at)
        for _ in range(1441):
            candidates = [wall.replace(tzinfo=self.zone,fold=i).timestamp() for i in (0,1)]
            valid = [t for t in candidates if self.local(t) == wall]
            if valid:
                return min(valid)
            wall += timedelta(minutes=1)
        raise ValueError("invalid local date")


def occurrences(clock, a, start, end=None):
    if not a["enabled"]:
        return
    start = max(start, a["since"])
    d = clock.local(start).date()
    last = clock.local(end).date() if end is not None else d + DAY*(15+7*len(a["done"]))
    if not a["days"]:
        d = date.fromisoformat(a["date"])
        last = d
    while d <= last:
        key = str(d)
        if (not a["days"] or d.isoweekday() in a["days"]) and key not in a["done"] and key != a["skip"]:
            t = clock.stamp(d, a["changes"].get(key, a["at"]))
            if t >= start and (end is None or t <= end):
                yield t, key
        d += DAY


def upcoming(clock, a, now):
    return next(occurrences(clock, a, now), (None, None))


def change(s, p, now, clock):
    require(p["version"] == s["version"], "stale")
    op = p["op"]
    items = s["alarms"]
    if op == "add":
        require(len(items) < 20, "maximum 20 alarms")
        s["serial"] += 1
        a = dict(id=s["serial"], days=[], enabled=True, label="", level=1, minutes=10,
                 count=3, changes={}, done=[], skip=None, date=None, since=now)
        items.append(a)
        old = None
    else:
        a = next((x for x in items if x["id"] == p["id"]), None)
        require(a, "unknown alarm id")
        old = json.loads(json.dumps(a))
    if op in ("add","edit"):
        fields = {"at","days","enabled","label","level","minutes","count"}
        require(set(p["fields"]) <= fields, "unknown field")
        a.update(p["fields"])
        validate(a)
        a["days"] = sorted(set(a["days"]))  # the page sends them in order, the command line as typed
        if not old or sorted(set(old["days"])) != a["days"] or any(old[k] != a[k] for k in ("at","enabled")):
            # a day that already rang (perhaps early) rings again only if the time itself changes
            same = old and old["at"] == a["at"] and (a["days"] or old["days"])
            a.update(since=now, skip=None, changes={}, date=None, done=a["done"] if same else [])
            if not a["days"]:
                d = clock.local(now).date()
                while clock.stamp(d, a["at"]) < now or str(d) in a["done"]:
                    d += DAY
                a["date"] = str(d)
    elif op == "remove":
        items.remove(a)
    elif op == "skip":
        if p.get("undo"):
            a["skip"] = None
        else:
            require(not a["skip"], "already skipped")
            a["skip"] = upcoming(clock,a,now)[1]
            require(a["skip"], "no upcoming alarm")
    elif op == "once":
        key = p["date"]
        require(re.fullmatch(r"\d{4}-\d\d-\d\d", key, re.ASCII), "date: YYYY-MM-DD")
        d = date.fromisoformat(key)
        validate(dict(a, at=p["at"]))
        require(clock.stamp(d,p["at"]) >= now, "that date and time has already passed")
        require(a["enabled"] and (d.isoweekday() in a["days"] or key==a["date"])
                and key not in a["done"] and key != a["skip"], "this alarm does not ring on that date (other weekday, skipped, switched off or already rang)")
        a["changes"][key] = p["at"]
    else:
        raise ValueError("unknown operation")
    s["version"] += 1
    s["history"] = (s["history"]+[dict(time=now, before=old, after=None if op=="remove" else json.loads(json.dumps(a)))])[-100:]
