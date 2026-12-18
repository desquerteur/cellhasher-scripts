"""Automated acceptance run of the NAS hub on a dedicated Android emulator.

It never touches a physical phone: the serial must be `emulator-N` and the
device must report ro.kernel.qemu=1.

Steps:
  1. Run the real host script over ADB (Termux install with SHA-256 check,
     hub push, command typed into Termux) and check the hub menu is on screen.
  2. Install and start the NAS through the hub's own functions in Termux
     (run-as com.termux; needs the GitHub build of Termux, which step 1 installs).
  3. From the PC, through the emulator NAT redirect to the device's
     non-loopback address, check WebDAV access for each user.
  4. Rerun the install: passwords must survive, the server must come back.

Example (Windows):
  py -3 tests/emulator_acceptance.py --adb %LOCALAPPDATA%\\Android\\Sdk\\platform-tools\\adb.exe ^
      --serial emulator-5602 --evidence nas-emulator-evidence.json
"""

import argparse
import base64
import datetime
import json
import os
import re
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
HOST_SCRIPT = HERE.parent / "cellhasher_android_nas_hub.py"
PREFIX = "/data/data/com.termux/files/usr"
HOME = "/data/data/com.termux/files/home"
LIB = HOME + "/nas-acceptance-lib.sh"
RUNTIME_ENV = HOME + "/cellhasher-nas/etc/runtime.env"


