"""Offline regression tests for the NAS hub. They need bash (Git Bash on Windows), no phone.

Every test sources the embedded Termux script without its final ``main_menu`` call,
inside its own temporary HOME, with the Termux commands replaced by stubs.
"""
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "cellhasher_android_nas_hub.py"
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("nas_hub", SCRIPT)
hub = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hub)

GIT_BASH = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git" / "bin" / "bash.exe"
BASH = str(GIT_BASH) if sys.platform == "win32" and GIT_BASH.exists() else shutil.which("bash")

STUBS = r'''
clear() { :; }
sleep() { :; }
get_device_ip() { printf '192.0.2.10'; }
termux-wake-lock() { :; }
termux-wake-unlock() { :; }
cat > "$DUFS_BIN" <<'EOF'
#!/bin/sh
case "$1" in
  version) echo 6.0.0 ;;
  bcrypt) echo "args:$*" >> "$HOME/bcrypt-args"; read -r pw; [ -n "$pw" ] || exit 1
          printf '$2a$10$%s\n' "$(printf '%s' "$pw" | sha256sum | cut -c1-53)" ;;
esac
EOF
chmod 755 "$DUFS_BIN"
load_runtime
DUFS_VERSION="$WEBDAV_VERSION"
'''

LEGACY = r'''cat > "$RUNTIME_ENV" <<'EOF'
NAS_PORT='8080'
DUFS_VERSION='6.0.0'
ADMIN_USER='admin'
ADMIN_PASS='mine-own-pw'
UPLOADER_USER='uploader'
UPLOADER_PASS='upload123'
VIEWER_USER='viewer'
VIEWER_PASS=''
EOF
printf 'users:\n  - username: admin\n    password: mine-own-pw\n' > "$DUFS_CONFIG"
load_runtime; DUFS_VERSION="$WEBDAV_VERSION"
'''


