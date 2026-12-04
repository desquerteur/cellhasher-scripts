#!/usr/bin/env python3
"""Automated acceptance run on a dedicated Android emulator (no physical phone).

Covers the issue #1 acceptance steps without anyone touching a phone:

  1. install (or reuse) Crafty through the normal ADB installer path
  2. `crafty-android status` and `crafty-android doctor` inside Termux
  3. HTTPS from the PC to the emulator's non-loopback interface (emulator NAT
     redirect, not `adb forward`, so the panel must listen beyond 127.0.0.1)
  4. the same request while Android is forced into Doze on battery
  5. a full Android reboot: Termux:Boot must run the boot hook and the panel
     must answer again from the PC within the time limit

Safety: it refuses any serial that is not `emulator-N` reporting ro.kernel.qemu
or ro.boot.qemu = 1, so it can never reboot or reconfigure a real phone.
Passwords and tokens are never printed. Evidence goes to a JSON file.

Example (Windows, AVD "crafty-validate" on console port 5600):
  py -3 tests/emulator_acceptance.py --adb %LOCALAPPDATA%\\Android\\Sdk\\platform-tools\\adb.exe ^
      --serial emulator-5600 --install --evidence crafty-emulator-evidence.json
"""
import argparse
import datetime
import importlib.util
import json
import re
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("installer", ROOT / "crafty_android_installer.py")
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)
CONTROL = installer.TERMUX_PREFIX + "/bin/crafty-android"
BOOT_LOG = installer.TERMUX_HOME + "/cellhasher-crafty/logs/boot.log"


