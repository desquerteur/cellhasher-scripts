"""Acceptance run of the OpenClaw installer on a dedicated Android emulator.

It never touches a physical phone: the serial must be `emulator-N` and the
device must report ro.kernel.qemu=1.

Steps:
  1. Run the real host script over ADB. It always downloads the latest Termux
     APK and refuses it unless the published SHA-256 matches (issue #28); it
     installs that APK when Termux is missing, types the setup command into
     Termux and checks the setup really started (launcher check, #27), then
     waits for the setup's status file.
  2. Check what the setup left behind: status "success", the `claw` launcher,
     Ubuntu in proot-distro with `openclaw` installed inside it, and the
     network-interface workaround (/root/hijack.js).

The setup ends in the interactive `openclaw onboard`; this run stops Termux
afterwards and does not complete onboarding (that needs a real account).

Example (Windows):
  py -3 tests/emulator_acceptance.py --adb %LOCALAPPDATA%\\Android\\Sdk\\platform-tools\\adb.exe ^
      --serial emulator-5602 --evidence openclaw-emulator-evidence.json
"""

import argparse
import datetime
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
HOST_SCRIPT = HERE.parent / "openclaw_android_termux_installer.py"
PREFIX = "/data/data/com.termux/files/usr"
HOME = "/data/data/com.termux/files/home"
MIRROR = "deb https://packages-cf.termux.dev/apt/termux-main stable main"