class Acceptance:
    def __init__(self, args):
        self.args = args
        self.results = []
        self.creds = {}

    # --- plumbing -------------------------------------------------------
    def adb(self, *command, timeout=60, input_bytes=None):
        result = subprocess.run([self.args.adb, "-s", self.args.serial, *command],
                                input=input_bytes, capture_output=True, timeout=timeout)
        result.out = (result.stdout + result.stderr).decode("utf-8", "replace").replace("\r\n", "\n")
        return result

    def termux_sh(self, script, timeout=120):
        """Run a bash snippet as the Termux app user with Termux's environment."""
        # termux-exec 2.x renamed its library. Under run-as (SELinux runas_app, not Termux's
        # untrusted_app_27) it routes every exec through Android's linker, which refuses the
        # static non-PIE webdav binary ("unexpected e_type: 2"). Inside Termux itself the same
        # binary runs (checked 2026-12-18), so the harness asks for direct exec.
        new_lib, old_lib = f"{PREFIX}/lib/libtermux-exec-ld-preload.so", f"{PREFIX}/lib/libtermux-exec.so"
        preload = f"$([ -f {new_lib} ] && echo {new_lib} || echo {old_lib})"
        env = (f"HOME={HOME} PREFIX={PREFIX} PATH={PREFIX}/bin:/system/bin "
               f"LD_PRELOAD={preload} TERMUX_EXEC__SYSTEM_LINKER_EXEC__MODE=disable "
               f"TMPDIR={PREFIX}/tmp LANG=en_US.UTF-8")
        command = f"cd {HOME} && env {env} {PREFIX}/bin/bash -c {shlex.quote(script)}"
        return self.adb("shell", "run-as", "com.termux", "sh", "-c", shlex.quote(command), timeout=timeout)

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

    def dav(self, method, path, user=None, body=None, depth=None):
        url = f"http://127.0.0.1:{self.args.host_port}{path}"
        request = urllib.request.Request(url, data=body, method=method)
        if user:
            token = base64.b64encode(f"{user}:{self.creds[user]}".encode()).decode()
            request.add_header("Authorization", "Basic " + token)
        if depth is not None:
            request.add_header("Depth", depth)
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return response.status
        except urllib.error.HTTPError as error:
            return error.code
        except OSError:
            return 0

    # --- steps ----------------------------------------------------------
    def require_emulator(self):
        if not re.fullmatch(r"emulator-\d+", self.args.serial):
            sys.exit("Refusing: --serial must be an emulator (emulator-N), never a physical phone.")
        if self.adb("shell", "getprop", "ro.kernel.qemu").out.strip() != "1":
            sys.exit("Refusing: the device does not report ro.kernel.qemu=1.")
        info = {key: self.adb("shell", "getprop", key).out.strip()
                for key in ("ro.build.version.release", "ro.build.version.sdk", "ro.product.cpu.abi")}
        self.record("target is a dedicated emulator", True, json.dumps(info))

    def run_host_script(self):
        env = dict(os.environ, adb_path=self.args.adb, devices=self.args.serial, PYTHONUTF8="1")
        result = subprocess.run([sys.executable, str(HOST_SCRIPT)], env=env, capture_output=True,
                                text=True, encoding="utf-8", errors="replace", timeout=900)
        log = result.stdout + result.stderr
        Path(self.args.evidence).with_suffix(".host.log").write_text(log, encoding="utf-8")
        self.record("host script over ADB", result.returncode == 0 and "Success" in log,
                    log.strip().splitlines()[-1] if log.strip() else "no output")
        bootstrap = self.wait_for(lambda: self.adb("shell", "run-as", "com.termux", "test", "-x",
                                                   PREFIX + "/bin/bash").returncode == 0, 300)
        self.record("Termux bootstrap finished", bootstrap)

        marker = HOME + "/cellhasher-nas/state/hub.launched"
        started = self.adb("shell", "run-as", "com.termux", "test", "-f", marker).returncode == 0
        self.record("hub started in Termux from the typed command", started and "Success" in log)
        shot = subprocess.run([self.args.adb, "-s", self.args.serial, "exec-out", "screencap", "-p"],
                              capture_output=True, timeout=30).stdout
        Path(self.args.evidence).with_suffix(".hub.png").write_bytes(shot)

    def push_lib(self):
        sys.dont_write_bytecode = True
        import importlib.util
        spec = importlib.util.spec_from_file_location("nas_hub", HOST_SCRIPT)
        hub = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(hub)
        body = hub.TERMUX_HUB_SCRIPT.rstrip()
        assert body.endswith("\nmain_menu")
        lib = body[: -len("main_menu")] + "\nclear() { :; }\n"
        self.adb("shell", "run-as", "com.termux", "sh", "-c", shlex.quote(f"umask 077; cat > {LIB}"),
                 input_bytes=lib.encode("utf-8"))

    def install(self, label):
        # The hub's interactive "Continue? [Y/n]" reads the first line of stdin.
        result = self.termux_sh(f". {LIB}; install_or_reinstall_nas <<< y; echo \"install-rc=$?\"; "
                                f"start_nas; echo \"start-rc=$?\"", timeout=1800)
        clean = re.sub(r"\x1b\[[0-9;]*m", "", result.out)
        # The one-time password display stays out of the evidence log.
        shown = re.findall(r"^\s+(\S+) / (\S+)\s*$", clean, re.M)
        redacted = clean
        for _, secret in shown:
            redacted = redacted.replace(secret, "<redacted>")
        Path(self.args.evidence).with_suffix(f".{label}.log").write_text(redacted, encoding="utf-8")
        ok = "install-rc=0" in clean and "start-rc=0" in clean
        tail = " | ".join(line for line in redacted.splitlines()[-4:] if line.strip())
        self.record(f"{label}: install + start through the hub", ok, tail[:400])
        return ok, dict(shown)

    def runtime_has_plain_passwords(self):
        text = self.adb("shell", "run-as", "com.termux", "cat", RUNTIME_ENV).out
        return "_PASS=" in text or any(secret in text for secret in self.creds.values())

    def check_config(self):
        config = self.adb("shell", "run-as", "com.termux", "cat", HOME + "/cellhasher-nas/etc/webdav.yaml").out
        passwords = re.findall(r"password:\s*'?([^'\n]*)", config)
        self.record("config stores only bcrypt hashes",
                    len(passwords) == 3 and all(p.startswith("{bcrypt}$2") for p in passwords),
                    f"{len(passwords)} password lines")
        status = self.termux_sh(f". {LIB}; load_runtime; tunnel_safety_check && echo SAFE", timeout=60).out
        self.record("tunnel safety check passes on the protected NAS", "SAFE" in status, status.strip()[-200:])
        self.record("no plain password in the config",
                    not any(secret in config for secret in self.creds.values()))

    def check_access(self, label):
        redirect = self.adb("emu", "redir", "add", f"tcp:{self.args.host_port}:8080")
        if "OK" not in redirect.out and "already" not in redirect.out.lower():
            self.record(f"{label}: emulator NAT redirect", False, redirect.out.strip())
            return
        if len(self.creds) != 3:
            self.record(f"{label}: access checks", False,
                        "no passwords captured; the first install must start from a fresh NAS")
            return
        admin, uploader, viewer = list(self.creds)
        stamp = str(int(time.time()))
        checks = [
            ("no login is refused", self.dav("PROPFIND", "/", depth="0"), {401}),
            ("wrong password is refused", self._wrong_password(), {401}),
            ("admin can list the root", self.dav("PROPFIND", "/", admin, depth="1"), {207}),
            ("admin can write anywhere", self.dav("PUT", f"/shared/public/a-{stamp}.txt", admin, b"a"), {201, 204}),
            ("uploader can write shared/upload", self.dav("PUT", f"/shared/upload/u-{stamp}.txt", uploader, b"u"), {201, 204}),
            ("uploader cannot write shared/public", self.dav("PUT", f"/shared/public/u-{stamp}.txt", uploader, b"u"), {403}),
            ("viewer can read shared/public", self.dav("GET", f"/shared/public/a-{stamp}.txt", viewer), {200}),
            ("viewer cannot write shared/public", self.dav("PUT", f"/shared/public/v-{stamp}.txt", viewer, b"v"), {403}),
            ("viewer cannot read shared/upload", self.dav("GET", f"/shared/upload/u-{stamp}.txt", viewer), {403, 404}),
        ]
        for name, status, expected in checks:
            self.record(f"{label}: {name}", status in expected, f"HTTP {status}, via emulator NAT to 10.0.2.15:8080")

    def _wrong_password(self):
        admin = next(iter(self.creds))
        saved = self.creds[admin]
        self.creds[admin] = saved + "x"
        try:
            return self.dav("PROPFIND", "/", admin, depth="0")
        finally:
            self.creds[admin] = saved

    def run(self):
        self.require_emulator()
        if not self.args.skip_host:
            self.run_host_script()
        self.push_lib()
        ok, self.creds = self.install("first install")
        if ok and len(self.creds) == 3:
            self.check_config()
            self.record("runtime.env holds no plain password", not self.runtime_has_plain_passwords())
            self.check_access("first install")
        self.termux_sh(f". {LIB}; stop_nas", timeout=60)
        ok, shown_again = self.install("rerun")
        if ok:
            # A rerun keeps the logins: no new passwords are shown and the old ones still work.
            self.record("rerun keeps the passwords (none newly generated)", not shown_again)
            self.check_access("rerun")
        self.termux_sh(f". {LIB}; stop_nas; rm -f {LIB}", timeout=60)
        self.adb("emu", "redir", "del", f"tcp:{self.args.host_port}")
        Path(self.args.evidence).write_text(json.dumps(self.results, indent=2), encoding="utf-8")
        failed = [r["check"] for r in self.results if not r["ok"]]
        print(f"\n{len(self.results) - len(failed)}/{len(self.results)} checks passed")
        return 1 if failed else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--adb", default="adb")
    parser.add_argument("--serial", required=True, help="emulator-N only")
    parser.add_argument("--host-port", type=int, default=18080, help="PC port for the emulator NAT redirect")
    parser.add_argument("--evidence", default="nas-emulator-evidence.json")
    parser.add_argument("--skip-host", action="store_true", help="Termux already installed and bootstrapped")
    sys.exit(Acceptance(parser.parse_args()).run())


if __name__ == "__main__":
    main()