class Acceptance:
    def __init__(self, args):
        self.args = args
        self.results = []
        self.cert = None

    # --- plumbing -------------------------------------------------------
    def adb(self, *command, timeout=60, check=False):
        return subprocess.run([self.args.adb, "-s", self.args.serial, *command],
                              capture_output=True, text=True, timeout=timeout, check=check)

    def termux(self, *command, timeout=120):
        return self.adb("shell", "run-as", "com.termux", "env",
                        f"HOME={installer.TERMUX_HOME}", f"PREFIX={installer.TERMUX_PREFIX}",
                        f"PATH={installer.TERMUX_PREFIX}/bin:/system/bin", *command, timeout=timeout)

    def guest(self, *command):
        return self.termux("proot-distro", "login", "cellhasher-crafty", "--user", "crafty", "--", *command)

    def record(self, name, ok, detail=""):
        self.results.append({"check": name, "ok": bool(ok), "detail": detail,
                             "at": datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds")})
        print(f"{'PASS' if ok else 'FAIL'}: {name}" + (f" - {detail}" if detail else ""), flush=True)
        return ok

    def wait_for(self, predicate, timeout, interval=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(interval)
        return False

    # --- steps ----------------------------------------------------------
    def require_emulator(self):
        if not re.fullmatch(r"emulator-\d+", self.args.serial):
            sys.exit("Refusing: --serial must be an emulator (emulator-N), never a physical phone.")
        if not self.wait_for(lambda: self.adb("shell", "getprop", "sys.boot_completed").stdout.strip() == "1",
                             self.args.boot_timeout):
            sys.exit(f"{self.args.serial} did not finish booting.")
        props = [self.adb("shell", "getprop", p).stdout.strip() for p in ("ro.kernel.qemu", "ro.boot.qemu")]
        if "1" not in props:
            sys.exit("Refusing: device does not report ro.kernel.qemu/ro.boot.qemu = 1.")
        info = {p: self.adb("shell", "getprop", p).stdout.strip()
                for p in ("ro.build.version.release", "ro.build.version.sdk", "ro.product.cpu.abi")}
        self.record("target is a dedicated emulator", True, json.dumps(info))

    def install(self):
        if self.termux("test", "-x", CONTROL).returncode == 0 and not self.args.reinstall:
            self.record("existing installation reused", True)
            return
        argv = ["--adb", self.args.adb, "--device", self.args.serial, "--boot", "yes",
                "--server-autostart", "all", "--start-now", "yes", "--performance", "max",
                "--android-tuning", "yes", "--port", str(self.args.port)]
        for attempt in (1, 2):
            code = subprocess.run([sys.executable, str(ROOT / "crafty_android_installer.py"), *argv],
                                  check=False, timeout=7200).returncode
            if code == 0:
                break
            if attempt == 1:  # first pass on a clean emulator installs Termux; wait for its bootstrap
                self.wait_for(lambda: self.termux("test", "-x", installer.TERMUX_PREFIX + "/bin/bash")
                              .returncode == 0, 300)
        self.record("installer completed through ADB", code == 0, f"exit {code}")

    def check_status_and_doctor(self, label):
        status = self.termux(CONTROL, "status")
        self.record(f"{label}: crafty-android status", "HTTPS panel healthy" in status.stdout,
                    status.stdout.strip().splitlines()[0] if status.stdout.strip() else status.stderr.strip())
        doctor = self.termux(CONTROL, "doctor", timeout=180)
        lines = [line for line in doctor.stdout.splitlines() if line.startswith(("OK", "WARN", "FAIL"))]
        self.record(f"{label}: crafty-android doctor all OK", doctor.returncode == 0 and lines
                    and all(line.startswith("OK") for line in lines), " | ".join(lines))

    def redirect(self):
        # Emulator NAT redirect: host port -> guest's 10.0.2.15 interface (not loopback).
        self.adb("emu", "redir", "del", f"tcp:{self.args.host_port}")
        result = self.adb("emu", "redir", "add", f"tcp:{self.args.host_port}:{self.args.port}")
        if "OK" not in result.stdout:
            raise RuntimeError("Emulator console redirect failed: " + (result.stdout + result.stderr).strip())

    def client(self):
        if self.cert is None:
            self.cert = self.guest("cat", "/opt/crafty/app/app/config/web/certs/commander.cert.pem").stdout
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False  # host-side name differs from the certificate's names
        context.load_verify_locations(cadata=self.cert)  # trust only this device's certificate
        return urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                           urllib.request.HTTPSHandler(context=context))

    def off_device_https(self):
        try:
            with self.client().open(f"https://127.0.0.1:{self.args.host_port}/login", timeout=20) as response:
                return response.status == 200 and b"crafty" in response.read().lower()
        except (OSError, urllib.error.URLError):
            return False

    def check_off_device(self, label, timeout=60):
        self.redirect()
        ok = self.wait_for(self.off_device_https, timeout)
        self.record(f"{label}: panel answers from the PC on the non-loopback interface", ok,
                    f"https://127.0.0.1:{self.args.host_port} -> emulator NAT -> 10.0.2.15:{self.args.port}")
        try:
            self.client().open(f"https://127.0.0.1:{self.args.host_port}/api/v2/servers", timeout=20)
            denied = False
        except urllib.error.HTTPError as error:
            denied = error.code in (400, 401, 403)
        except OSError:
            denied = False
        self.record(f"{label}: unauthenticated API denied off-device", denied)

    def check_doze(self):
        whitelist = self.adb("shell", "dumpsys", "deviceidle", "whitelist").stdout
        self.record("Termux exempt from battery optimisation", "com.termux" in whitelist)
        self.adb("shell", "dumpsys", "battery", "unplug")
        self.adb("shell", "dumpsys", "deviceidle", "enable")
        state = self.adb("shell", "dumpsys", "deviceidle", "force-idle").stdout.strip()
        try:
            time.sleep(self.args.doze_seconds)
            self.check_off_device(f"Doze ({state or 'force-idle'}, {self.args.doze_seconds}s)", timeout=30)
        finally:
            self.adb("shell", "dumpsys", "deviceidle", "unforce")
            self.adb("shell", "dumpsys", "battery", "reset")

    def boot_hooks(self):
        log = self.termux("cat", BOOT_LOG).stdout
        return log.count("=== boot hook")

    def check_reboot(self):
        before = self.boot_hooks()
        started = time.monotonic()
        self.adb("reboot", timeout=60)
        time.sleep(15)
        subprocess.run([self.args.adb, "-s", self.args.serial, "wait-for-device"], check=False, timeout=self.args.boot_timeout)
        booted = self.wait_for(lambda: self.adb("shell", "getprop", "sys.boot_completed").stdout.strip() == "1",
                               self.args.boot_timeout)
        self.record("Android reboot completed", booted, f"{time.monotonic() - started:.0f}s")
        hooked = self.wait_for(lambda: self.boot_hooks() > before, self.args.reboot_timeout)
        self.record("Termux:Boot ran the boot hook", hooked, f"boot hook entries {before} -> {self.boot_hooks()}")
        self.redirect()
        back = self.wait_for(self.off_device_https, self.args.reboot_timeout)
        self.record("panel back from the PC after reboot (no manual start)", back,
                    f"{time.monotonic() - started:.0f}s after reboot command, limit "
                    f"{self.args.boot_timeout + self.args.reboot_timeout}s")
        tail = self.termux("tail", "-n", "8", BOOT_LOG).stdout.strip()
        self.results.append({"check": "boot.log tail", "ok": True, "detail": tail})

    def run(self):
        self.require_emulator()
        if self.args.install:
            self.install()
        self.check_status_and_doctor("installed")
        if not all(item["ok"] for item in self.results):
            return False  # later steps only add noise on a broken install
        self.check_off_device("before reboot")
        if not self.args.skip_doze:
            self.check_doze()
        if not self.args.skip_reboot:
            self.check_reboot()
            self.check_status_and_doctor("after reboot")
        return all(item["ok"] for item in self.results)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--adb", default="adb")
    parser.add_argument("--serial", default="emulator-5554", help="emulator-N only")
    parser.add_argument("--port", type=int, default=8443, help="Crafty panel port inside Android")
    parser.add_argument("--host-port", type=int, default=18443, help="PC port for the emulator NAT redirect")
    parser.add_argument("--install", action="store_true", help="run the installer if Crafty is missing")
    parser.add_argument("--reinstall", action="store_true", help="with --install: run it even if present")
    parser.add_argument("--skip-doze", action="store_true")
    parser.add_argument("--skip-reboot", action="store_true")
    parser.add_argument("--doze-seconds", type=int, default=60)
    parser.add_argument("--boot-timeout", type=int, default=600)
    parser.add_argument("--reboot-timeout", type=int, default=300, help="after boot completed (issue #1: ~4 min)")
    parser.add_argument("--evidence", type=Path, help="write a JSON evidence file here")
    args = parser.parse_args()
    acceptance = Acceptance(args)
    ok = False
    try:
        ok = acceptance.run()
    finally:
        if args.evidence:
            args.evidence.write_text(json.dumps({
                "serial": args.serial, "passed": ok, "installer": "crafty_android_installer.py",
                "commit": subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True,
                                         text=True, check=False).stdout.strip(),
                "results": acceptance.results}, indent=2), encoding="utf-8")
    print("ACCEPTANCE PASSED" if ok else "ACCEPTANCE FAILED")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
