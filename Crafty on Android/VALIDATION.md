# Validation — 2026-10-14

## Automated local checks

- 28 standard-library regression tests passed on Windows with Python 3.13.
- Bash parsed the standalone installer and every embedded shell payload.
- The generated standalone shell file matches the Python source exactly.
- Coverage includes config preservation, database backups, Java-only autostart
  changes, RAM budgeting, command preservation, Android disk-discovery fallback,
  ADB argument quoting, APK SHA-256 rejection, CLI failures, and boot-hook isolation.

## Real Android device

Tested on a Samsung Galaxy A51, Android 13, ARM64, 8 available CPU cores, and
3570 MB of kernel-reported usable RAM. Termux provided PRoot-Distro 5.10.0.
The dedicated guest is Ubuntu 24.04 with Python 3.12, Java 21 and Java 25.

Verified:

- Full dependency installation on the phone, including native Python extensions.
- `pip check` reports no broken requirements.
- Crafty runs as the non-root `crafty` guest user.
- Supervised service startup and loopback HTTPS readiness.
- Login page through ADB forwarding to the PC's localhost.
- TLS verification against the certificate read directly from the phone.
- Generated admin credential login and authenticated server API access.
- Authenticated host statistics API access.
- Unauthenticated server API access is denied.
- Graceful service stop/restart and panel recovery.
- Installer rerun preserves the initialized controller and generated credentials.
- Maximum-performance profile selected; automatic Android boot left disabled
  during testing.

The final hardware probe reported 8 cores and a 2034 MB combined Java heap
budget. A single standard Java server receives a 1984 MB maximum heap after
64 MB rounding; its initial heap stays at 256 MB. Actual gameplay memory use
and performance still need testing with the intended world.

The device test found and fixed a Bash pipe-handling error in the PRoot feature
probe and Android's restriction on `/proc/filesystems`. The compatibility
launcher falls back to monitoring Crafty's real app storage without modifying
Crafty's source or inventing disk usage values.

## Scope and remaining acceptance steps

No Minecraft world was created, imported, joined, or stress-tested. Complete the
server creation/import and Minecraft EULA flow in Crafty's panel. Test gameplay,
world saving, RAM pressure, and sustained temperature with the intended server.

Termux:Boot receiver activation and a full Android reboot were not tested.
Install the matching add-on, open it once, enable the boot hook, then verify
startup after unlocking the phone. Android can still terminate background apps.

## Focused security checks

Reviewed remote ADB quoting, verified HTTPS downloads, official APK source and
digest enforcement, non-root execution, private file permissions, parameterized
database updates, and backups before changes. Credentials and tokens are not
embedded in the scripts or printed by the smoke test. Only the loopback HTTPS
readiness probe accepts a self-signed certificate without verification.

No external backend permission rules are changed. Crafty's upstream application
and dependency security remain separate maintenance responsibilities.

# Validation — 2026-11-19 (issue #1: LAN access and boot startup)

## Root cause

Crafty's Tornado server already listens on all interfaces (`listen(port)`), so
LAN failures came from the Android side, which earlier tests never covered: they
reached the panel only through loopback/ADB forwarding.

- Battery-optimized apps lose network access in Doze and background restriction;
  loopback is exempt, so the panel looked healthy on the phone only.
- Cellhasher/ADB installs defaulted to `--boot no`, and Termux:Boot was never
  installed or opened, so nothing started after a reboot.
- The old boot hook took no wake lock before starting and did not retry.
- The install output showed `PHONE-IP` instead of the real address.
- The Termux APK download no longer matched current release asset names and
  required a GitHub digest that older assets lack.

## Changes

`crafty-android urls` and `doctor`, boot default `yes`, a boot hook with wake
lock, network wait and retries, and ADB `--android-tuning` (Termux:Boot install
and activation, battery/background exemptions, Android 12+ phantom-process
limit). APK downloads now use the published checksum files.

## Automated checks (Windows, Python 3.13, Git Bash)

- 38 regression tests pass (10 new: LAN URL output, doctor pass/fail paths with
  stubbed `ip`/`curl`/`pm`, boot hook order, boot default, checksum fallback,
  ABI choice, SDK-gated ADB tuning commands).
