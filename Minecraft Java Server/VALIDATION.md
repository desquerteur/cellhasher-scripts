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

Not completed: the run stopped after the first start (the harness session ended), so
**reinstall keeps the world** has only offline coverage so far. It is the next emulator step.

## Needs a real phone

- ARM64 OpenJDK 25 performance and memory with a real world loaded
- LAN join over Wi-Fi from another device; playit/Pinggy tunnels
- F-Droid/Play Termux (not inspectable from ADB: the launcher types once and reports "not verifiable")
- vendor battery/background limits killing a long-running server
