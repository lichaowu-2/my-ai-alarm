# Manual acceptance · 1.0.2

[中文](MANUAL.zh-CN.md). Untested. These steps make sound and change local settings. Save work, use speakers at a safe level and note the original volume and login settings.

- [ ] Run check and test. Confirm intelligible speech and the rising alert. Start run and open the local page.
- [ ] Set an alarm three minutes ahead with a five-minute snooze. Mute the system. At the scheduled minute confirm unmute, temporary volume and sound. Press Snooze during playback. Check silence within half a second and no extension from pressing again. The system stays unmuted at the temporary volume while snoozing.
- [ ] Five minutes later confirm the next phrase and higher playback level. Press Stop. Verify silence within half a second, no further rounds, unmuted output and at least 40% system volume. Review status.
- [ ] Enable autostart on, restart once, log in and check status and the page without starting run manually. No console window may appear (the task runs pythonw.exe). On Windows inspect the battery flags, limited principal and unlimited duration.
- [ ] Set another alarm, sleep through it and resume over two minutes late. Expect a single spoken notice and a persistent banner, with no alarm rounds. Dismiss with a single click and reload.
- [ ] On the idle page check that the time left reads as hours and minutes and counts down. Run autostart off twice; the second run must not report an error.
- [ ] Remove test alarms, undo any temporary login entry with autostart off and restore your settings.
