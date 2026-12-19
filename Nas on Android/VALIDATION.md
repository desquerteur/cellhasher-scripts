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
| Offline regression tests (`tests/test_nas_hub.py`, Git Bash, stubs), incl. update, rollback and interrupted update/undo | 41/41 pass, 1 skipped (real `rsync`: not installed on the PC; passed on the emulator, run 3) |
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
time; it now logs it.

Run 3 (18 Dec 2026, same AVD, code of 8d3fea2) found the cause: the logged
error was `"…/webdav" has unexpected e_type: 2`, which Android's `linker64`
prints for a static, non-PIE executable (webdav 6.0.0 `linux-amd64` is
static Go, go1.27.4). The architecture, mode 755 and app-private location
were all fine. The fault was in the **test harness**, not in the hub: the
acceptance test runs the hub under `run-as`, where termux-exec 2.x (its
library was renamed to `libtermux-exec-ld-preload.so`) routes every exec
through the system linker. Inside the real Termux session (SELinux
`untrusted_app_27`) the same binary runs directly: `webdav version` →
6.0.0, rc 0; only a forced linker exec reproduces the error. The harness
now loads the new library name and sets
`TERMUX_EXEC__SYSTEM_LINKER_EXEC__MODE=disable`. It also used the emulator
console command `redirect` instead of `redir`. That run also hit a random
Termux mirror whose index was mid-sync (apt exit 100); the AVD was pinned
to `packages-cf.termux.dev` for the run.

With those test fixes: **26/26 checks passed** (fresh first install, rerun):
only bcrypt hashes in `webdav.yaml`, no plain password in `runtime.env`,
tunnel safety check passes on the protected NAS, and through the emulator
NAT for both runs: no login → 401, wrong password → 401, admin lists (207)
and writes anywhere (201), uploader writes `shared/upload` (201) but not
`shared/public` (403), viewer reads `shared/public` (200) but cannot write
there (403) or read `shared/upload` (403); the rerun keeps every password.

Scenario run on the same emulator (`tests/emulator_migration_scenario.py`:
hub 1.1.0 from `77082b6^` sets up the old NAS, then the current hub updates
it): **22/22 checks passed.**

| Scenario | Result |
|---|---|
| webdav **5.18.1** NAS (SHA-256 checked) with own admin and viewer passwords and a user file, updated to 6.0.0 | pass: 6.0.0 runs, no login → 401, admin and viewer log in with their old passwords, file kept and served, no plain password anywhere under `cellhasher-nas` (incl. backups), no update/backup folder left |
| Update killed (`kill -9`) right after the swap, before the new NAS answered (phase `swapping`) | pass: the next hub start says so, restores webdav 5.18.1 with its config and logins, restarts it; old password works, file kept, nothing left behind |
| Next update after that recovery | pass: 6.0.0 with the old password, no plain password left |
| Real `rsync` push/pull with a newer file on each side | pass: push keeps the newer external file and copies the rest; pull brings the newer external file in and does not replace a newer NAS file |

### Run 4 – forced linker exec (2026-12-18)

Same acceptance harness, but with `TERMUX_EXEC__SYSTEM_LINKER_EXEC__MODE=force`,
so every exec goes through Android's linker as on a store build of Termux.
Fresh NAS. **26/26 checks passed.** The install log shows the hub detecting
the linker refusal and downloading the Android build of webdav 6.0.0 (amd64);
the installed binary's SHA-256 (`1756fa46…`) is the one inside the pinned
`android-amd64-webdav.tar.gz` (`d54de206…`). Login required, roles as
expected, only bcrypt hashes on disk, rerun keeps the passwords.

## Still not verified on real hardware

- ARM64 / ARMv7 webdav builds (the checksums are pinned; the emulator is
  x86_64).
- Access from another device on a real Wi-Fi network.
- The Cloudflare quick tunnel itself (the safety check is tested offline;
  opening a public tunnel from a test run is avoided on purpose).
- Typed launch on a store (F-Droid/Play) build of Termux. A Play build of
  Termux (target SDK ≥ 29) probably has to exec through Android's linker,
  which refuses the static webdav binary (see run 3). Since 2026-12-18 the
  hub then switches to the `GOOS=android` build of webdav 6.0.0 from the
  release `webdav-android-v6.0.0` (pinned SHA-256, rebuild with
  `tools/build_android_webdav.ps1`; emulator run 4 below). The GitHub build
  of Termux is what the host script installs; a real Play/F-Droid Termux still
  has to confirm the fallback.
- Migration on a real phone (the emulator migrated a real webdav 5.18.1
  NAS; ARM builds and phones with years-old installs are untested). Offline
  since 2026-12-19: the exact state of the March 2026 hub (`9f5b7fd`: its
  runtime.env and webdav.yaml, default passwords, webdav 5.11.x, saved version
  `5.11.3` or `latest`) starts as is and updates to 6.0.0 with files kept,
  every default password replaced and an own admin password kept
  (`test_march_2026_*`). The phone run still has to confirm it with the real
  ARM64 webdav 5.x binary.
