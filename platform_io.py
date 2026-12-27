import contextlib
import os
import plistlib
import re
import shutil
import subprocess as sp
import sys
import time
from pathlib import Path

WIN = sys.platform == "win32"
MAC = sys.platform == "darwin"


@contextlib.contextmanager
def exclusive(path, wait=False):
    """wait: False, True (for ever) or a number of seconds"""
    end = time.monotonic()+(wait if wait is not True else 0)
    with path.open("a+b") as f:
        if WIN:
            import msvcrt
            f.seek(0)
            while True:
                try:
                    msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
                    break
                except OSError:
                    if wait is not True and time.monotonic()>=end:
                        raise
                    time.sleep(.01)
        else:
            import fcntl
            while True:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | (0 if wait is True else fcntl.LOCK_NB))
                    break
                except OSError:
                    if wait is True or time.monotonic()>=end:
                        raise
                    time.sleep(.01)
        yield


def command(args, data="", timeout=3, cancel=None):
    if not args or (WIN and args[0].lower().endswith((".bat",".cmd"))):
        return None
    try:
        with sp.Popen(args, stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.DEVNULL,
                      creationflags=sp.CREATE_NO_WINDOW if WIN else 0) as proc:
            end = time.monotonic()+timeout
            payload = data.encode("utf8")
            while time.monotonic() < end and not (cancel and cancel.is_set()):
                try:
                    out = proc.communicate(payload, timeout=.05)[0]
                    return out.decode("utf8","replace") if proc.returncode == 0 else None
                except sp.TimeoutExpired:
                    payload = None
            proc.kill()
    except (OSError, ValueError):
        pass
    return None


def unusable(args):
    """why command() cannot start this, or None"""
    found = shutil.which(args[0])
    if WIN:
        found = found or (args[0] if Path(args[0]).is_file() else None)
        if found and not found.lower().endswith((".exe",".com")):
            return "ignored, Windows can only start an .exe here (not .bat, .cmd or a script): "+args[0]
    return None if found else "program not found: "+args[0]


def ps(script, **kwargs):
    return command(["powershell.exe","-NoProfile","-NonInteractive","-Command",script], **kwargs)


CORE = """
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
[ComImport,Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")] class Enumerator {}
[ComImport,Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface Devices { void skip(); void Default(int flow,int role,out Device d); }
[ComImport,Guid("D666063F-1587-4E43-81F1-B948E807363F"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface Device { void Activate(ref Guid id,int ctx,IntPtr p,[MarshalAs(UnmanagedType.Interface)]out Endpoint e); }
[ComImport,Guid("5CDF2C82-841E-4546-9722-0CF74078229A"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface Endpoint {
 void a(); void b(); void c(); void d(); void Set(float x,IntPtr p); void f(); void Get(out float x);
 void h(); void i(); void j(); void k(); void Mute(bool m,IntPtr p); void Muted(out bool m);
}
public class Volume {
 public static string Run(int level,int mute) {
 Device d; ((Devices)new Enumerator()).Default(0,1,out d);
 Guid id=typeof(Endpoint).GUID; Endpoint e; d.Activate(ref id,23,IntPtr.Zero,out e);
 if(level>=0){e.Set(level/100f,IntPtr.Zero);e.Mute(mute==1,IntPtr.Zero);}
 float x; bool m; e.Get(out x);e.Muted(out m);
 return Math.Round(x*100)+" "+(m?1:0);
 }}
'@
"""


def devices():
    if WIN or MAC:
        return []
    return [s.split()[1] for s in (command(["pactl","list","short","sinks"]) or "").splitlines() if len(s.split())>1]


def volume(value=None, device=""):
    if WIN:
        n,m = value or (-1,0)
        out = ps(CORE+f"[Volume]::Run({n},{int(m)})",timeout=10)
        if out and re.fullmatch(r"\d+ [01]",out.strip()):
            return list(map(int,out.split()))
    elif MAC:
        if value:
            command(["osascript","-e",f"set volume output volume {value[0]} "+("with" if value[1] else "without")+" output muted"])
        out = command(["osascript","-e","get volume settings"]) or ""
        match = re.search(r"output volume:(\d+).*output muted:(true|false)",out)
        if match:
            return [int(match[1]),int(match[2]=="true")]
    else:
        sink = device or "@DEFAULT_SINK@"
        if value:
            command(["pactl","set-sink-volume",sink,str(value[0])+"%"])
            command(["pactl","set-sink-mute",sink,"1" if value[1] else "0"])
        v = re.search(r"(\d+)%",command(["pactl","get-sink-volume",sink]) or "")
        mute = (command(["pactl","get-sink-mute",sink]) or "").split()
        if v and mute and mute[-1] in ("yes","no"):
            return [int(v[1]),int(mute[-1]=="yes")]


def system_voice(line, path, timeout, cancel):
    if WIN:
        script = """$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.Speech
$s=New-Object System.Speech.Synthesis.SpeechSynthesizer
$s.SetOutputToWaveFile('"""+str(path).replace("'","''")+"""')
$reader=New-Object IO.StreamReader([Console]::OpenStandardInput(),[Text.Encoding]::UTF8)
$s.Speak($reader.ReadToEnd());$s.Dispose()"""
        return ps(script,data=line,timeout=timeout,cancel=cancel)
    args = (["say","--file=-","--file-format=WAVE","--data-format=LEI16@22050","-o",str(path)]
            if MAC else [shutil.which("espeak-ng") or "espeak","--stdin","-w",str(path)])
    return command(args,line,timeout,cancel)


