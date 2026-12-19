"""Acceptance run of the Minecraft hub on a dedicated Android emulator.

It never touches a physical phone: the serial must be `emulator-N` and the
device must report ro.kernel.qemu=1. Needs the GitHub (debug) build of Termux,
which the host script installs when Termux is missing.

Steps:
  1. Run the real host script over ADB and check the hub really started in
     Termux from the typed command (launcher check, issue #27).
  2. Install Paper (latest release) through the hub's own functions: the JDK
     Mojang lists for that version must be installed and used by full path
     (#31), the jar checksum must be verified (#32).
  3. Start the server, wait for "Done", check port 25565 answers through the
     emulator NAT, stop it cleanly.
  4. Put a marker into the world, reinstall the same software and version with
     "keep the world": marker and ops.json must survive, the old jar must be in
     server.previous (#30).

Example (Windows):
  py -3 tests/emulator_acceptance.py --adb %LOCALAPPDATA%\\Android\\Sdk\\platform-tools\\adb.exe ^
      --serial emulator-5602 --evidence mc-emulator-evidence.json
"""

import argparse
import datetime
import importlib.util
import json
import os
import re
import shlex
import socket
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
HOST_SCRIPT = HERE.parent / "minecraft_android_server_hub.py"
PREFIX = "/data/data/com.termux/files/usr"
HOME = "/data/data/com.termux/files/home"
BASE = HOME + "/cellhasher-mc"
LIB = HOME + "/mc-acceptance-lib.sh"
CTL = HOME + "/mc-acceptance.ctl"
MIRROR = "deb https://packages-cf.termux.dev/apt/termux-main stable main"


def load_hub():
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location("mc_hub", HOST_SCRIPT)
    hub = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hub)
    return hub


