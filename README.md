# my-ai-alarm 1.0.2

**Lets your AI assistant (or you) set, change and stop alarms on your computer from the command line. Alarms ring with a spoken label, and you stop or snooze them on a browser page.**

Needs Python 3.9+ (standard library only, nothing to install), no internet · Windows, macOS or Linux speech tools · [中文](README.zh-CN.md)

**No alarm will sound while the computer is asleep, logged out, stuck at login after a restart, shut down or out of power. Set a backup phone alarm for anything important.** The app cannot wake the computer or tell whether you are awake.

We use this approach ourselves and put it on GitHub for anyone who might find it useful. Maintenance is infrequent and we do not accept pull requests. This version is a rewrite and has not had long-term use by us.

## First run

Extract to a permanent folder. Run these commands there with Python 3.9+ and its standard library. Use py -3 on Windows or python3 on Unix if necessary. Check your output device first. The audible test may raise low volume and unmute it temporarily.

```sh
python -B alarm.py test
python -B alarm.py check
python -B alarm.py add --at 07:30 --days 1 2 3 4 5 --label "Work"
python -B alarm.py run
```

Keep run open and visit http://127.0.0.1:8767/ . The page updates every second. Press Ctrl+C to exit. If another program uses port 8767, change port in config.json and restart run (see [If the page does not open](#if-the-page-does-not-open)). For English, set language to en in config.json and restart. Use a second terminal for controls. Replace 1 with the ID from list.

```sh
python -B alarm.py list
python -B alarm.py edit 1 --level soft --minutes 5 --count 2
python -B alarm.py skip 1
python -B alarm.py skip 1 --undo
python -B alarm.py once 1 --date YYYY-MM-DD --at 08:15
python -B alarm.py status
python -B alarm.py snooze
python -B alarm.py stop
python -B alarm.py remove 1
```

For once, replace YYYY-MM-DD with a coming date on which that alarm is due to ring; list shows the next one. snooze and stop only work while an alarm is ringing or snoozing; otherwise they report no running alarm.

Use weekdays 1–7 starting Monday. Omit --days to add a one-time alarm or pass an empty --days to convert an existing one. Use --enabled or --no-enabled to toggle. Choose soft, normal or loud, 5/10/15/20/30 minutes and 0–5 snoozes. Limit 20 alarms. A past time means tomorrow for a new one-time alarm. It disables after firing, being missed or skipped. Changing the time, days or switch clears skips and date overrides. A day that already rang, even early through once, does not ring again unless you change the time. The exception is a one-time alarm that rang early through once: switching it on again sets it for its own time, which can still be the same day.

Use Stop or Snooze on the ringing page. Snooze only silences the sound; a temporarily raised system volume stays until this alarm ends. Snooze cannot extend an existing wait. It continues with the next round and adds three rounds if used on the last. A later alarm replaces the current one. Delays up to two minutes still ring. Longer delays produce a missed notification only, also when the computer sleeps through a snooze or a ringing alarm until more than two minutes past its time limit. A manual stop leaves audio unmuted at a minimum of 40%. Other endings restore previous settings. Manual volume changes take precedence, also after a snooze: the next round leaves the volume where you put it, even if that is low or muted. Restarting run during a snooze sets it up again. If an alarm moves from the output named in device to the default one (only Linux can name one), the new output is set up too, and only the last one set up is restored at the end. The program cannot tell when the system itself switches its default output: if the new one is muted, the remaining rounds of that alarm may be silent.

## If the page does not open

If the port cannot be used, the alarm still runs and rings. run shows the port and writes it to error.log, then tries again every 15 seconds; the page works as soon as the port is free. To use another port, change port in config.json in the data folder and restart run.

Meanwhile stop, snooze and the other commands work through the data folder instead, except test: run finds them there and carries them out. If run does not answer, status, list and check show what is on disk and say so; other commands that were already handed over report an unclear result: they may or may not have been carried out, so check before repeating them. If another alarm begins before a stop or snooze gets there, that alarm is normally left alone and you are asked to run the command again. The command line first checks that the program on the port is this alarm and never sends its token to another one. If stop reports that it was not done or that the result is unclear, and the alarm is still ringing, press Ctrl+C in the window of run. For a copy started at login, see the next section.

## Login and checks

Run `python -B alarm.py autostart on` to enable at next login, off to remove. Windows uses a limited interactive scheduled task, allowed to start and continue on battery with unlimited execution time (zero avoids the default three-day cutoff). macOS uses a user LaunchAgent and Linux needs an XDG autostart desktop. Set any custom home in your login environment too. On Windows the login entry uses pythonw.exe when it is next to the Python that installed it, so no window appears. Errors from run are written to error.log in the data folder (the last 100 KB). To quit that background copy, run `Stop-ScheduledTask MyAIAlarm` in PowerShell; autostart off only removes the entry.

