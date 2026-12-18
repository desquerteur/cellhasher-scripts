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


@unittest.skipUnless(BASH, "bash is not available")
class HubShellTests(unittest.TestCase):
    """Runs the hub's own shell functions in a scratch HOME/PREFIX, without its menu."""

    def run_hub(self, snippet, stdin="", fake_bin=None):
        body = hub.TERMUX_HUB_SCRIPT.rstrip()
        self.assertTrue(body.endswith("\nmain_menu || exit 0"))
        lib = body[: -len("main_menu || exit 0")] + "\nclear() { :; }\n"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "usr" / "bin").mkdir(parents=True)
            (root / "lib.sh").write_text(lib, encoding="utf-8", newline="\n")
            for name, text in (fake_bin or {}).items():
                path = root / "usr" / "bin" / name
                path.write_text("#!/usr/bin/env bash\n" + text, encoding="utf-8", newline="\n")
                path.chmod(0o755)
            (root / "test.sh").write_text(
                'export HOME="$PWD/home" PREFIX="$PWD/usr" PATH="$PWD/usr/bin:$PATH"\n'
                'mkdir -p "$HOME"\n. ./lib.sh\nset +e\n' + snippet, encoding="utf-8", newline="\n")
            # Bytes, not text: text mode on Windows would turn each "\n" of the answers into "\r\n".
            result = subprocess.run([BASH, "./test.sh"], cwd=tmp, input=stdin.encode("utf-8"),
                                    capture_output=True, timeout=120)
            result.stdout = result.stdout.decode("utf-8", "replace")
            result.stderr = result.stderr.decode("utf-8", "replace")
            self.root = root
            files = {str(p.relative_to(root)).replace("\\", "/"): p.read_text(encoding="utf-8", errors="replace")
                     for p in root.rglob("*") if p.is_file() and p.stat().st_size < 100_000}
            return result, files

    def test_year_based_versions_are_releases(self):
        snippet = ('for v in 26.4.1 26.1 1.21.11 1.8.9 26.4-rc-2 1.21-pre1 \'1.21";id;"\' \'$(id)\' "" 2; do\n'
                   '  is_valid_minecraft_version "$v" && echo "ok $v" || echo "no $v"; done')
        out = self.run_hub(snippet)[0].stdout.split("\n")
        for version in ("26.4.1", "26.1", "1.21.11", "1.8.9"):
            self.assertIn(f"ok {version}", out)
        for version in ("26.4-rc-2", "1.21-pre1", '1.21";id;"', "$(id)", "", "2"):
            self.assertIn(f"no {version}", out)

    def test_version_order_spans_both_numbering_schemes(self):
        snippet = ('version_is_older 1.21.11 26.1 && echo a; version_is_older 26.1 1.21.11 || echo b; '
                   'version_is_older 26.4 26.4.1 && echo c; version_is_older 26.4.1 26.4.1 || echo d; '
                   'version_is_older 1.9 1.21 && echo e')
        self.assertEqual(self.run_hub(snippet)[0].stdout.split(), ["a", "b", "c", "d", "e"])

    def test_version_prompt_refuses_shell_text(self):
        # The answer is saved into server.env, which the hub sources on every start.
        snippet = 'SERVER_TYPE=vanilla; prompt_minecraft_version; save_state; echo "chosen=$MC_VERSION"'
        fake = {"curl": "exit 1\n"}
        result, files = self.run_hub(snippet, stdin='1.21"; touch pwned; "\n26.4.1\n', fake_bin=fake)
        self.assertIn("chosen=26.4.1", result.stdout)
        self.assertIn('MC_VERSION="26.4.1"', files["home/cellhasher-mc/state/server.env"])
        self.assertNotIn("home/pwned", files)

    def test_saved_shell_text_is_not_used_as_version(self):
        snippet = ('mkdir -p "$STATE_DIR"; printf \'MC_VERSION="1.21;x"\\n\' > "$STATE_FILE"; '
                   'load_state; echo "v=[$MC_VERSION] java=$JAVA_MAJOR"')
        self.assertIn("v=[] java=21", self.run_hub(snippet)[0].stdout)

    def test_java_follows_mojang_and_falls_back_by_numbering(self):
        manifest = ('{"versions":[{"id":"26.4.1","url":"https://x/26.json"},'
                    '{"id":"1.21.11","url":"https://x/121.json"},{"id":"1.16.5","url":"https://x/116.json"}]}')
        fake = {"curl": (
            'url="${@: -1}"\n'
            f"case \"$url\" in *version_manifest*) echo '{manifest}';;\n"
            "  */26.json) echo '{\"javaVersion\":{\"majorVersion\":25}}';;\n"
            "  */121.json) echo '{\"javaVersion\":{\"majorVersion\":21}}';;\n"
            "  */116.json) echo '{\"javaVersion\":{\"majorVersion\":8}}';;\n"
            "  *) exit 22;; esac\n")}
        snippet = ('for v in 26.4.1 1.21.11 1.16.5 26.9 1.20.1; do echo "$v=$(java_major_for_version "$v")"; done')
        out = self.run_hub(snippet, fake_bin=fake)[0].stdout.split()
        self.assertEqual(out, ["26.4.1=25", "1.21.11=21", "1.16.5=21", "26.9=25", "1.20.1=21"])

    def test_start_script_runs_the_installed_jdk_by_path(self):
        snippet = ('mkdir -p "$PREFIX/lib/jvm/java-25-openjdk/bin"; printf "#!/bin/sh\\n" > "$PREFIX/lib/jvm/java-25-openjdk/bin/java"; '
                   'chmod 755 "$PREFIX/lib/jvm/java-25-openjdk/bin/java"; '
                   'SERVER_TYPE=vanilla MC_VERSION=26.4.1 RAM_GB=2 SERVER_JAR=server.jar JAVA_MAJOR=25; write_start_script')
        files = self.run_hub(snippet)[1]
        start = files["home/cellhasher-mc/start-server.sh"]
        self.assertIn('JAVA_REQUIRED="25"', start)
        self.assertRegex(start, r'JAVA_BIN=".*/usr/lib/jvm/java-25-openjdk/bin/java"')
        self.assertIn('"$JAVA_BIN" -Xms', start)
        self.assertIn("(1|[2-9][0-9])", start)

    def test_checksum_mismatch_discards_the_jar(self):
        snippet = ('printf abc > a.jar; verify_download_checksum sha256 a.jar '
                   'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad && echo good; '
                   'printf abd > b.jar; verify_download_checksum sha256 b.jar '
                   'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad || echo bad; '
                   'printf abc > c.jar; verify_download_checksum sha1 c.jar "" || echo none; '
                   'echo LEFT; ls *.jar')
        result = self.run_hub(snippet)[0]
        self.assertEqual([w for w in result.stdout.split() if w in {"good", "bad", "none"}], ["good", "bad", "none"])
        self.assertEqual(result.stdout.split("LEFT")[1].split(), ["a.jar"])

    def make_old_server(self, extra=""):
        return ('S="$BASE_DIR/server"; mkdir -p "$S/myworld/region" "$S/myworld_nether" "$S/plugins/Foo" "$S/libraries" ; '
                'echo level-name=myworld > "$S/server.properties"; echo r > "$S/myworld/region/r.0.0.mca"; '
                'echo n > "$S/myworld_nether/x"; echo "[]" > "$S/ops.json"; echo old > "$S/server.jar"; '
                'echo p > "$S/plugins/Foo.jar"; echo lib > "$S/libraries/old.jar"; echo b > "$S/bukkit.yml"; '
                'printf "SERVER_TYPE=\\"paper\\"\\nMC_VERSION=\\"1.21.11\\"\\nRAM_GB=\\"2\\"\\nSERVER_JAR=\\"server.jar\\"\\n" > "$STATE_FILE"; '
                + extra +
                # Stand-ins for the network and the JDK: a "new" jar that unzip accepts, Java 25 present.
                'ensure_packages() { :; }; ensure_java() { JAVA_MAJOR=$1; JAVA_BIN=true; }; java_major_for_version() { echo 25; }; '
                'get_latest_paper_version() { echo 26.4.1; }; get_latest_release_version() { echo 26.4.1; }; '
                'install_paper() { SERVER_JAR=server.jar; echo new > "$SERVER_DIR/server.jar"; mkdir -p "$SERVER_DIR/libraries"; '
                'echo genprops > "$SERVER_DIR/server.properties"; }; verify_server_jar() { [ -f "$1" ]; }; '
                'load_state; ')

    def test_reinstall_keeps_world_settings_and_plugins(self):
        snippet = self.make_old_server() + 'install_server; echo "rc=$?"'
        result, files = self.run_hub(snippet, stdin="1\n26.4.1\n2\n\n")
        self.assertIn("rc=0", result.stdout, result.stdout + result.stderr)
        live = "home/cellhasher-mc/server/"
        self.assertEqual(files[live + "server.jar"].strip(), "new")
        self.assertEqual(files[live + "myworld/region/r.0.0.mca"].strip(), "r")
        self.assertIn(live + "myworld_nether/x", files)
        self.assertIn("level-name=myworld", files[live + "server.properties"])
        self.assertIn(live + "ops.json", files)
        self.assertIn(live + "plugins/Foo.jar", files)
        self.assertIn(live + "bukkit.yml", files)
        self.assertNotIn(live + "libraries/old.jar", files)
        self.assertEqual(files["home/cellhasher-mc/server.previous/server.jar"].strip(), "old")

    def test_switching_software_keeps_world_but_parks_plugins(self):
        snippet = (self.make_old_server('install_vanilla() { install_paper; }; ')
                   + 'install_server; echo "rc=$?"')
        result, files = self.run_hub(snippet, stdin="2\n26.4.1\n2\n\n")
        self.assertIn("rc=0", result.stdout, result.stdout + result.stderr)
        live = "home/cellhasher-mc/server/"
        self.assertIn(live + "myworld/region/r.0.0.mca", files)
        self.assertNotIn(live + "plugins/Foo.jar", files)
        self.assertIn("home/cellhasher-mc/server.previous/plugins/Foo.jar", files)

    def test_fresh_world_leaves_the_old_one_recoverable(self):
        snippet = self.make_old_server() + 'install_server; echo "rc=$?"'
        result, files = self.run_hub(snippet, stdin="1\n26.4.1\n2\nn\n")
        self.assertIn("rc=0", result.stdout, result.stdout + result.stderr)
        self.assertNotIn("home/cellhasher-mc/server/myworld/region/r.0.0.mca", files)
        self.assertIn("home/cellhasher-mc/server.previous/myworld/region/r.0.0.mca", files)

    def test_downgrade_needs_a_yes_and_otherwise_changes_nothing(self):
        snippet = (self.make_old_server('sed -i s/1.21.11/26.4.1/ "$STATE_FILE"; ') + 'install_server; echo "rc=$?"')
        result, files = self.run_hub(snippet, stdin="1\n1.21.11\n2\n\n\n")
        self.assertIn("rc=1", result.stdout)
        self.assertIn("Cancelled", result.stdout)
        self.assertEqual(files["home/cellhasher-mc/server/server.jar"].strip(), "old")

    def test_failed_carry_over_restores_the_old_server(self):
        snippet = (self.make_old_server('carry_over_server_data() { mv "$1/ops.json" "$2/"; return 1; }; ')
                   + 'install_server; echo "rc=$?"')
        result, files = self.run_hub(snippet, stdin="1\n26.4.1\n2\n\n")
        self.assertIn("rc=1", result.stdout)
        live = "home/cellhasher-mc/server/"
        self.assertEqual(files[live + "server.jar"].strip(), "old")
        self.assertIn(live + "ops.json", files)
        self.assertIn(live + "myworld/region/r.0.0.mca", files)
        self.assertNotIn("home/cellhasher-mc/server.backup/server.jar", files)


if __name__ == "__main__":
    unittest.main()
