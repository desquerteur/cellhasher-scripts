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
