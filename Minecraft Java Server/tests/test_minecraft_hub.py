"""Offline tests for the PC-side launcher of the Minecraft hub. No phone needed."""
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "minecraft_android_server_hub.py"
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("mc_hub", SCRIPT)
hub = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hub)

GIT_BASH = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git" / "bin" / "bash.exe"
BASH = str(GIT_BASH) if sys.platform == "win32" and GIT_BASH.exists() else shutil.which("bash")


class LaunchTests(unittest.TestCase):
    def launch(self, marker_after_attempts, inspectable=True):
        typed = []

        def fake(command, **_kwargs):
            if command[4:6] == ["input", "text"]:
                typed.append(command[6])
            if command[4:7] == ["run-as", "com.termux", "true"]:
                return mock.Mock(returncode=0 if inspectable else 1, stdout="", stderr="")
            if command[4:8] == ["run-as", "com.termux", "test", "-f"]:
                return mock.Mock(returncode=0 if len(typed) >= marker_after_attempts else 1, stdout="", stderr="")
            return mock.Mock(returncode=0, stdout="", stderr="")

        with mock.patch.object(hub, "run_command", side_effect=fake), mock.patch.object(hub.time, "sleep"):
            return hub.launch_hub_on_device("serial", "local.sh"), typed

    def test_types_again_when_termux_dropped_the_input(self):
        result, typed = self.launch(2)
        self.assertIn("Success", result)
        self.assertEqual(typed, ["bash%s/data/local/tmp/cellhasher_mc_hub.sh"] * 2)

    def test_reports_failure_after_all_attempts(self):
        result, typed = self.launch(99)
        self.assertIn("Error: the Minecraft hub did not start", result)
        self.assertEqual(len(typed), hub.LAUNCH_ATTEMPTS)

    def test_store_termux_types_once_and_says_so(self):
        result, typed = self.launch(99, inspectable=False)
        self.assertIn("not verifiable", result)
        self.assertEqual(len(typed), 1)

    def test_termux_addon_alone_is_not_termux(self):
        for stdout, expected in (("package:com.termux.boot\r\n", False),
                                 ("package:com.termux.boot\r\npackage:com.termux\r\n", True)):
            with mock.patch.object(hub, "run_command", return_value=mock.Mock(stdout=stdout)):
                self.assertEqual(hub.check_termux_installed("serial"), expected)

    @unittest.skipUnless(BASH, "bash is not available")
    def test_hub_writes_the_marker_the_launcher_checks(self):
        head = hub.TERMUX_HUB_SCRIPT.split("install_mcs_command() {")[0]
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "head.sh"
            script.write_text('export HOME="$PWD/home" PREFIX="$PWD/usr"\n' + head, encoding="utf-8", newline="\n")
            result = subprocess.run([BASH, "./head.sh"], cwd=tmp, capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)
            relative = hub.HUB_MARKER.split("/files/home/")[1]
            self.assertTrue((Path(tmp) / "home" / relative).is_file())

    @unittest.skipUnless(BASH, "bash is not available")
    def test_hub_syntax(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "hub.sh").write_text(hub.TERMUX_HUB_SCRIPT, encoding="utf-8", newline="\n")
            result = subprocess.run([BASH, "-n", "./hub.sh"], cwd=tmp, capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
