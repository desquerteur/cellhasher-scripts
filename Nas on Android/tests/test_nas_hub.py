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
import time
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
        self.addCleanup(self._remove_tmp)
        body = hub.TERMUX_HUB_SCRIPT.rstrip()
        self.assertTrue(body.endswith("\nmain_menu"))
        (Path(self.tmp.name) / "home").mkdir()
        (Path(self.tmp.name) / "lib.sh").write_text(body[: -len("main_menu")], encoding="utf-8", newline="\n")

    def _remove_tmp(self):
        # On Windows a killed MSYS process can hold its inherited handles for up to a second
        # after kill returns (its own `sleep 1` child exits only then), so removing the temp
        # dir right away fails with WinError 32 (seen 2026-12-19 and 2026-12-20). Retry briefly;
        # a handle still open after 10 s is a real leak and fails the test.
        for _ in range(50):
            try:
                self.tmp.cleanup()
                return
            except PermissionError:
                time.sleep(0.2)
        self.tmp.cleanup()

    def run_hub(self, code, stdin=""):
        script = 'export HOME="$PWD/home"\n. ./lib.sh\n' + STUBS + code
        root = Path(self.tmp.name)
        (root / "test.sh").write_text(script, encoding="utf-8", newline="\n")
        # Output goes to a file, not a pipe: a fake server left running would keep a pipe
        # open and block the timeout forever (seen on Windows, 2026-12-18).
        out_path = root / "out.txt"
        timed_out, leftovers = False, []
        try:
            with open(out_path, "wb") as out:
                trace = ["-x"] if os.environ.get("NAS_TEST_TRACE") else []
                subprocess.run([BASH, *trace, "./test.sh"], cwd=root, input=stdin.encode(),  # bytes: no CRLF on Windows
                               stdout=out, stderr=subprocess.STDOUT, timeout=120)
        except subprocess.TimeoutExpired:
            timed_out = True
        finally:
            pids = root / "home" / "fake-pids"
            if pids.exists():
                leftovers = subprocess.run([BASH, "-c", 'for p in $(cat home/fake-pids); do c=$(tr "\\0" " " < /proc/$p/cmdline 2>/dev/null); '
                                            'kill "$p" 2>/dev/null && echo "$p:${c##*/}"; done'],
                                           cwd=root, capture_output=True, text=True, timeout=30).stdout.splitlines()
                pids.unlink()
        text = out_path.read_bytes().decode("utf-8", "replace").replace("\r\n", "\n")
        if os.environ.get("NAS_TEST_DUMP"):  # debug aid: keep the whole output of the last run
            Path(os.environ["NAS_TEST_DUMP"]).write_text(text, encoding="utf-8")
        self.assertFalse(timed_out, "test script timed out; output:\n" + text[-3000:])
        self.assertEqual(leftovers, [], "fake webdav processes were left running; output:\n" + text[-3000:])
        return text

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
''')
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

    # A running webdav 5 NAS with the user's own password, and a fake 6.0.0 to update to.
    # LIVE and TRIAL are what the installed and the trial server answer without a login.
    UPDATE = LEGACY + r'''
mv "$DUFS_BIN" "$HOME/v6"
printf '%s\n' '[ "$1" = -c ] || exit 0' 'echo $$ >> "$HOME/fake-pids"; while :; do sleep 1; done' >> "$HOME/v6"
printf '#!/bin/sh\n[ "$1" = version ] && { echo 5.18.1; exit; }\necho $$ >> "$HOME/fake-pids"; while :; do sleep 1; done\n' > "$DUFS_BIN"; chmod 755 "$DUFS_BIN"
printf 'address: 0.0.0.0\nport: 8080\ndirectory: %s\n' "$NAS_ROOT" > "$HOME/c"; cat "$DUFS_CONFIG" >> "$HOME/c"; mv "$HOME/c" "$DUFS_CONFIG"
DUFS_VERSION=5.18.1; save_runtime; mkdir -p "$NAS_ROOT"; echo keep > "$NAS_ROOT/file"
ensure_base_packages() { :; }; ensure_termux_storage_access() { :; }
install_dufs() { cp "$HOME/v6" "$DUFS_BIN"; DUFS_VERSION="$WEBDAV_VERSION"; }
LIVE=401; TRIAL=401
login_probe() { case "$1" in *:8080/) printf "$LIVE" ;; *) [ -f "$UPDATE_DIR/trial.pid" ] && printf "$TRIAL" || printf 000 ;; esac; }
update() { install_or_reinstall_nas <<< y; echo "update-rc=$?"; }
report() {
    load_runtime; echo "bin=$(installed_webdav_version) saved=$DUFS_VERSION file=$(cat "$NAS_ROOT/file")"
    nas_is_running && echo "nas=up" || echo "nas=down"
    [ -d "$UPDATE_DIR" ] && echo LEFTOVER; grep -rl mine-own-pw "$BASE_DIR" | sed 's/^/PLAIN /'
    stop_nas >/dev/null
}
start_nas; V5_PID=$(cat "$DUFS_PID_FILE")
'''

    def assert_old_nas(self, out, running=True):
        self.assertIn("bin=5.18.1 saved=5.18.1 file=keep", out)
        self.assertIn("nas=up" if running else "nas=down", out)
        self.assertNotIn("LEFTOVER", out)
        self.assertIn("PLAIN", out)  # the old version needs its old config

    def test_update_migrates_a_running_webdav5(self):
        out = self.run_hub(self.UPDATE + '''update