class Acceptance:
    def __init__(self, args):
        self.args = args
        self.results = []

    # --- plumbing -------------------------------------------------------
    def adb(self, *command, timeout=60, input_bytes=None):
        result = subprocess.run([self.args.adb, "-s", self.args.serial, *command],
                                input=input_bytes, capture_output=True, timeout=timeout)
        result.out = (result.stdout + result.stderr).decode("utf-8", "replace").replace("\r\n", "\n")
        return result

    def termux_sh(self, script, timeout=120):
        """Run a bash snippet as the Termux app user with Termux's environment (see the NAS harness)."""
        new_lib, old_lib = f"{PREFIX}/lib/libtermux-exec-ld-preload.so", f"{PREFIX}/lib/libtermux-exec.so"
        preload = f"$([ -f {new_lib} ] && echo {new_lib} || echo {old_lib})"
        env = (f"HOME={HOME} PREFIX={PREFIX} PATH={PREFIX}/bin:/system/bin "
               f"LD_PRELOAD={preload} TERMUX_EXEC__SYSTEM_LINKER_EXEC__MODE=disable "
               f"TMPDIR={PREFIX}/tmp LANG=en_US.UTF-8 DEBIAN_FRONTEND=noninteractive")
        command = f"cd {HOME} && env {env} {PREFIX}/bin/bash -c {shlex.quote(script)}"
        try:
            return self.adb("shell", "run-as", "com.termux", "sh", "-c", shlex.quote(command), timeout=timeout)
        except subprocess.TimeoutExpired:
            result = subprocess.CompletedProcess([], 124, b"", b"")
            result.out = f"timed out after {timeout} s"
            return result

    def read(self, path):
        return self.adb("shell", "run-as", "com.termux", "cat", path).out

    def exists(self, path):
        return self.adb("shell", "run-as", "com.termux", "test", "-e", path).returncode == 0

    def record(self, name, ok, detail=""):
        self.results.append({"check": name, "ok": bool(ok), "detail": detail,
                             "at": datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds")})
        print(f"{'PASS' if ok else 'FAIL'}: {name}" + (f" - {detail}" if detail else ""), flush=True)
        return ok

    def save_log(self, label, text):
        Path(self.args.evidence).with_suffix(f".{label}.log").write_text(text, encoding="utf-8")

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
        if self.adb("shell", "getprop", "ro.kernel.qemu").out.strip() != "1":
            sys.exit("Refusing: the device does not report ro.kernel.qemu=1.")
        info = {key: self.adb("shell", "getprop", key).out.strip()
                for key in ("ro.build.version.release", "ro.build.version.sdk", "ro.product.cpu.abi")}
        self.record("target is a dedicated emulator", True, json.dumps(info))

    def run_host_script(self):
        env = dict(os.environ, adb_path=self.args.adb, devices=self.args.serial, PYTHONUTF8="1")
        result = subprocess.run([sys.executable, "-B", str(HOST_SCRIPT)], env=env, capture_output=True,
                                text=True, encoding="utf-8", errors="replace", timeout=900)
        log = result.stdout + result.stderr
        self.save_log("host", log)
        launched = "Success: Minecraft hub opened in Termux" in log
        self.record("host script: hub started in Termux from the typed command", launched,
                    next((line for line in log.splitlines() if self.args.serial in line and ":" in line), "")[:300])
        self.record("launcher marker written by the hub", self.exists(BASE + "/state/hub.launched"))
        shot = subprocess.run([self.args.adb, "-s", self.args.serial, "exec-out", "screencap", "-p"],
                              capture_output=True, timeout=30).stdout
        Path(self.args.evidence).with_suffix(".hub.png").write_bytes(shot)
        # Leave the interactive hub so it does not hold the terminal during the install below.
        self.adb("shell", "am", "force-stop", "com.termux")

    def prepare(self):
        if self.args.pin_mirror:
            self.termux_sh(f"printf '%s\\n' {shlex.quote(MIRROR)} > {PREFIX}/etc/apt/sources.list")
        body = load_hub().TERMUX_HUB_SCRIPT.rstrip()
        assert body.endswith("\nmain_menu || exit 0")
        lib = body[: -len("main_menu || exit 0")]
        # Sourced from a file, $0 is not the hub; do not let it overwrite the installed `mcs` hub copy.
        assert lib.count("\n}\n\ninstall_mcs_command\n") == 1
        lib = lib.replace("\n}\n\ninstall_mcs_command\n", "\n}\n\n") + "\nclear() { :; }\nset +e\n"
        self.adb("shell", "run-as", "com.termux", "sh", "-c", shlex.quote(f"umask 077; cat > {LIB}"),
                 input_bytes=lib.encode("utf-8"))

    def install(self, label, answers):
        # Answers in order: software, version (empty = latest), RAM in GB, then "keep the world?" if asked.
        script = (f". {LIB}; load_state; printf {shlex.quote(answers)} | install_server; "
                  f"echo \"install-rc=$?\"")
        result = self.termux_sh(script, timeout=self.args.install_timeout)
        clean = re.sub(r"\x1b\[[0-9;]*m", "", result.out)
        self.save_log(label, clean)
        ok = "install-rc=0" in clean
        tail = " | ".join(line for line in clean.splitlines()[-4:] if line.strip())
        self.record(f"{label}: install through the hub", ok, tail[:400])
        return ok, clean

    def check_java_and_jar(self, log):
        state = self.read(BASE + "/state/server.env")
        version = (re.search(r'^MC_VERSION="([^"]*)"', state, re.M) or [None, ""])[1]
        java = (re.search(r'^JAVA_MAJOR="([^"]*)"', state, re.M) or [None, ""])[1]
        expected = "21" if version.startswith("1.") else "25"
        self.record("state: Minecraft version and the Java it needs", bool(version) and java == expected,
                    f"MC_VERSION={version} JAVA_MAJOR={java} (expected {expected})")
        start = self.read(BASE + "/start-server.sh")
        java_bin = f"{PREFIX}/lib/jvm/java-{java}-openjdk/bin/java"
        self.record("start script calls that JDK by its full path", f'JAVA_BIN="{java_bin}"' in start)
        out = self.termux_sh(f"{java_bin} -version 2>&1 | head -n1").out.strip()
        self.record(f"OpenJDK {java} runs", f'version "{java}' in out, out[:200])
        self.record("server jar checksum verified", "sha256 checksum verified." in log)

    def start_and_stop(self, label):
        self.termux_sh(f": > {CTL}; cd {BASE}; nohup bash -c 'tail -f {CTL} | ./start-server.sh' "
                       f"> {BASE}/acceptance-run.log 2>&1 &", timeout=30)
        latest = BASE + "/server/logs/latest.log"
        done = self.wait_for(lambda: "Done (" in self.read(latest), self.args.start_timeout, 10)
        lines = self.read(latest).strip().splitlines()
        self.record(f"{label}: server reports Done", done, lines[-1][:200] if lines else "no log")
        if done:
            self.adb("emu", "redir", "add", f"tcp:{self.args.host_port}:25565")
            try:
                with socket.create_connection(("127.0.0.1", self.args.host_port), timeout=10):
                    reachable = True
            except OSError:
                reachable = False
            self.record(f"{label}: port 25565 accepts connections via emulator NAT", reachable)
            self.adb("emu", "redir", "del", f"tcp:{self.args.host_port}")
        self.termux_sh(f"echo stop >> {CTL}", timeout=30)
        # "[j]ar" keeps pgrep from matching this very bash -c command line, which holds the pattern too.
        running = "pgrep -f '[j]ar server.jar nogui' >/dev/null && echo RUNNING || true"
        stopped = self.wait_for(lambda: "RUNNING" not in self.termux_sh(running).out, 120, 5)
        self.termux_sh("pkill -f 'tail -f .*mc-acceptance.ctl' || true; "
                       "pkill -f 'jar server.jar nogui' || true", timeout=30)
        self.save_log(f"{label}.server", self.read(latest))
        self.record(f"{label}: server stops on 'stop'", stopped)

    def reinstall_keeps_world(self):
        level = self.termux_sh(f". {LIB}; server_level_name {BASE}/server").out.strip() or "world"
        marker = f"{BASE}/server/{level}/cellhasher-acceptance.txt"
        self.termux_sh(f"echo kept > {marker}; echo '[{{\"name\":\"acceptance\"}}]' > {BASE}/server/ops.json")
        old_jar = self.termux_sh(f"sha256sum {BASE}/server/server.jar | cut -d' ' -f1").out.strip()
        ok, _ = self.install("reinstall", f"1\\n\\n{self.args.ram}\\n\\n")
        if not ok:
            return
        self.record("reinstall: world kept", self.read(marker).strip() == "kept")
        self.record("reinstall: ops.json kept", "acceptance" in self.read(BASE + "/server/ops.json"))
        prev = self.termux_sh(f"sha256sum {BASE}/server.previous/server.jar 2>/dev/null | cut -d' ' -f1").out.strip()
        self.record("reinstall: previous jar parked in server.previous", bool(old_jar) and prev == old_jar)
        self.start_and_stop("reinstall")

    def run(self):
        self.require_emulator()
        if not self.args.skip_host:
            self.run_host_script()
        self.prepare()
        ok, log = self.install("first install", f"1\\n\\n{self.args.ram}\\n\\n")
        if ok:
            self.check_java_and_jar(log)
            self.start_and_stop("first install")
            self.reinstall_keeps_world()
        self.termux_sh(f"rm -f {LIB} {CTL}", timeout=30)
        Path(self.args.evidence).write_text(json.dumps(self.results, indent=2), encoding="utf-8")
        failed = [r["check"] for r in self.results if not r["ok"]]
        print(f"\n{len(self.results) - len(failed)}/{len(self.results)} checks passed")
        return 1 if failed else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--adb", default="adb")
    parser.add_argument("--serial", required=True, help="emulator-N only")
    parser.add_argument("--host-port", type=int, default=25599, help="PC port for the emulator NAT redirect")
    parser.add_argument("--ram", default="1", help="RAM in GB answered to the hub (the AVD is small)")
    parser.add_argument("--install-timeout", type=int, default=2400)
    parser.add_argument("--start-timeout", type=int, default=900)
    parser.add_argument("--evidence", default="mc-emulator-evidence.json")
    parser.add_argument("--skip-host", action="store_true", help="Termux already installed and bootstrapped")
    parser.add_argument("--no-pin-mirror", dest="pin_mirror", action="store_false",
                        help="keep Termux's random mirror (a mid-sync mirror can break apt)")
    sys.exit(Acceptance(parser.parse_args()).run())


if __name__ == "__main__":
    main()
