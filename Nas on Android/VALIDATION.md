# Validation — 2026-12-17, updated 2026-12-18

## What was broken

- **No new install started.** The hub always downloaded the latest
  [hacdias/webdav](https://github.com/hacdias/webdav). v6.0.0 (9 Dec 2026)
  accepts only bcrypt password hashes, so the plain-text config the hub wrote
  stopped the server at startup (`password must be a {bcrypt} hash`).
- Passwords were stored in plain text in `runtime.env` and `webdav.yaml`.
- The tunnel guard only compared the *saved* passwords with the old defaults.
  A server still running with an old config could be published.
- A failed package step was reported as success; a sync with an empty folder
  path ran `rsync --delete` against `/`; any port text was accepted; the
  tunnel URL was not found when the status file was empty.
- On a busy phone, the command typed into Termux could be lost (seen on the
  emulator: only `ata/loca` arrived while Termux showed "isn't responding"),
  and the launcher still reported success.

## Changes

- webdav pinned to 6.0.0; the download is checked against the SHA-256 of the
  release asset for each architecture before it is unpacked.
- Logins are stored only as `{bcrypt}` hashes (`runtime.env` and
  `webdav.yaml`). Passwords go to `webdav bcrypt` through stdin, never on a
  command line. New passwords are shown once.
- Existing installs: *Install or reinstall NAS* keeps files and passwords and
  hashes them. A well-known default password is replaced by a random one
  (shown once). The old plain-text files are kept in
  `state/pre-hash-backup/` only until the NAS has started with the new config
  and refuses an anonymous request; then they are deleted.
- The tunnel opens only if all of these hold, otherwise it stays closed:
  webdav is the pinned version, all three logins are valid bcrypt hashes, the
  running server uses the saved settings, the config has exactly three hashed
  logins, and the local URL the tunnel would publish answers `401` without a
  login.
- Package errors, sync failures, invalid ports and unsafe sync paths are
  reported; push never uses `--delete`.
- The PC-side launcher waits for the Termux bootstrap, clears the prompt line,
  types the command and checks that the hub really started (marker file);
  it types again up to three times. On store builds of Termux, which ADB
  cannot inspect, it types once and says it could not verify.
- Sync push and pull use `--update` (rsync and rclone), so a newer file on the
  receiving side is never replaced by an older one; the menu names the side
  whose older files are replaced (#26).

## Update with a way back (2026-12-18)

*Install or reinstall NAS* no longer touches the running NAS until the new
version has proven itself:

1. The new program, config and settings are prepared in `update/new/`; the
   download is checked against its pinned SHA-256.
2. The new version is started briefly with the new config on a free local
   port (18081–18085) and must answer a request without a login with `401`.
3. Only then are the live files copied to `update/old/`, the old NAS is
   stopped and the files are swapped. If the new NAS does not answer with
   `401`, the old program, config and logins are restored automatically and
   the old NAS is started again if it was running; the hub says so.
4. `update/old/` (which may hold the old plain-text config) is deleted only
   after the new NAS has answered. An update that was cut off (Termux closed,
   reboot) is finished or undone the next time the hub opens; an undo that is
   itself cut off is repeated.

A webdav 5 install that has not been updated yet can still be started in the
LAN with its old config; the tunnel stays refused for it. The output of the
`webdav version` check after unpacking now goes into `logs/install.log` and is
shown when the check fails.

## Automated checks

| Check | Result |
|---|---|
| Offline regression tests (`tests/test_nas_hub.py`, Git Bash, stubs), incl. update, rollback and interrupted update/undo | 41/41 pass, 1 skipped (real `rsync`: not installed on the PC, runs on the emulator) |
| Ruff (`E9,F,B`), `bash -n` of the embedded script | clean |
| The hub's own config code with the **real webdav 6.0.0** binary (Windows build): server starts, no login → 401, wrong password → 401, admin 207/201, uploader writes `shared/upload` but not `shared/public`, viewer reads `shared/public` only, no plain password in `webdav.yaml` or `runtime.env` | 12/12 pass |

## Emulator acceptance

`tests/emulator_acceptance.py` runs the real host script over ADB (Termux
install with checksum, typed launch), installs and starts the NAS through the
hub in Termux, and checks every role's WebDAV access from the PC through the
emulator NAT, then reruns the install and checks the logins survive.

Run 1 (AVD `nas-validate`, Android 14, x86_64) found the lost typed command
above; its package step failed because the emulator had no DNS (an
environment fault: started again with `-dns-server`).

Run 2 (17 Dec 2026, same AVD, code of 77082b6): **4/6 checks passed.**

| Check | Result |
|---|---|
| Target is a dedicated emulator | pass |
| Host script over ADB (Termux v0.118.3 installed with checksum) | pass |
| Termux bootstrap finished | pass |
| Hub started in Termux from the typed command | pass |
| First install and start through the hub | **fail** |
| Rerun of install and start | **fail** |

The webdav 6.0.0 `linux-amd64` download passed its SHA-256 check, but the
installed binary failed its own `webdav version` check on the device, so no
NAS was started (#18 reopened). The hub discarded the error output at that
time. Ruled out offline: the architecture is right (x86_64 → `amd64`), the
binary sits in Termux's app-private home with mode 755 (not on noexec shared
storage), and it is a static Go binary (go1.27.4, no `PT_INTERP`), so neither
glibc nor `termux-exec` is involved. Still open: whether Android's seccomp
filter stops a system call of this Go build (exit code 159, SIGSYS) or
something else; the next run shows it in `logs/install.log`.

Still to run on the emulator: the fixed install, migration of a real webdav 5
NAS with a custom password and files, an update cut off before the new start,
real `rsync` push/pull with a newer file on each side.

## Still not verified on real hardware

- ARM64 / ARMv7 webdav builds (the checksums are pinned; the emulator is
  x86_64).
- Access from another device on a real Wi-Fi network.
- The Cloudflare quick tunnel itself (the safety check is tested offline;
  opening a public tunnel from a test run is avoided on purpose).
- Typed launch on a store (F-Droid/Play) build of Termux.
- Migration of a real phone that runs the old v5 NAS with `admin123`-style
  passwords.
