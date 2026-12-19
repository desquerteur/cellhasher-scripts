"""Offline tests for the PC side of the OpenClaw installer. No phone needed."""
import hashlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "openclaw_android_termux_installer.py"
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("openclaw_installer", SCRIPT)
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)

GIT_BASH = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git" / "bin" / "bash.exe"
BASH = str(GIT_BASH) if sys.platform == "win32" and GIT_BASH.exists() else shutil.which("bash")
NODE = shutil.which("node")
APK = "termux-app_v1+apt-android-7-github-debug_universal.apk"
URL = "https://github.com/termux/termux-app/releases/download/v1/" + APK


class LaunchTests(unittest.TestCase):
    def process(self, started_after_attempts, inspectable=True, status="success"):
        typed = []

        def fake(command, **_kwargs):
            args = command[4:]
            code, out = 0, ""
            if args[:2] == ["input", "text"]:
                typed.append(args[2])
            elif args[:2] == ["pm", "list"]:
                out = "package:com.termux\n"
            elif args == ["run-as", "com.termux", "true"]:
                code = 0 if inspectable else 1
            elif args[:4] == ["run-as", "com.termux", "test", "-f"]:
                code = 0 if len(typed) >= started_after_attempts else 1
            elif args[:3] == ["run-as", "com.termux", "cat"]:
                out = status
            return mock.Mock(returncode=code, stdout=out, stderr="")

        with mock.patch.object(installer, "run_subprocess", side_effect=fake), \
                mock.patch.object(installer.time, "sleep"), mock.patch("builtins.print"):
            return installer.process_device("serial", "termux.apk", "setup.sh"), typed

    def test_types_again_when_termux_dropped_the_input(self):
        result, typed = self.process(2)
        self.assertIn("OK - ", result)
        self.assertEqual(len(typed), 2)

    def test_lost_input_fails_instead_of_waiting_for_a_status(self):
        result, typed = self.process(99)
        self.assertIn("FAILED - Setup did not start", result)
        self.assertEqual(len(typed), installer.LAUNCH_ATTEMPTS)

    def test_store_termux_types_once_and_is_not_reported_as_ok(self):
        result, typed = self.process(99, inspectable=False)
        self.assertIn("UNVERIFIED", result)
        self.assertEqual(len(typed), 1)

    def test_setup_failure_is_reported(self):
        result, _ = self.process(1, status="failed:no space")
        self.assertIn("FAILED - no space", result)

    def test_termux_addon_alone_is_not_termux(self):
        for stdout, expected in (("package:com.termux.api\n", False), ("package:com.termux\n", True)):
            with mock.patch.object(installer, "run_subprocess", return_value=mock.Mock(stdout=stdout)):
                self.assertEqual(installer.is_termux_installed("serial"), expected)