load_runtime; [ "$ADMIN_HASH" = "$(hash_password mine-own-pw)" ] && echo LOGIN-KEPT; report''')
        self.assertIn("old webdav version", out)
        self.assertIn("update-rc=0", out)
        self.assertIn("LOGIN-KEPT", out)
        self.assertIn("bin=6.0.0 saved=6.0.0 file=keep", out)
        self.assertIn("nas=up", out)
        self.assertNotIn("PLAIN", out)
        self.assertNotIn("LEFTOVER", out)

    # The state hub version 9f5b7fd (March 2026, likely still on farm phones) leaves behind:
    # its exact runtime.env and webdav.yaml (generated with that version's save_runtime and
    # write_dufs_config), the default passwords, and the webdav 5.x that was "latest" then.
    # SAVED is what it wrote as DUFS_VERSION ("latest" when the GitHub API call failed).
    @staticmethod
    def march_install(saved="5.11.3", admin="admin123"):
        return r'''
mv "$DUFS_BIN" "$HOME/v6"
printf '%s\n' '[ "$1" = -c ] || exit 0' 'echo $$ >> "$HOME/fake-pids"; while :; do sleep 1; done' >> "$HOME/v6"
printf '#!/bin/sh\n[ "$1" = version ] && { echo 5.11.3; exit; }\necho $$ >> "$HOME/fake-pids"; while :; do sleep 1; done\n' > "$DUFS_BIN"; chmod 755 "$DUFS_BIN"
R="$DATA_DIR/storage"
cat > "$RUNTIME_ENV" <<EOF
NAS_PORT='8080'
NAS_BIND='0.0.0.0'
NAS_ROOT='$R'
EXTERNAL_MODE='none'
EXTERNAL_PATH=''
RCLONE_REMOTE=''
TUNNEL_PROVIDER='cloudflared'
TUNNEL_HOST=''
TUNNEL_LOCAL_HOST='127.0.0.1'
TUNNEL_SUBDOMAIN=''
TUNNEL_URL=''
LAST_LAN_IP=''
DUFS_VERSION='@SAVED@'
LAST_INSTALL_AT=''
ADMIN_USER='admin'
ADMIN_PASS='@ADMIN@'
UPLOADER_USER='uploader'
UPLOADER_PASS='upload123'
VIEWER_USER='viewer'
VIEWER_PASS='viewer123'
EOF
cat > "$DUFS_CONFIG" <<EOF
address: 0.0.0.0
port: 8080
directory: $R
permissions: R
log:
  format: console
  colors: false
  outputs:
    - stderr
users:
  - username: admin
    password: @ADMIN@
    permissions: CRUD
  - username: uploader
    password: upload123
    directory: $R
    permissions: none
    rules:
      - path: /shared/public/
        permissions: R
      - path: /shared/upload/
        permissions: CRUD
      - path: /users/uploader/
        permissions: CRUD
  - username: viewer
    password: viewer123
    directory: $R
    permissions: none
    rules:
      - path: /shared/public/
        permissions: R
      - path: /users/viewer/
        permissions: R
