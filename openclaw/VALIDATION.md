# OpenClaw installer – validation record

## Offline (PC, no device)

`python -B -m unittest discover -s openclaw/tests -p "test_*.py"` – 17 tests: launcher retry, lost input
fails instead of waiting, store Termux types once and reports "not verifiable", setup failure is
reported, Termux add-ons are not mistaken for Termux, the Termux APK needs its published SHA-256 and a
tampered download is discarded, `proot-distro` is never started with Ubuntu's PATH, an existing Ubuntu
is detected through proot-distro, and the setup script passes `bash -n`. `SetupFlowTests` run the real
setup script in bash (Git Bash on Windows) with stubbed `proot-distro`/`pkg`: working Ubuntu DNS is
left alone, broken DNS is repaired before apt, unrepairable DNS fails with its own message before apt
runs, and a failed apt step is reported by name (#37). The three #37 cases fail against the previous
installer. Node.js comes from NodeSource's 24.x line and a version gate matching OpenClaw's
`engines` (>=24.16 <25 or >=26.1) runs before npm (#38).

## Emulator run 1 – 2026-12-19 (AVD nas-validate, Android 14, x86_64)

Harness: `tests/emulator_acceptance.py`. 4/9 checks PASS:

- PASS: target is a dedicated emulator
- PASS: host script downloaded the Termux APK and its SHA-256 matched the published digest (#28)
- PASS: launcher: setup started in Termux from the typed command (#27)
- PASS: `claw` launcher installed
- FAIL: setup finished / status success / openclaw in Ubuntu / Node.js 22 / hijack.js – all caused by
  one installer bug: the Ubuntu setup step ran `proot-distro` under `env -i PATH=/usr/...`, so
  proot-distro could not find Termux's `proot` ("proot utility does not exist on your system") and
  nothing was installed inside Ubuntu. Ubuntu itself installed fine. Fixed in #35; the next emulator
  run confirms the Ubuntu part (Node.js 22, `openclaw`, hijack.js).

## Emulator run 2 – 2026-12-19 (same AVD, after #35)

4/9 again, now for a different reason: the rerun found Ubuntu from run 1 but the installer did not.
It decided "Ubuntu missing" by testing `$PREFIX/var/lib/proot-distro/installed-rootfs/ubuntu`, a
4.x path; proot-distro 5.11 keeps containers elsewhere, so `proot-distro install ubuntu` ran again and
stopped with "container 'ubuntu' already exists". Every rerun on proot-distro 5 failed this way, and the
"already installed, just launch" path was unreachable. Fixed in #36: the installer asks proot-distro
itself (`proot-distro login ubuntu -- /bin/true`) and reports a failed Ubuntu install by name. The
Ubuntu part (Node.js 22, `openclaw`, hijack.js) still needs one emulator run.

## Emulator run 3 – 2026-12-19 (same AVD, after #36)

4/9. #36 is confirmed on the device: the installer found the existing Ubuntu ("Ubuntu proot-distro
already present") and went on to the Ubuntu setup. There, every `apt update` source failed with
`Temporary failure resolving 'archive.ubuntu.com'` while Termux's own apt had just resolved its
mirror, so curl/git/build-essential/ca-certificates, Node.js and OpenClaw were not installed, and the
status file only said `failed:unexpected installer exit`. Fixed in #37: the installer checks name
resolution inside Ubuntu first, repairs `/etc/resolv.conf` with public servers (logging the old
configuration) or fails by name, and reports a failed apt/npm step as such. Evidence:
`evidence/openclaw-android/run3-20261219-1351`. The next run shows which resolver configuration the
emulator had and whether Node.js 22, `openclaw` and hijack.js then land in Ubuntu.

## Emulator run 4 – 2026-12-19 (same AVD, after #37)

5/9. #37 is confirmed: Ubuntu's `/etc/resolv.conf` was an empty file, the installer logged it, wrote
public name servers, and `apt` then installed everything. Node.js 22.24.0 landed in Ubuntu, but
`npm install -g openclaw@latest` (openclaw@2026.12.16) stopped in its preinstall step: `this OpenClaw
release requires Node >=24.16.0 <25 || >=26.1.0`. So `openclaw` and hijack.js were missing, and the
status correctly said `failed:Ubuntu package setup failed (apt, Node.js or npm)`. Fixed in #38: the
installer installs Node.js from the 24.x line and checks the version before npm. Evidence:
`evidence/openclaw-android/run4-20261219-1441`. One more emulator run confirms `openclaw` and hijack.js.

## Emulator run 5 – 2026-12-19 (same AVD, after #38)

9/9 pass. Termux APK SHA-256 matched, the launcher typed the setup command once and it started,
setup finished with status `success`, the `claw` launcher is installed, `/usr/bin/openclaw` exists
inside Ubuntu with Node.js v24.24.0 (>= 24.16), and the network-interface workaround (hijack.js) is
loaded. This confirms #35–#38 on the emulator. Setup took about 9 minutes after boot. Evidence:
`evidence/openclaw-android/run5-20261219-1524` (`oc.json`, `oc.install.log`, `oc.host.log`,
`oc.termux.png`). The emulator scope of this installer is complete; only the points below remain.

## Needs a real phone

- ARM64 Ubuntu rootfs and Node.js 24 under proot on a real device
- `openclaw onboard` with a real account, and `openclaw gateway` reachable over Wi-Fi
- F-Droid/Play Termux (not inspectable from ADB: the launcher types once and reports "not verifiable")
- vendor battery/background limits on a long-running gateway