Saving triggers a silent check. Failures are advisory. add, edit and check also say so when run is not open, because nothing rings then. If another command is still working when run starts, run waits for it, up to five minutes; if a run is already open, the second one exits at once. "Volume readable" only means the system volume could be read; it does not change it to find out. Check unknowns yourself, especially AC and battery sleep, mixer permissions and actual playback. The program leaves power settings alone. test --silent simulates a round without calling external speech, mixer or playback tools.

## Words and data

Data lives in `~/.my-ai-alarm` or MY_AI_ALARM_HOME. First use creates config.json. Edit using the [example](config.example.json) and restart. UTF-8 with or without a BOM is accepted. If a file cannot be used, the last valid copy is used and the page and check show what is wrong. This covers files that cannot be read and values of the wrong type or range, not values that are plausible but wrong. If alarms.json and its copy are both damaged, nothing rings until you repair or delete them. Choose zh or en. Set phrases to null for [factory lines](words.json) or supply four arrays like these.

```json
[["Good morning."],["It is {time}."],["Today is {weekday}, {date}."],["Get up for {label}.","It is {time} already."]]
```

Each round speaks every usable line of one group in order, starting in group one, two or three and moving up one group per round. Later rounds stay on group four. Unknown placeholders discard the line. Defaults give ten rounds three minutes apart. See [Adapting](docs/ADAPTING.md).

alarms.json includes schedules, revision, active session, last 100 edits and events each, and missed notices. Timestamps are epoch seconds. volume.json holds pending restoration; if it and its copy are both unreadable, the alarm starts anyway and leaves the volume as it is. Keep token.json and token.json.good private: both hold the token. The .good files are last valid copies. Avoid editing schedules on disk while running. If alarms.json cannot be written (full disk, locked file), the running program keeps the current alarm in memory so Stop and Snooze still work, on the page and on the command line, shows a warning and refuses edits. If only the .good copy cannot be written, the change counts as saved, a warning appears and the copy is tried again. That memory is lost when it exits. If the disk is too full for speech, the alarm plays the alert tone that run saved as tone.wav when it started, and still unmutes. After changing the system time zone, restart run; following the change without a restart is untested.

## Limits

Windows uses System.Speech and winsound, macOS say and afplay, Linux espeak-ng or espeak, paplay/aplay/pw-play and pactl. Missing tools, voices or hardware limit functionality. Speech failure leaves a generated alert tone. All players failing can mean silence. Run devices to list outputs. Selection requires Linux pactl and paplay. Other platforms use the default. Windows had simulated tests only. Real playback and startup are untested. macOS and Linux are untested.

Phone first is off by default and untested. Configure both phone_start and phone_stop as argument arrays. The default wait is five minutes. Failure or timeout switches to computer audio. Dismissing on the phone cannot notify this app. Only Stop on the page or CLI counts. Stop also runs phone_stop after the computer has taken over. Snoozing during phone ringing resumes on the computer. Restore any external volume changes in the stop command. Test both commands yourself and use trusted local programs only. On Windows a .bat, .cmd or script file is not run, here or in voice: name an .exe, for example python.exe followed by the script path. check reports such entries and programs it cannot find.

For phone control, configure your own password-protected forwarder supporting POST and preserving local Host and Origin checks. Never expose the port publicly.

## Changes

1.0.2

- If the web port is taken, the alarm runs and rings anyway, says which port it is and retries until the page opens.
- Without the page, stop, snooze and most other commands still work, and the token is not sent to another program on that port.
- once explains whether the date has passed or the alarm does not ring that day. The example no longer contains a fixed date.
- run waits for another command to finish instead of exiting.
- On a full disk the alarm plays a saved alert tone and still unmutes.
- Failed saves on a full disk no longer leave temporary files behind.
- Unreadable volume.json files no longer keep run from starting.
- check and run report .bat, .cmd and missing programs in voice, phone_start and phone_stop.
- add, edit and check say when run is not open.
- stop and snooze from the command line also work while alarms.json cannot be saved and the page is not open, as long as run responds. Edits made at that time are refused instead of being lost later.
- An active session in alarms.json with values of the wrong type or range, or text that cannot be saved, no longer blocks every attempt; the last valid copy is used. If the copy is damaged too, it still does.
- An edit that was saved is no longer reported as failed when only the backup copy could not be written.
- After a snooze the volume you set yourself is kept.
- Without the page, stop and snooze normally no longer reach the next alarm if it has only just begun. The exception is an alarm that begins while the command is still checking the port, which takes a few seconds at most. Also, a command that timed out no longer affects the one after it.
- When run does not respond, commands already handed over report an unclear result instead of "not done".
- If the selected output fails during an alarm, the default output is unmuted as well.
- Restarting run just as a snooze ends no longer repeats the previous round, and the order of days no longer clears a skip.
- Added .gitignore.

Close a running copy before replacing the files.

[Manual acceptance](docs/MANUAL.md) · [MIT](LICENSE) · LICHAOWU
