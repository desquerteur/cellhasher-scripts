# Android NAS Hub

`cellhasher_android_nas_hub.py` turns an Android phone into a small multi-user WebDAV NAS running in
Termux. Cellhasher runs it on the PC side: it installs Termux if needed (GitHub build, SHA-256
checked), pushes the hub script and types the start command into Termux. Everything after that
happens in the hub's menu on the phone.

What you get on the phone:

- webdav **6.0.0** on port 8080 (changeable), data under `~/cellhasher-nas/data/storage`
- three users, each with its own folder under `users/`:
  - `admin`: full read/write on the whole NAS
  - `uploader`: read/write on `shared/upload` and its own folder, read-only on `shared/public`
  - `viewer`: read-only on `shared/public` and its own folder
- an optional Cloudflare quick tunnel for access from outside the LAN
- push/pull sync to an external target with rsync or rclone

Validation status: see [VALIDATION.md](VALIDATION.md).

## Running it

1. In Cellhasher, select the phones and run the script (`adb_path` and `devices` come from
   Cellhasher).
2. On each phone, Termux opens with the hub menu. Choose **Install or reinstall NAS**.
3. The passwords of the three users are shown **once** at the end of a first install. Write them
   down; the NAS stores only their bcrypt hashes and cannot show them again. Set new ones under
   *Users → Edit passwords*.
4. Connect from another device on the same Wi-Fi with a WebDAV client to `http://<phone-ip>:8080/`.

The launcher checks that the hub really started and types the command again if Termux dropped it
(up to 3 times). With a Play Store or F-Droid build of Termux the PC cannot look inside Termux, so
it types once and reports the result as "not verifiable"; check the phone screen.

## Security

- Passwords are stored only as bcrypt hashes in `etc/webdav.yaml`. The plain password goes to
  `webdav bcrypt` through stdin, never on a command line, and never into a log.
- Every webdav download is pinned to a version and its SHA-256 per architecture, checked before
  unpacking.
- **Tunnel:** it opens only when every check passes: the pinned webdav version is installed, the
  config has three valid hashes, the running server uses the saved config, and the published URL
  answers **401** without a login. If any check fails or cannot be made, the tunnel stays closed.
  A quick tunnel URL is public: anyone who has it can try to log in.

## Updating an existing NAS

Choose **Install or reinstall NAS** again. Files and logins are kept; plain-text passwords from an
older hub version are converted to hashes, and default passwords such as `admin123` are replaced
(the new ones are shown once).

The update is staged so the running NAS is never left broken:

1. The new program and config are prepared next to the old ones, without touching the running NAS.
2. The new version is started briefly on a free local port and must answer with a login request.
3. Only then the old NAS is stopped and the files are swapped. If the new NAS does not answer with
   401, the old one comes back automatically and the hub says so.
4. The old files, including any old config with a plain-text password, are deleted only after the
   new NAS works. An update interrupted at any point is finished or undone at the next hub start.

## The Android build of webdav (Play Store / F-Droid Termux)

The official webdav release is a static Linux binary. Some Termux builds start every program
through Android's linker (`/system/bin/linker64`), which refuses static binaries with
`unexpected e_type: 2`. The Play Store build of Termux is expected to do this.

The hub detects exactly that error and then installs webdav 6.0.0 built with `GOOS=android`
instead, from this repository's release
[`webdav-android-v6.0.0`](https://github.com/desquerteur/cellhasher-scripts/releases/tag/webdav-android-v6.0.0):

| Architecture | File | SHA-256 |
|---|---|---|
| x86_64 (emulators) | `android-amd64-webdav.tar.gz` | `d54de206b1c7000f3b20fad782055e796532adfe64e3b269d286876c30725c49` |
| arm64 (most phones) | `android-arm64-webdav.tar.gz` | `e8881aba166a4451cb5b01f938bf14063cefa1f1c521de3ef9db9280c17613fc` |
| armv7 (old phones) | `android-armv7-webdav.tar.gz` | `04c7d56c03af3e1d9e2cfe3bc950e894b3c313748f6b44f8e310dbd5e72d42d0` |

The source is the unchanged upstream tag v6.0.0 of `hacdias/webdav`. The build is reproducible:
`tools/build_android_webdav.ps1` (Go 1.27.5, `CGO_ENABLED=0`, `-trimpath`) followed by
`tools/pack_android_webdav.py` gives byte-identical archives. Any other start error still stops the
install and shows webdav's own output in `logs/install.log`.

## Real-phone test

What the emulator cannot prove. Use a spare phone without data you need; one phone per row is
enough. Record each result in [VALIDATION.md](VALIDATION.md) under "Still not verified on real
hardware".

| # | Phone / Termux | Steps | Expected |
|---|---|---|---|
| 1 | arm64 phone, Termux from GitHub (what the script installs) | Run the script from Cellhasher, install the NAS | Hub opens without retyping; install ends with three passwords; `webdav version` in Termux prints 6.0.0 |
| 2 | Same phone | From a laptop on the same Wi-Fi, open `http://<phone-ip>:8080/` in a WebDAV client | No login → 401; admin lists everything; viewer cannot write to `shared/public` |
| 3 | arm64 phone, **Termux from the Play Store** (uninstall the GitHub build first; the two cannot coexist) | Push and run the hub by hand: `bash /data/local/tmp/cellhasher_android_nas_hub.sh`, install | Install log says "This Termux starts programs through Android's linker…" and downloads the Android build; NAS starts and answers 401 |
| 4 | Same as 3 | Laptop test as in row 2 | Same as row 2 |
| 5 | Any of the above | *Tunnel → Start tunnel*, open the URL from mobile data | Without login 401; tunnel refuses to start if you first break the config (e.g. edit a hash) |
| 6 | Phone with an older NAS from hub 1.0/1.1 (webdav 5.x, plain passwords) | Run *Install or reinstall NAS* | Old files and the users' own passwords still work; no plain password left in `etc/` or in backups |
| 7 | armv7 phone (if available) | Rows 1–2 | Same as rows 1–2 |
| 8 | Any | Leave the NAS running with the screen off for an hour | Still reachable; if not, note the vendor and the battery setting that stopped it |

## Tests

- Offline: `python -B "Nas on Android/tests/test_nas_hub.py"` (PC only; one test needs real rsync
  and is skipped on Windows).
- Emulator: `tests/emulator_acceptance.py` and `tests/emulator_migration_scenario.py`. They refuse
  any serial that is not `emulator-N` or a device that does not report `ro.kernel.qemu=1`.