- `bash -n` passes for the standalone installer and every payload; the committed
  shell file matches the Python source.
- Live download of the current Termux (arm64-v8a) and Termux:Boot APKs from
  GitHub with SHA-256 verification against their published checksum files.

## Still to verify on a phone

No Android device was attached for this change. On the phone: rerun the
installer, run `crafty-android doctor` (all `OK`), open the printed LAN URL from
a PC, join `PHONE-IP:25565`, reboot, unlock, and confirm a new `=== boot hook`
line in `~/cellhasher-crafty/logs/boot.log` and a reachable panel within ~4 min.

# Validation — 2026-12-04 (emulator acceptance for issue #1)

Noriel could not run the phone test, so the issue #1 acceptance steps were
automated with `tests/emulator_acceptance.py` (see
[DEVELOPMENT.md](docs/DEVELOPMENT.md#emulator-acceptance-no-phone-needed)).

## Result: PASSED on an emulator (run 10, commit `6884838`)

Target: dedicated AVD `crafty-validate`, Android 14 (SDK 34), x86_64,
Google APIs image, headless on Windows (WHPX). Installed through the normal
ADB path, with no manual steps.

| Check | Result |
|---|---|
| Installer through ADB (Termux, Termux:Boot, battery exemption, Crafty) | PASS, exit 0 |
| `crafty-android status` / `doctor` | PASS, doctor all `OK` |
| Panel over HTTPS from the PC via the emulator NAT to `10.0.2.15:8443` (not `adb forward`) | PASS |
| Unauthenticated API denied off-device | PASS |
| Termux exempt from battery optimisation | PASS |
| Same two checks with Android forced into deep Doze for 60 s | PASS |
| `adb reboot` → boot completed | PASS, 136 s |
| Termux:Boot ran the boot hook (new `=== boot hook` entry) | PASS |
| Panel reachable from the PC again, no manual start | PASS, 486 s after the reboot command (limit 900 s) |
| `status` / `doctor` after reboot | PASS |

The boot log shows the hook's retry doing its job: the first start attempt
hit `runsv not running`, the second succeeded 30 s later.

## Installer bugs the runs found (all fixed on main)

Runs 1–9 failed; each failure was a real installer bug that a phone on a
flaky network, or a phone whose install was interrupted, would also hit:

| Issue | Problem | Fix |
|---|---|---|
| #8 | An interrupted Termux package upgrade left `curl` broken; `pkg` then could not recover | `40c9471` |
| #9 | Interrupted apt install in the Ubuntu guest blocked every rerun | `9f98cf5` |
| #10 | Guest apt gave up on transient mirror errors (exit 100) | `7805231` |
| #11 | First package-manager call timed out right after boot | `a9479f1` |
| #12 | Crafty `git clone` had no retry; a partial clone blocked reruns | `fd1564a` |
| #13 | A stalled mirror could hang apt forever | `db53079` |
| #15 | Full-history clone (105 MB) instead of the pinned commit (~23 MB) | `ab81da1` |
| #16 | Empty guest CA bundle after an interrupted install broke pip | `6884838` |
| #17 | Install summary and `urls` listed mobile-data (carrier) addresses as panel URLs | this change |

Run logs: `evidence/crafty-android/` in the team workspace (not in the repo).

## Offline tests

42 regression tests pass, `bash -n` is clean and Ruff reports nothing.
#14 (one intermittent error under heavy CPU load) was not reproduced in
10 verbose runs; the likely cause, a 15 s per-call limit in
`ShellControlTests`, was raised to 120 s. That cause is likely, not
confirmed.

## Still not verified on real hardware

The emulator cannot show these. They stay open until a real phone is
available:

- The panel and `PHONE-IP:25565` from another device on a real Wi-Fi
  network (router AP/client isolation, DHCP changes).
- Vendor battery managers (Samsung, Xiaomi, Huawei, ...) beyond AOSP Doze,
  and a real power cycle with a lock screen.
- ARM64 behaviour. The emulator image is x86_64.
- A Minecraft client actually joining a server.