class Acceptance:
    def __init__(self, args):
        self.args = args
        self.results = []

    def adb(self, *command, timeout=60):
        result = subprocess.run([self.args.adb, "-s", self.args.serial, *command], capture_output=True, timeout=timeout)
        result.out = (result.stdout + result.stderr).decode("utf-8", "replace").replace("\r\n", "\n")
        return result

    def termux_sh(self, script, timeout=180):
        """Run a bash snippet as the Termux app user with Termux's environment (see the NAS harness)."""
        new_lib, old_lib = f"{PREFIX}/lib/libtermux-exec-ld-preload.so", f"{PREFIX}/lib/libtermux-exec.so"
        preload = f"$([ -f {new_lib} ] && echo {new_lib} || echo {old_lib})"
        env = (f"HOME={HOME} PREFIX={PREFIX} PATH={PREFIX}/bin:/system/bin "
               f"LD_PRELOAD={preload} TMPDIR={PREFIX}/tmp LANG=en_US.UTF-8")
        command = f"cd {HOME} && env {env} {PREFIX}/bin/bash -c {shlex.quote(script)}"
        return self.adb("shell", "run-as", "com.termux", "sh", "-c", shlex.quote(command), timeout=timeout)

    def record(self, name, ok, detail=""):
        self.results.append({"check": name, "ok": bool(ok), "detail": detail,
                             "at": datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds")})
        print(f"{'PASS' if ok else 'FAIL'}: {name}" + (f" - {detail}" if detail else ""), flush=True)
        return ok

    def require_emulator(self):
        if not re.fullmatch(r"emulator-\d+", self.args.serial):
            sys.exit("Refusing: --serial must be an emulator (emulator-N), never a physical phone.")
        if self.adb("shell", "getprop", "ro.kernel.qemu").out.strip() != "1":
            sys.exit("Refusing: the device does not report ro.kernel.qemu=1.")
        info = {key: self.adb("shell", "getprop", key).out.strip()
                for key in ("ro.build.version.release", "ro.build.version.sdk", "ro.product.cpu.abi")}
        self.record("target is a dedicated emulator", True, json.dumps(info))

    def run_host_script(self):
        if self.args.pin_mirror and self.adb("shell", "run-as", "com.termux", "test", "-d",
                                             PREFIX + "/etc/apt").returncode == 0:
            self.termux_sh(f"printf '%s\\n' {shlex.quote(MIRROR)} > {PREFIX}/etc/apt/sources.list")
        env = dict(os.environ, adb_path=self.args.adb, devices=self.args.serial, PYTHONUTF8="1")
        try:
            result = subprocess.run([sys.executable, "-B", str(HOST_SCRIPT)], env=env, capture_output=True,
                                    text=True, encoding="utf-8", errors="replace", timeout=self.args.timeout)
            log, code = result.stdout + result.stderr, result.returncode
        except subprocess.TimeoutExpired as exc:
            log = (exc.stdout or b"").decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            code = 124
        Path(self.args.evidence).with_suffix(".host.log").write_text(log, encoding="utf-8")
        self.record("host script: Termux APK downloaded with a matching SHA-256",
                    code != 1 and "Host-side dependency preparation failed" not in log,
                    "SHA-256 mismatch" if "SHA-256 mismatch" in log else "")
        summary = [line for line in log.splitlines() if line.startswith(f"[{self.args.serial}] ")
                   and re.search(r"\] (OK|FAILED|INCOMPLETE|UNVERIFIED) - ", line)]
        last = summary[-1] if summary else "no result line"
        self.record("launcher: setup started in Termux from the typed command",
                    "did not start in Termux" not in log and "UNVERIFIED" not in last, last[:300])
        self.record("setup finished: Ubuntu and OpenClaw installed", "] OK - " in last, last[:300])
        shot = subprocess.run([self.args.adb, "-s", self.args.serial, "exec-out", "screencap", "-p"],
                              capture_output=True, timeout=30).stdout
        Path(self.args.evidence).with_suffix(".termux.png").write_bytes(shot)

    def check_device(self):
        status = self.adb("shell", "run-as", "com.termux", "cat", HOME + "/server/logs/openclaw-install.status").out.strip()
        self.record("status file says success", status == "success", status[:200])
        self.record("claw launcher installed",
                    self.adb("shell", "run-as", "com.termux", "test", "-x", PREFIX + "/bin/claw").returncode == 0)
        login = ("proot-distro login ubuntu --shared-tmp -- env -i HOME=/root "
                 "PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin /bin/bash -lc ")
        out = self.termux_sh(login + shlex.quote("command -v openclaw; node -v; test -f /root/hijack.js && echo HIJACK"),
                             timeout=300).out
        self.record("openclaw is installed inside Ubuntu", re.search(r"^/usr/\S*openclaw$", out, re.M) is not None,
                    " | ".join(out.split())[:200])
        self.record("Node.js 24 (>=24.16) inside Ubuntu", re.search(r"^v24\.(1[6-9]|[2-9]\d)\.", out, re.M) is not None)
        self.record("network-interface workaround in place", "HIJACK" in out)
        Path(self.args.evidence).with_suffix(".install.log").write_text(
            self.adb("shell", "run-as", "com.termux", "cat", HOME + "/server/logs/openclaw-install.log").out,
            encoding="utf-8")

    def run(self):
        self.require_emulator()
        self.run_host_script()
        self.check_device()
        # The setup ends in interactive onboarding; leave the emulator quiet.
        self.adb("shell", "am", "force-stop", "com.termux")
        Path(self.args.evidence).write_text(json.dumps(self.results, indent=2), encoding="utf-8")
        failed = [r["check"] for r in self.results if not r["ok"]]
        print(f"\n{len(self.results) - len(failed)}/{len(self.results)} checks passed")
        return 1 if failed else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--adb", default="adb")
    parser.add_argument("--serial", required=True, help="emulator-N only")
    parser.add_argument("--timeout", type=int, default=3600, help="seconds for the whole host script")
    parser.add_argument("--evidence", default="openclaw-emulator-evidence.json")
    parser.add_argument("--no-pin-mirror", dest="pin_mirror", action="store_false",
                        help="keep Termux's random mirror (a mid-sync mirror can break apt)")
    sys.exit(Acceptance(parser.parse_args()).run())


if __name__ == "__main__":
    main()