EOF
mkdir -p "$R/shared/public"; echo keep > "$R/shared/public/photo.txt"
ensure_base_packages() { :; }; ensure_termux_storage_access() { :; }
install_dufs() { cp "$HOME/v6" "$DUFS_BIN"; DUFS_VERSION="$WEBDAV_VERSION"; }
login_probe() { case "$1" in *:8080/) printf 401 ;; *) [ -f "$UPDATE_DIR/trial.pid" ] && printf 401 || printf 000 ;; esac; }
march_report() {
    load_runtime; echo "bin=$(installed_webdav_version) saved=$DUFS_VERSION file=$(cat "$NAS_ROOT/shared/public/photo.txt")"
    nas_is_running && echo "nas=up" || echo "nas=down"
    [ -d "$UPDATE_DIR" ] && echo LEFTOVER
    grep -rlE 'admin123|upload123|viewer123|my-farm-pw' "$BASE_DIR" | sed 's/^/PLAIN /'
    grep -c "username:" "$DUFS_CONFIG" | sed 's/^/users=/'
    stop_nas >/dev/null
}
'''.replace("@SAVED@", saved).replace("@ADMIN@", admin)

    def test_march_2026_install_starts_as_is_before_the_update(self):
        for saved in ("5.11.3", "latest"):
            out = self.run_hub(self.march_install(saved) + 'start_nas; echo "start-rc=$?"; nas_is_running && echo UP; stop_nas >/dev/null')
            self.assertIn("old webdav version", out, saved)
            self.assertIn("start-rc=0", out, saved)
            self.assertIn("UP", out, saved)

    def test_march_2026_install_with_default_passwords_is_migrated(self):
        for saved in ("5.11.3", "latest"):
            out = self.run_hub(self.march_install(saved) + 'start_nas >/dev/null; install_or_reinstall_nas <<< y; echo "update-rc=$?"; march_report')
            self.assertIn("update-rc=0", out, saved)
            self.assertIn("bin=6.0.0 saved=6.0.0 file=keep", out, saved)
            self.assertIn("nas=up", out, saved)
            self.assertIn("users=3", out, saved)
            for user in ("admin", "uploader", "viewer"):  # every default replaced and shown once
                self.assertIn(f"  {user} / ", out, saved)
            self.assertNotIn("PLAIN", out, saved)
            self.assertNotIn("LEFTOVER", out, saved)

    def test_march_2026_install_keeps_an_own_admin_password(self):
        out = self.run_hub(self.march_install(admin="my-farm-pw") + '''start_nas >/dev/null; install_or_reinstall_nas <<< y; echo "update-rc=$?"
load_runtime; [ "$ADMIN_HASH" = "$(hash_password my-farm-pw)" ] && echo LOGIN-KEPT; march_report''')
        self.assertIn("update-rc=0", out)
        self.assertIn("LOGIN-KEPT", out)
        self.assertNotIn("  admin / ", out)
        self.assertIn("  uploader / ", out)
        self.assertNotIn("PLAIN", out)

    def test_update_leaves_a_stopped_nas_stopped(self):
        out = self.run_hub(self.UPDATE + "stop_nas; update; report")
        self.assertIn("update-rc=0", out)
        self.assertIn("nas=down", out)
        self.assertIn("bin=6.0.0", out)

    def test_failed_download_or_trial_never_touches_the_running_nas(self):
        for fault in ("install_dufs() { return 1; }", "TRIAL=200", "TRIAL=000"):
            out = self.run_hub(self.UPDATE + fault + '''; update
[ "$(cat "$DUFS_PID_FILE")" = "$V5_PID" ] && echo SAME-PROCESS; report''')
            self.assertIn("update-rc=1", out, fault)
            self.assertIn("SAME-PROCESS", out, fault)
            self.assertNotIn("New passwords", out, fault)
            self.assert_old_nas(out)

    def test_new_version_without_login_is_rolled_back(self):
        out = self.run_hub(self.UPDATE + "LIVE=200; update; report")
        self.assertIn("update-rc=1", out)
        self.assertIn("could not take over", out)
        self.assertIn("previous NAS version", out)
        self.assert_old_nas(out)

    def test_interrupted_update_is_undone_or_finished_on_next_start(self):
        # Cut off before the swap, between the swapped files, and after the new NAS had started.
        for cut in ("set_update_phase() { exit 9; }",
                    'mv() { command mv "$@"; case "$*" in *new/webdav.yaml*) exit 9 ;; esac; }',
                    "wait_for_login() { [ -f \"$UPDATE_DIR/trial.pid\" ] && return 0; exit 9; }"):
            out = self.run_hub(self.UPDATE + f"( {cut}; update ); echo CUT; ( main_menu < /dev/null ); report")
            self.assertNotIn("update-rc", out, cut)
            self.assert_old_nas(out.split("CUT")[1])
        out = self.run_hub(self.UPDATE + "( finish_update() { exit 9; }; update ); echo CUT; ( main_menu < /dev/null ); report")
        done = out.split("CUT")[1]
        self.assertIn("bin=6.0.0", done)
        self.assertIn("nas=up", done)
        self.assertNotIn("PLAIN", done)
        self.assertNotIn("LEFTOVER", done)

    def test_interrupted_undo_is_repeated(self):
        out = self.run_hub(self.UPDATE + '''