@unittest.skipUnless(BASH, "bash is not available")
class HubShellTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        body = hub.TERMUX_HUB_SCRIPT.rstrip()
        self.assertTrue(body.endswith("\nmain_menu"))
        (Path(self.tmp.name) / "home").mkdir()
        (Path(self.tmp.name) / "lib.sh").write_text(body[: -len("main_menu")], encoding="utf-8", newline="\n")

    def run_hub(self, code, stdin=""):
        script = 'export HOME="$PWD/home"\n. ./lib.sh\n' + STUBS + code
        (Path(self.tmp.name) / "test.sh").write_text(script, encoding="utf-8", newline="\n")
        result = subprocess.run([BASH, "./test.sh"], cwd=self.tmp.name, input=stdin.encode(),  # bytes: no CRLF on Windows
                                capture_output=True, timeout=120)
        return (result.stdout + result.stderr).decode("utf-8", "replace").replace("\r\n", "\n")

    def test_syntax(self):
        result = subprocess.run([BASH, "-n", "./lib.sh"], cwd=self.tmp.name, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_config_holds_only_hashes_and_quotes_values(self):
        out = self.run_hub(r'''ensure_password_hashes; ADMIN_USER="@bob"; write_dufs_config; echo "rc=$?"
cat "$DUFS_CONFIG" "$RUNTIME_ENV" "$HOME/bcrypt-args"''')
        self.assertIn("rc=0", out)
        self.assertIn("username: '@bob'", out)
        self.assertEqual(out.count("password: '{bcrypt}$2a$10$"), 3, out)
        self.assertNotIn("_PASS=", out)
        args = [line for line in out.splitlines() if line.startswith("args:")]
        self.assertEqual(args, ["args:bcrypt"] * 3)  # the password never goes on the command line

    def test_new_passwords_are_shown_once(self):
        out = self.run_hub("ensure_password_hashes; show_credentials; echo ---; show_credentials")
        first, second = out.split("---")
        self.assertIn("not shown again", first)
        self.assertEqual(first.count(" / "), 3)
        self.assertNotIn(" / ", second)

    def test_config_write_refuses_without_hashes(self):
        out = self.run_hub('write_dufs_config; echo "rc=$?"; ls "$ETC_DIR"')
        self.assertIn("rc=1", out)
        self.assertNotIn("webdav.yaml", out)

    def test_hash_failure_stops_the_install_step(self):
        out = self.run_hub(r'printf "#!/bin/sh\nexit 1\n" > "$DUFS_BIN"; ensure_password_hashes; echo "rc=$?"')
        self.assertIn("rc=1", out)

    def test_old_webdav_needs_the_update(self):
        out = self.run_hub('ensure_password_hashes; DUFS_VERSION=5.18.1; save_runtime; start_nas; echo "rc=$?"')
        self.assertIn("needs the update", out)
        self.assertIn("rc=1", out)

    def test_legacy_install_keeps_own_password_and_replaces_defaults(self):
        out = self.run_hub(LEGACY + r'''start_nas; echo "start-rc=$?"
ensure_password_hashes; echo "rc=$?"
[ "$ADMIN_HASH" = "$(hash_password mine-own-pw)" ] && echo ADMIN-KEPT
[ "$UPLOADER_HASH" = "$(hash_password upload123)" ] && echo DEFAULT-KEPT
show_credentials
echo "pass-lines=$(grep -c PASS= "$RUNTIME_ENV")"; echo "plain=$(grep -c mine-own-pw "$RUNTIME_ENV")"
grep -l mine-own-pw "$LEGACY_BACKUP_DIR"/*
drop_legacy_backup; [ -d "$LEGACY_BACKUP_DIR" ] || echo BACKUP-GONE''')
        self.assertIn("needs the update", out)
        self.assertIn("start-rc=1", out)
        self.assertIn("rc=0", out)
        self.assertIn("ADMIN-KEPT", out)
        self.assertNotIn("DEFAULT-KEPT", out)
        self.assertIn("uploader / ", out)  # replaced default, shown once
        self.assertIn("viewer / ", out)    # missing one, generated
        self.assertNotIn("admin / ", out)  # the user's own password is not echoed
        self.assertIn("pass-lines=0", out)
        self.assertIn("plain=0", out)
        self.assertIn("pre-hash-backup/runtime.env", out)
        self.assertIn("pre-hash-backup/webdav.yaml", out)
        self.assertIn("BACKUP-GONE", out)

    def test_password_change_stores_only_the_hash(self):
        out = self.run_hub('ensure_password_hashes; edit_password; echo "plain=$(grep -c my-new-password "$RUNTIME_ENV")"',
                           stdin="1\nmy-new-password\n")
        self.assertIn("Password updated", out)
        self.assertIn("plain=0", out)
        for value in ("short", "admin123", "has space here"):
            out = self.run_hub("ensure_password_hashes; edit_password", stdin=f"1\n{value}\n")
            self.assertIn("Invalid password", out, value)

    def test_package_failure_is_reported(self):
        out = self.run_hub('pkg() { return 100; }; ensure_base_packages; echo "rc=$?"')
        self.assertIn("rc=100", out)

    def test_wrong_checksum_is_rejected(self):
        out = self.run_hub('''
uname() { echo aarch64; }
curl() { while [ "$#" -gt 0 ]; do [ "$1" = -o ] && echo tampered > "$2"; shift; done; }
install_dufs; echo "rc=$?"; ls "$TMP_DIR"''')
        self.assertIn("does not match its SHA-256", out)
        self.assertIn("rc=1", out)
        self.assertNotIn("webdav.tar.gz", out)

    def test_tunnel_url_is_read_from_log_when_status_is_empty(self):
        out = self.run_hub('''
: > "$TUNNEL_STATUS_FILE"
printf 'POST https://api.trycloudflare.com/tunnel\\nINF |  https://two-words.trycloudflare.com  |\\n' > "$TUNNEL_LOG_FILE"
echo "url=[$(extract_tunnel_url)]"''')
        self.assertIn("url=[https://two-words.trycloudflare.com]", out)

    # A protected, running NAS: hashed logins, config written, server answers 401.
    TUNNEL_STUBS = '''
ensure_password_hashes >/dev/null; write_dufs_config
nas_is_running() { return 0; }
login_probe() { printf '%s' "${PROBE-401}"; }
restart_nas() { echo RESTARTED; settings_fingerprint > "$APPLIED_FILE"; }
ensure_cloudflared() { echo WOULD-PUBLISH; return 1; }
'''

    def assert_refused(self, out, reason):
        self.assertIn("Refusing to publish", out)
        self.assertIn(reason, out)
        self.assertNotIn("WOULD-PUBLISH", out)

    def test_tunnel_opens_when_every_check_passes(self):
        out = self.run_hub(self.TUNNEL_STUBS + 'settings_fingerprint > "$APPLIED_FILE"; start_tunnel')
        self.assertNotIn("RESTARTED", out)
        self.assertIn("WOULD-PUBLISH", out)

    def test_tunnel_restarts_nas_that_still_runs_with_old_logins(self):
        out = self.run_hub(self.TUNNEL_STUBS + 'echo stale > "$APPLIED_FILE"; start_tunnel')
        self.assertLess(out.index("RESTARTED"), out.index("WOULD-PUBLISH"))

    def test_tunnel_refuses_when_nas_answers_without_login(self):
        for status in ("200", "207", "000", ""):
            out = self.run_hub(self.TUNNEL_STUBS + f'PROBE="{status}"; settings_fingerprint > "$APPLIED_FILE"; start_tunnel')
            self.assert_refused(out, "instead of 401")

    def test_tunnel_refuses_legacy_plain_passwords(self):
        out = self.run_hub(self.TUNNEL_STUBS + LEGACY + 'nas_is_running() { return 0; }; start_tunnel')
        self.assert_refused(out, "not stored as hashes")

    def test_tunnel_refuses_old_webdav(self):
        out = self.run_hub(self.TUNNEL_STUBS + 'DUFS_VERSION=5.18.1; save_runtime; start_tunnel')
        self.assert_refused(out, "is not installed")

    def test_tunnel_refuses_a_config_with_an_extra_or_plain_login(self):
        out = self.run_hub(self.TUNNEL_STUBS + r'''settings_fingerprint > "$APPLIED_FILE"
printf '  - username: guest\n    password: guest\n' >> "$DUFS_CONFIG"; start_tunnel''')
        self.assert_refused(out, "exactly three hashed logins")

    def test_tunnel_refuses_when_running_settings_are_unknown(self):
        out = self.run_hub(self.TUNNEL_STUBS + 'restart_nas() { return 1; }; rm -f "$APPLIED_FILE"; start_tunnel')
        self.assertNotIn("WOULD-PUBLISH", out)

    def test_external_path_validation(self):
        out = self.run_hub('''
for p in "" relative / // /tmp/.. "$BASE_DIR" "$NAS_ROOT/x" "$HOME" "$HOME/backup" /sdcard/nas; do
    valid_external_path "$p" && echo "ok:$p" || echo "bad:$p"
done''')
        bad = [line for line in out.splitlines() if line.startswith("bad:")]
        good = [line for line in out.splitlines() if line.startswith("ok:")]
        self.assertEqual(len(bad), 8, out)
        self.assertEqual(len(good), 2, out)
        self.assertIn("ok:/sdcard/nas", good)

    def test_push_never_runs_for_empty_path_and_never_deletes(self):
        out = self.run_hub('''
rsync() { echo "RSYNC $*"; }
EXTERNAL_MODE=local; EXTERNAL_PATH=""; push_data_to_external; echo "rc=$?"
[ -f "$SYNC_LOG_FILE" ] && echo LOGGED
EXTERNAL_PATH="$HOME/backup"; push_data_to_external; cat "$SYNC_LOG_FILE"''')
        self.assertIn("rc=1", out)
        self.assertNotIn("LOGGED", out)
        self.assertIn("RSYNC", out)
        self.assertNotIn("--delete", out)

    def test_sync_keeps_newer_files_in_every_direction(self):
        out = self.run_hub('''
rsync() { echo "SYNC rsync $*"; }
rclone() { echo "SYNC rclone $*"; }
mkdir -p "$HOME/backup"
EXTERNAL_MODE=local; EXTERNAL_PATH="$HOME/backup"; push_data_to_external; pull_data_from_external
EXTERNAL_MODE=rclone; RCLONE_REMOTE="box:nas"; push_data_to_external; pull_data_from_external
cat "$SYNC_LOG_FILE"''')
        calls = [line for line in out.splitlines() if line.startswith("SYNC ")]
        self.assertEqual(len(calls), 4, out)
        for call in calls:
            self.assertIn(" --update ", call)

    @unittest.skipUnless(BASH and subprocess.run([BASH, "-c", "command -v rsync"], capture_output=True).returncode == 0,
                         "rsync is not available")
    def test_real_rsync_keeps_the_newer_file(self):
        out = self.run_hub('''
mkdir -p "$HOME/backup"; EXTERNAL_MODE=local; EXTERNAL_PATH="$HOME/backup"
echo old > "$NAS_ROOT/a"; touch -d 2026-01-01 "$NAS_ROOT/a"; echo newer-edit > "$HOME/backup/a"
push_data_to_external; echo "external=$(cat "$HOME/backup/a")"
pull_data_from_external; echo "nas=$(cat "$NAS_ROOT/a")"''')
        self.assertIn("external=newer-edit", out)
        self.assertIn("nas=newer-edit", out)

    def test_failed_sync_is_reported(self):
        out = self.run_hub('''
rsync() { echo "disk full"; return 23; }
EXTERNAL_MODE=local; EXTERNAL_PATH="$HOME/backup"; push_data_to_external; echo "rc=$?"''')
        self.assertIn("Push failed", out)
        self.assertIn("rc=1", out)

    def test_port_validation(self):
        for value in ("abc", "80", "65536", "8080; x"):
            out = self.run_hub('change_nas_port; echo "port=$NAS_PORT"', stdin=value + "\n")
            self.assertIn("port=8080", out, value)
        self.assertIn("port=9090", self.run_hub('change_nas_port; echo "port=$NAS_PORT"', stdin="9090\n"))

    def test_username_validation(self):
        for value in ("..", "viewer", "a b"):
            out = self.run_hub('edit_username; echo "admin=$ADMIN_USER"', stdin=f"1\n{value}\n")
            self.assertIn("admin=admin", out, value)

    def test_stale_pid_of_another_process_does_not_count(self):
        out = self.run_hub('echo $$ > "$DUFS_PID_FILE"; nas_is_running && echo running || echo stopped')
        self.assertIn("stopped", out)

    def test_nas_resumes_after_unclean_stop_only(self):
        code = 'nas_installed() { return 0; }; start_nas() { echo STARTED; }\n'
        self.assertIn("STARTED", self.run_hub(code + 'echo 999999 > "$DUFS_PID_FILE"; resume_nas'))
        self.assertNotIn("STARTED", self.run_hub(code + "resume_nas"))

    def test_menu_ends_on_closed_input(self):
        self.assertIn("1. Install or reinstall NAS", self.run_hub("main_menu"))


class HostTests(unittest.TestCase):
    def installed(self, stdout):
        with mock.patch.object(hub, "run_command", return_value=mock.Mock(stdout=stdout)):
            return hub.check_termux_installed("serial")

    def test_termux_addon_alone_is_not_termux(self):
        self.assertFalse(self.installed("package:com.termux.boot\r\n"))
        self.assertTrue(self.installed("package:com.termux.boot\r\npackage:com.termux\r\n"))

    def launch(self, marker_after_attempts, inspectable=True):
        typed = []

        def fake(command, **_kwargs):
            if command[4:6] == ["input", "text"]:
                typed.append(command[6])
            if command[4:7] == ["run-as", "com.termux", "true"]:
                return mock.Mock(returncode=0 if inspectable else 1, stdout="", stderr="")
            if command[4:8] == ["run-as", "com.termux", "test", "-f"]:
                return mock.Mock(returncode=0 if len(typed) > marker_after_attempts - 1 else 1, stdout="", stderr="")
            return mock.Mock(returncode=0, stdout="", stderr="")

        with mock.patch.object(hub, "run_command", side_effect=fake), mock.patch.object(hub.time, "sleep"):
            return hub.launch_hub_on_device("serial", "local.sh"), typed

    def test_launch_types_again_when_termux_dropped_the_input(self):
        result, typed = self.launch(marker_after_attempts=2)
        self.assertIn("Success", result)
        self.assertEqual(len(typed), 2)

    def test_launch_reports_failure_after_all_attempts(self):
        result, typed = self.launch(marker_after_attempts=99)
        self.assertIn("did not start", result)
        self.assertEqual(len(typed), hub.LAUNCH_ATTEMPTS)

    def test_launch_on_store_termux_types_once_and_says_so(self):
        result, typed = self.launch(marker_after_attempts=99, inspectable=False)
        self.assertIn("not verifiable", result)
        self.assertEqual(len(typed), 1)

    def test_bootstrap_wait_polls_until_ready(self):
        results = [mock.Mock(returncode=1, stdout="", stderr=""), mock.Mock(returncode=0, stdout="", stderr="")]
        with mock.patch.object(hub, "run_command", side_effect=results) as run, mock.patch.object(hub.time, "sleep"):
            self.assertTrue(hub.wait_for_termux_bootstrap("serial"))
        self.assertEqual(run.call_count, 2)


if __name__ == "__main__":
    unittest.main()