class DownloadTests(unittest.TestCase):
    def fetch(self, asset):
        body = io.BytesIO(json.dumps({"assets": [asset]}).encode())
        with mock.patch.object(installer.urllib.request, "urlopen", return_value=body):
            return installer.fetch_termux_apk()

    def test_apk_comes_with_its_published_checksum(self):
        asset = {"name": APK, "browser_download_url": URL, "digest": "sha256:" + "a" * 64}
        self.assertEqual(self.fetch(asset), (URL, APK, "a" * 64))

    def test_apk_without_checksum_or_from_elsewhere_is_refused(self):
        with self.assertRaisesRegex(RuntimeError, "no SHA-256"):
            self.fetch({"name": APK, "browser_download_url": URL})
        with self.assertRaisesRegex(RuntimeError, "Unexpected"):
            self.fetch({"name": APK, "browser_download_url": "https://example.com/" + APK, "digest": "sha256:" + "a" * 64})

    def test_tampered_download_is_discarded(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch("builtins.print"):
            path = os.path.join(tmp, "termux.apk")
            with mock.patch.object(installer.urllib.request, "urlopen", return_value=io.BytesIO(b"tampered")):
                with self.assertRaisesRegex(RuntimeError, "SHA-256 mismatch"):
                    installer.download_file(URL, path, "a" * 64)
            self.assertFalse(os.path.exists(path))
            with mock.patch.object(installer.urllib.request, "urlopen", return_value=io.BytesIO(b"good")):
                installer.download_file(URL, path, hashlib.sha256(b"good").hexdigest())
            self.assertTrue(os.path.exists(path))


class SetupScriptTests(unittest.TestCase):
    def test_proot_distro_never_runs_with_ubuntu_path(self):
        # proot-distro finds `proot` through Termux's PATH; a clean Ubuntu env belongs after `--`.
        lines = installer.TERMUX_SETUP_SCRIPT.replace("\\\n", " ").splitlines()
        calls = [line for line in lines if "proot-distro\" login" in line]
        self.assertGreaterEqual(len(calls), 5)
        for line in calls:
            before = line.split("proot-distro\" login", 1)[0]
            self.assertNotIn("env -i", before, line)
            self.assertNotIn("PATH=/usr", before, line)


    def test_existing_ubuntu_is_detected_by_proot_distro_not_by_a_rootfs_path(self):
        # proot-distro 5 moved containers away from installed-rootfs/; a path check reinstalls
        # over the existing container and the rerun dies with "container 'ubuntu' already exists".
        script = installer.TERMUX_SETUP_SCRIPT
        self.assertNotIn("installed-rootfs", script)
        install = script.index("proot-distro install ubuntu")
        guard = script.rfind("if ! ubuntu_installed; then", 0, install)
        self.assertNotEqual(guard, -1)
        self.assertNotIn("\nfi\n", script[guard:install])
        self.assertIn('"$PREFIX/bin/proot-distro" login ubuntu -- /bin/true', script)

    def test_node_comes_from_the_24_line_and_is_gated_before_npm(self):
        # openclaw@2026.12.x refuses Node 22 in its preinstall step (emulator run 4, #38).
        script = installer.TERMUX_SETUP_SCRIPT
        self.assertNotIn("setup_22.x", script)
        self.assertIn("https://deb.nodesource.com/setup_24.x", script)
        gate = script.index("if ! node_ok; then\n  echo \"OpenClaw needs Node.js")
        self.assertLess(gate, script.index("npm install -g openclaw"))

    @unittest.skipUnless(NODE, "node is not available")
    def test_node_version_gate_matches_openclaw_engines(self):
        script = installer.TERMUX_SETUP_SCRIPT
        start = script.index("node -e '") + len("node -e '")
        expr = script[start:script.index("' 2>/dev/null", start)]
        cases = {"22.24.0": 1, "24.15.9": 1, "24.16.0": 0, "24.22.1": 0, "25.2.0": 1, "26.0.5": 1,
                 "26.1.0": 0, "27.0.0": 0}
        for version, expected in cases.items():
            code = subprocess.run([NODE, "-e", expr.replace("process.versions.node", repr(version))],
                                  check=False, capture_output=True, timeout=60).returncode
            self.assertEqual(code, expected, version)


FAKE_PROOT_DISTRO = r'''#!/bin/bash
# Stand-in for proot-distro: answers the setup script's Ubuntu commands from files in $FAKE_STATE.
state="$FAKE_STATE"
[ "$1" = login ] || { echo "other: $*" >> "$state/calls"; exit 0; }
payload="${*: -1}"
echo "login: $payload" >> "$state/calls"
case "$payload" in
  /bin/true) exit 0 ;;
  *"getent hosts"*) [ -e "$state/dns_ok" ] ;;
  *"rm -f /etc/resolv.conf"*) echo "rewrote resolv.conf" >> "$state/calls"; [ -z "${FIX_DNS:-}" ] || touch "$state/dns_ok" ;;
  *"ls -l /etc/resolv.conf"*) echo "lrwxrwxrwx /etc/resolv.conf -> ../run/systemd/resolve/stub-resolv.conf" ;;
  *"command -v openclaw"*) [ ! -e "$state/openclaw" ] || echo /usr/bin/openclaw ;;
  *"test -f /root/hijack.js"*) [ -e "$state/openclaw" ] ;;
  /bin/bash)
    cat > "$state/ubuntu_setup.sh"
    echo "ran ubuntu setup" >> "$state/calls"
    if [ -n "${APT_FAIL:-}" ]; then echo "Error: Unable to locate package curl"; exit 100; fi
    touch "$state/openclaw" ;;
  *) exit 0 ;;
esac
'''


@unittest.skipUnless(BASH, "bash is not available")
class SetupFlowTests(unittest.TestCase):
    """Runs the real setup script in bash, with Termux's commands replaced by stubs."""

    def run_setup(self, dns_ok=False, fix_dns=False, apt_fail=False):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        root = Path(tmp).as_posix()
        if len(root) > 1 and root[1] == ":":   # Git Bash: C:/x -> /c/x, so PATH entries keep no colon
            root = "/" + root[0].lower() + root[2:]
        state = Path(tmp) / "state"
        state.mkdir()
        if dns_ok:
            (state / "dns_ok").touch()
        script = installer.TERMUX_SETUP_SCRIPT.replace("/data/user/0/com.termux/files", root + "/termux")
        script = script.replace('export PATH="$PREFIX/bin:/system/bin"', 'export PATH="$PREFIX/bin:/usr/bin:/bin"', 1)
        bin_dir = Path(tmp) / "termux" / "usr" / "bin"
        bin_dir.mkdir(parents=True)
        (Path(tmp) / "termux" / "home").mkdir()
        stubs = {"proot-distro": FAKE_PROOT_DISTRO, "pkg": "#!/bin/bash\nexit 0\n",
                 "python": "#!/bin/bash\nexit 0\n", "termux-wake-lock": "#!/bin/bash\nexit 0\n"}
        for name, body in stubs.items():
            (bin_dir / name).write_text(body, encoding="utf-8", newline="\n")
        (Path(tmp) / "setup.sh").write_text(script, encoding="utf-8", newline="\n")
        env = dict(os.environ, FAKE_STATE=state.as_posix())
        if fix_dns:
            env["FIX_DNS"] = "1"
        if apt_fail:
            env["APT_FAIL"] = "1"
        result = subprocess.run([BASH, "./setup.sh"], check=False, cwd=tmp, env=env, capture_output=True, text=True,
                                timeout=120)
        logs = Path(tmp) / "termux" / "home" / "server" / "logs"
        status = (logs / "openclaw-install.status").read_text(encoding="utf-8").strip()
        log = (logs / "openclaw-install.log").read_text(encoding="utf-8")
        calls = (state / "calls").read_text(encoding="utf-8") if (state / "calls").exists() else ""
        return result.returncode, status, log, calls

    def test_working_dns_is_left_alone(self):
        code, status, _, calls = self.run_setup(dns_ok=True)
        self.assertEqual((code, status), (0, "success"))
        self.assertNotIn("rewrote resolv.conf", calls)

    def test_broken_ubuntu_dns_is_repaired_before_apt(self):
        code, status, log, calls = self.run_setup(fix_dns=True)
        self.assertEqual((code, status), (0, "success"))
        self.assertIn("stub-resolv.conf", log)   # the old configuration is kept in the log
        self.assertIn("[OK] Ubuntu resolves host names", log)
        self.assertLess(calls.index("rewrote resolv.conf"), calls.index("ran ubuntu setup"))

    def test_unrepairable_dns_fails_clearly_without_running_apt(self):
        code, status, _, calls = self.run_setup()
        self.assertEqual(code, 24)
        self.assertEqual(status, "failed:Ubuntu cannot resolve host names (tried 1.1.1.1, 8.8.8.8, 9.9.9.9)")
        self.assertNotIn("ran ubuntu setup", calls)

    def test_failed_package_setup_is_reported_not_unexpected_exit(self):
        code, status, log, _ = self.run_setup(dns_ok=True, apt_fail=True)
        self.assertEqual(code, 25)
        self.assertTrue(status.startswith("failed:Ubuntu package setup failed"), status)
        self.assertIn("Unable to locate package curl", log)


@unittest.skipUnless(BASH, "bash is not available")
class SyntaxTests(unittest.TestCase):
    def test_setup_script(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "setup.sh").write_text(installer.TERMUX_SETUP_SCRIPT, encoding="utf-8", newline="\n")
            result = subprocess.run([BASH, "-n", "./setup.sh"], cwd=tmp, capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
