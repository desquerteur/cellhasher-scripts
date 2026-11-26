# cellhasher-scripts

Python scripts for [Cellhasher](https://github.com/CellHasher/Beta-Cellhasher)
phone-farm controllers. Each script runs on the host PC, talks to the selected
Android phones over ADB and sets up a service inside
[Termux](https://github.com/termux/termux-app) – no root required.

| Folder | Script | What it does |
| --- | --- | --- |
| [`Crafty on Android`](Crafty%20on%20Android/README.md) | `crafty_android_installer.py` | Crafty Controller (HTTPS web panel for Minecraft servers) in an Ubuntu PRoot, start at boot, LAN tuning. Also runs directly in Termux. Has its own docs and tests. |
| `Minecraft Java Server` | `minecraft_android_server_hub.py` | Interactive Termux menu: install Paper/Vanilla/Fabric/Bukkit, set RAM, add Modrinth/CurseForge mods, remote access via playit or Pinggy. |
| `Nas on Android` | `cellhasher_android_nas_hub.py` | Multi-user WebDAV NAS ([hacdias/webdav](https://github.com/hacdias/webdav)) with optional Cloudflare quick tunnel and rclone/datakeeper sync. |
| `openclaw` | `openclaw_android_termux_installer.py` | OpenClaw in an Ubuntu `proot-distro` with Node.js 22, launched in a visible Termux session for onboarding. |
| `1-Template` | – | Reference copies of Cellhasher example scripts (stored as `.md`). Not maintained; use them as a starting point for new scripts. |

## Using a script with Cellhasher

Add the `.py` file as a Python script in Cellhasher, select the phones and run
it. Cellhasher passes two environment variables:

- `adb_path` – path to the `adb` binary (default: `adb` on `PATH`)
- `devices` – space-separated ADB serials of the selected phones

Each script exposes a `SCRIPT_META` dictionary (name, category, duration, ...)
that Cellhasher reads.

## Running from a PC without Cellhasher

Python 3.9+ and Android platform-tools are enough:

```sh
devices="SERIAL1 SERIAL2" python "Nas on Android/cellhasher_android_nas_hub.py"
```

`Crafty on Android` takes command-line flags instead – see its README.

## What the scripts change on a phone

- Install Termux from the official GitHub release if it is missing. The APK
  is downloaded over verified TLS and checked against its published SHA-256.
- Grant Termux storage/notification permissions and may set
  `stay_on_while_plugged_in`.
- Push a setup script to `/data/local/tmp`, open Termux and type the command
  to run it, so every step is visible on the phone.

ADB automation of Termux internals (`run-as com.termux`) only works with the
GitHub (debug) build of Termux, not with the F-Droid or Play Store build.

## Security notes

- The NAS generates random passwords on first run and shows them after
  install; it refuses to open the public tunnel while a known default
  password is still in use.
- Everything that listens on the network (NAS, Crafty, Minecraft) is reachable
  by every device on the same LAN. Use trusted networks.

## Development

```sh
pip install ruff
ruff check --select E9,F,B .
python -m unittest discover -s "Crafty on Android/tests"
```

Code, comments, commits and docs are in English.