( wait_for_login() { [ -f "$UPDATE_DIR/trial.pid" ] && return 0; exit 9; }; update )
( mv() { command mv "$@"; exit 9; }; recover_update ); echo CUT; ( main_menu < /dev/null ); report''')
        self.assert_old_nas(out.split("CUT")[1])

    def test_failed_first_install_leaves_nothing_half_installed(self):
        out = self.run_hub(self.UPDATE + '''stop_nas; rm -f "$DUFS_BIN" "$DUFS_CONFIG"; LIVE=000; update
[ -e "$DUFS_BIN" ] || [ -e "$DUFS_CONFIG" ] && echo HALF; nas_is_running && echo UP; stop_nas''')
        self.assertIn("update-rc=1", out)
        self.assertNotIn("HALF", out)
        self.assertNotIn("UP\n", out)

    def test_update_of_another_session_is_left_alone(self):
        out = self.run_hub(self.UPDATE + '''
bash -c 'while :; do sleep 1; done' </dev/null >/dev/null 2>&1 & other=$!
mkdir -p "$UPDATE_DIR"; echo "$other $(process_start "$other")" > "$UPDATE_DIR/owner"
update; [ -f "$UPDATE_DIR/owner" ] && echo UNTOUCHED; kill "$other"; wait "$other" 2>/dev/null; stop_nas''')
        self.assertIn("another Termux session", out)
        self.assertIn("update-rc=1", out)
        self.assertIn("UNTOUCHED", out)

    def test_tunnel_refuses_a_running_webdav5(self):
        out = self.run_hub(self.UPDATE + "ensure_cloudflared() { echo WOULD-PUBLISH; return 1; }; start_tunnel; stop_nas")
        self.assert_refused(out, "is not installed")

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

    # curl serves a fake archive per URL; sha256sum records which pinned hash was asked for.
    FALLBACK = r'''
uname() { echo x86_64; }
make_archive() { mkdir -p "$HOME/pkg-$1"; printf '#!/bin/sh\n%s\n' "$2" > "$HOME/pkg-$1/webdav"; chmod 755 "$HOME/pkg-$1/webdav"
                 tar -czf "$HOME/$1.tgz" -C "$HOME/pkg-$1" webdav; }
make_archive linux 'echo "error: \"$0\" has unexpected e_type: 2" >&2; exit 1'
make_archive android '[ "$1" = version ] && echo "WebDAV version: 6.0.0"'
curl_kind() { case "$1" in *desquerteur*) echo android ;; *) echo linux ;; esac; }
sha256sum() { read -r hash _; echo "SHA $hash" >> "$HOME/sha-asked"; }
'''

    def run_fallback(self, extra=""):
        return self.run_hub(self.FALLBACK + extra + '''
curl() { local url="" out=""; while [ "$#" -gt 0 ]; do case "$1" in -o) out="$2"; shift ;; https://*) url="$1" ;; esac; shift; done
         echo "GET $url"; cp "$HOME/$(curl_kind "$url").tgz" "$out"; }
DUFS_VERSION=""; install_dufs; echo "rc=$? saved=$DUFS_VERSION"; "$DUFS_BIN" version; cat "$HOME/sha-asked"''')

    def test_linker_refusal_switches_to_the_pinned_android_build(self):
        out = self.run_fallback()
        self.assertIn("GET https://github.com/hacdias/webdav/releases/download/v6.0.0/linux-amd64-webdav.tar.gz", out)
        self.assertIn("GET https://github.com/desquerteur/cellhasher-scripts/releases/download/"
                      "webdav-android-v6.0.0/android-amd64-webdav.tar.gz", out)
        self.assertIn("SHA ad2d01a60344e7089d0ecf8fb11cd69d69f3c0b740365007d8fa0023f2ed9cb9", out)
        self.assertIn("SHA d54de206b1c7000f3b20fad782055e796532adfe64e3b269d286876c30725c49", out)
        self.assertIn("refuses the standard webdav build", out)
        self.assertIn("rc=0 saved=6.0.0", out)
        self.assertIn("WebDAV version: 6.0.0", out)

    def test_other_run_failures_do_not_switch_builds(self):
        out = self.run_fallback("make_archive linux 'echo boom >&2; exit 159'")
        self.assertNotIn("desquerteur", out)
        self.assertIn("does not run on this device", out)
        self.assertIn("boom", out)
        self.assertIn("rc=1 saved=", out)

    def test_android_build_with_wrong_checksum_is_rejected(self):
        out = self.run_fallback('sha256sum() { read -r hash _; echo "SHA $hash" >> "$HOME/sha-asked"; case "$hash" in d54d*) return 1 ;; esac; }')
        self.assertIn("desquerteur", out)
        self.assertIn("does not match its SHA-256", out)
        self.assertIn("rc=1 saved=", out)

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
