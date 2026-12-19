# Minecraft hub – validation record

## Offline (PC, no device)

`python -B "Minecraft Java Server/tests/test_minecraft_hub.py"` – 18 tests: launcher retry and
store-Termux path, version validation (1.x and 26.x), Java major per version, start script uses the
JDK by full path, jar checksum check, reinstall keeps world/settings/plugins, software switch parks
plugins, fresh world keeps the old one recoverable, downgrade needs a yes, failed carry-over restores
the old server.

## Emulator run 1 – 2026-12-18 (AVD nas-validate, Android 14, x86_64, GitHub Termux)

Harness: `tests/emulator_acceptance.py`. Results (all PASS):

- target is a dedicated emulator
- host script over ADB: hub started in Termux from the typed command. The first typed command was
  lost and the launcher typed it again (the #27 retry path really ran)
- hub writes the launcher marker
- first install through the hub: Paper 26.3, state `JAVA_MAJOR=25`
- `openjdk-25` 25.0.5.1 installed from Termux and runs; start script calls it by full path
- Paper jar sha256 verified against the fill API
- server reaches "Done"; port 25565 accepts connections through the emulator NAT

Not completed: the run stopped after the first start (the harness session ended).

## Emulator run 2 – 2026-12-19 (same AVD, full harness incl. reinstall)

16/18 checks PASS; both FAILs were the harness, not the hub:

- everything from run 1 again (launcher, Paper 26.3, OpenJDK 25.0.5.1, jar sha256, "Done", port 25565)
- **reinstall keeps the world**: a marker file in the world and `ops.json` survive a reinstall, the
  previous jar is parked in `server.previous`, the reinstalled server reaches "Done" and serves 25565
- FAIL x2 "server stops on 'stop'": the server did stop and save (its log ends with all worlds saved and
  the worker pools terminating within 7 s), but the harness's `pgrep -f 'jar server.jar nogui'` matched
  its own `bash -c` command line and so always saw a running server. Fixed with the `[j]ar` pattern;
  the next emulator run confirms the check itself.

## Emulator run 3 – 2026-12-19 (same AVD, `--skip-host`)

16/16 PASS, including "server stops on 'stop'" after the first install and after the reinstall, so the
corrected stop check is confirmed. Reinstall again kept the world and `ops.json`.

## Needs a real phone

- ARM64 OpenJDK 25 performance and memory with a real world loaded
- LAN join over Wi-Fi from another device; playit/Pinggy tunnels
- F-Droid/Play Termux (not inspectable from ADB: the launcher types once and reports "not verifiable")
- vendor battery/background limits killing a long-running server
