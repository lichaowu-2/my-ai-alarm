# Adapting my-ai-alarm 1.0.2

[中文](ADAPTING.zh-CN.md) · [Usage](../README.md)

| File | Responsibility |
| --- | --- |
| alarm.py | Arguments, local client, checks and service lifecycle |
| model.py | Validation, storage, revisions and local calendar calculations |
| engine.py | Due alarms, recovery, phone handoff and snooze state |
| sound.py | Speech preparation, generated alert, per-round gain and volume policy |
| platform_io.py | Instance locks, subprocesses, players, devices, mixer, power probes and login entries |
| web.py | Loopback HTTP, origin checks and action routing |
| index.html | Layout, forms, one-second polling and immediate controls |
| words.json | Both languages and default speech |
| config.example.json | Defaults for new profiles |
| tests/ | Offline unittest suite |

## Common changes

Edit the data directory's config.json and restart. Keep UTF-8. Set language to en or zh. Override phrases with four arrays of strings. Use only {time}, {date}, {weekday}, {label}. Check rejects a line containing unknown braces. A round speaks every usable line of its group; later rounds stay on the last group. Set rounds (1–500), interval_minutes (1–1440), levels (three playback percentages from 1 to 100) and boost (40–100). A single round uses the starting level.

For a different voice use an argument array such as `["my-voice", "--wav", "{out}"]`. The trusted executable must consume UTF-8 text from standard input and write a 16-bit PCM WAV before exiting successfully. There is no shell. timeout in seconds (1–120) applies per synthesis or phone command. Avoid wrappers that leave child processes running. On Windows the first item must be an .exe: .bat, .cmd and script files are ignored, which run and check report. Use full paths, because the working folder differs at login. The same applies to phone_start and phone_stop. An empty voice array uses local speech. Set device to a sink name from devices or leave empty.

Edit the CSS in index.html for appearance and words.json for captions. Keep user text in textContent. The alarm list, active session and history share a transaction. Change upcoming and occurrences together when altering calendar rules. A skip binds to a local date. The scheduler uses the first valid minute after a gap and the first occurrence in a fold.

## Invariants

1. Always attempt audible output. Preserve the generated tone, fallback voice and alternate player.
2. Stop immediately. Cancel queued playback, check the session ID and never retry a failed control request.
3. A read error must never mean an empty alarm list. Preserve the validated backup.
4. Do not replay missed alarms beyond the two-minute grace period.
5. Parse all arguments before touching playback. Unknown options must stay silent.

Run `python -B -m unittest discover -v` and use the [manual checklist](MANUAL.md) separately.

You can add your own phrase translations.