def play(path, device, cancel):
    p = str(path)
    if WIN:
        import winsound
        try:
            winsound.PlaySound(p,winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
            import wave
            with wave.open(p) as w:
                cancel.wait(w.getnframes()/w.getframerate()+.05)
            winsound.PlaySound(None,0)
            return True
        except RuntimeError:
            return ps("$ErrorActionPreference='Stop';(New-Object Media.SoundPlayer '"+
                      p.replace("'","''")+"').PlaySync()",timeout=90,cancel=cancel) is not None
    if device:
        return try_players([["paplay","--device="+device,p]],cancel)
    choices = ([["afplay",p],["ffplay","-nodisp","-autoexit",p]] if MAC else
               [["paplay",p],["aplay",p],["pw-play",p]])
    return try_players(choices,cancel)


def try_players(choices,cancel):
    for args in choices:
        if cancel.is_set():
            return False
        if command(args,timeout=90,cancel=cancel) is not None:
            return True
    return False


def startup(mode=None):
    python = Path(sys.executable)
    if WIN and python.with_name("pythonw.exe").exists():
        python = python.with_name("pythonw.exe")  # no console window to close by accident
    args = [str(python),"-B",str(Path(__file__).with_name("alarm.py").resolve()),"run"]
    if WIN:
        task = "MyAIAlarm"
        if not mode:
            out = ps("""$ErrorActionPreference='Stop'
$task=Get-ScheduledTask | Where-Object TaskName -eq MyAIAlarm
if ($task -and $task.State -ne 'Disabled' -and $task.Triggers.Enabled -contains $true) {'yes'} else {'no'}""",timeout=10)
            return None if out is None else out.strip()=="yes"
        if mode=="off":
            script = """
$task=Get-ScheduledTask | Where-Object TaskName -eq MyAIAlarm
if ($task) {Unregister-ScheduledTask MyAIAlarm -Confirm:$false}"""
        else:
            exe = args[0].replace("'","''")
            params = sp.list2cmdline(args[1:]).replace("'","''")
            script = f"""
$u=[Security.Principal.WindowsIdentity]::GetCurrent().Name
$a=New-ScheduledTaskAction -Execute '{exe}' -Argument '{params}'
$t=New-ScheduledTaskTrigger -AtLogOn -User $u
$p=New-ScheduledTaskPrincipal -UserId $u -LogonType Interactive -RunLevel Limited
$s=New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero)
Register-ScheduledTask {task} -Action $a -Trigger $t -Principal $p -Settings $s -Force"""
        return ps("$ErrorActionPreference='Stop';"+script,timeout=15) is not None
    path = Path.home()/("Library/LaunchAgents/local.my-ai-alarm.plist" if MAC else ".config/autostart/my-ai-alarm.desktop")
    if not mode:
        return path.is_file()
    if mode=="off":
        path.unlink(missing_ok=True)
    else:
        path.parent.mkdir(parents=True,exist_ok=True)
        if MAC:
            path.write_bytes(plistlib.dumps(dict(Label="local.my-ai-alarm",ProgramArguments=args,RunAtLoad=True)))
        else:
            line = " ".join('"'+x.replace("%","%%").replace('"','\\"')+'"' for x in args)
            path.write_text("[Desktop Entry]\nType=Application\nName=My AI Alarm\nExec="+line+"\n",encoding="utf8")
    return True


def probes():
    sleep = [None,None]
    if WIN:
        out = command(["powercfg","/query","SCHEME_CURRENT","SUB_SLEEP","STANDBYIDLE"]) or ""
        values = re.findall(r"0x([0-9a-fA-F]+)",out)
        if len(values)>=2:
            sleep = [int(x,16)==0 for x in values[-2:]]
    elif MAC:
        out = command(["pmset","-g","custom"]) or ""
        for i,key in enumerate(["AC Power","Battery Power"]):
            block = out.partition(key)[2].split("Power:")[0]
            match = re.search(r"(?m)^\s*sleep\s+(\d+)",block)
            if match:
                sleep[i] = int(match[1])==0
    else:
        if "GNOME" in os.environ.get("XDG_CURRENT_DESKTOP",""):
            for i,source in enumerate(("ac","battery")):
                setting = command(["gsettings","get","org.gnome.settings-daemon.plugins.power",
                                   "sleep-inactive-"+source+"-type"],timeout=.5)
                if setting:
                    sleep[i] = setting.strip()=="'nothing'"
    players = ["afplay","ffplay"] if MAC else ["paplay","aplay","pw-play"]
    return {"AC sleep":(sleep[0],"disable automatic sleep"),
            "Battery sleep":(sleep[1],"disable automatic sleep"),
            "Login entry":(startup(),"run autostart on"),
            "Volume readable":(volume() is not None,"check the output device and mixer permissions"),
            "Playback":(None if WIN or any(map(shutil.which,players)) else False,"install a WAV player and run test")}
