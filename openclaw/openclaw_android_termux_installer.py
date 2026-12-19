#!/usr/bin/env python3
"""
OpenClaw Android Termux Installer for Cellhasher.

Uses direct execution inside Termux via `run-as com.termux`, provisions an
Ubuntu `proot-distro` environment, installs Node.js 24 there, applies the
Android network-interface workaround from Ali Solanki's guide, and launches the
OpenClaw onboarding flow inside Ubuntu.
"""

import hashlib
import json
import os
import re
import shlex
import ssl
import sys
import tempfile
import subprocess
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ADB = os.environ.get("adb_path", "adb")
DEVICES = [device for device in os.environ.get("devices", "").split() if device]

SCRIPT_META = {
    "id": "openclaw-android-termux-installer-v4",
    "name": "OpenClaw Android Termux Installer",
    "description": "Installs Termux if needed, provisions Ubuntu via proot-distro, installs Node.js 24, and installs OpenClaw in Ubuntu.",
    "category": "AI",
    "type": "python",
    "version": "4.0.0",
    "author": "Codex",
    "difficulty": "Advanced",
    "estimatedTime": "8-15 min",
    "tags": ["openclaw", "termux", "android", "cellhasher", "ssh", "tmux"],
    "effects": {
        "power": {"reboot": False, "shutdown": False},
        "security": {"modifiesLockScreen": False},
    },
    "estimatedDurationSec": 900,
    "downloads": 0,
    "rating": 5.0,
    "lastUpdated": "2026-03-27",
}

TERMUX_RELEASES_API = "https://api.github.com/repos/termux/termux-app/releases/latest"
USER_AGENT = "Cellhasher-OpenClaw-Installer/4.0"
LAUNCH_ATTEMPTS = 3
TERMUX_PACKAGE = "com.termux"
TERMUX_HOME = "/data/user/0/com.termux/files/home"
TERMUX_PREFIX = "/data/user/0/com.termux/files/usr"
STATUS_PATH = f"{TERMUX_HOME}/server/logs/openclaw-install.status"

TERMUX_SETUP_SCRIPT = r'''#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail

export HOME=/data/user/0/com.termux/files/home
export PREFIX=/data/user/0/com.termux/files/usr
export PATH="$PREFIX/bin:/system/bin"
UBUNTU_LOGIN=("$PREFIX/bin/proot-distro" login ubuntu --shared-tmp -- env -i HOME=/root USER=root LOGNAME=root PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin /bin/bash -lc)

LOG_DIR="$HOME/server/logs"
LOG_FILE="$LOG_DIR/openclaw-install.log"
STATUS_FILE="$LOG_DIR/openclaw-install.status"
mkdir -p "$HOME/server/bin" "$HOME/server/core" "$HOME/server/logs" "$HOME/server/models" "$HOME/server/scripts" "$HOME/server/temp"
: > "$LOG_FILE"
echo "running" > "$STATUS_FILE"
cleanup() {
  code=$?
  if [ "$code" -ne 0 ] && [ "$(cat "$STATUS_FILE" 2>/dev/null)" = "running" ]; then
    echo "failed:unexpected installer exit" > "$STATUS_FILE"
  fi
}
trap cleanup EXIT

log() {
  printf '%s %s\n' "$(date '+%F %T')" "$1" | tee -a "$LOG_FILE"
}

fail() {
  log "[ERROR] $1"
  echo "failed:$1" > "$STATUS_FILE"
  exit "${2:-1}"
}

log "[INFO] Starting OpenClaw Termux setup"
log "[INFO] Updating Termux packages"
pkg update 2>&1 | tee -a "$LOG_FILE"
pkg upgrade -y 2>&1 | tee -a "$LOG_FILE"
pkg install -y proot-distro python termux-tools 2>&1 | tee -a "$LOG_FILE"

for cmd in proot-distro python termux-wake-lock; do
  if command -v "$cmd" >/dev/null 2>&1; then
    log "[OK] Found $cmd"
  else
    fail "Missing required command: $cmd" 10
  fi
done

echo 'print("Server laeuft")' > "$HOME/server/scripts/test.py"
echo "server start" >> "$HOME/server/logs/system.log"

termux-wake-lock 2>&1 | tee -a "$LOG_FILE" || true

# Ask proot-distro itself instead of testing a rootfs path: proot-distro 5 keeps containers in a
# different directory than 4.x, and a stale path check reinstalls over an existing container.
ubuntu_installed() {
  "$PREFIX/bin/proot-distro" login ubuntu -- /bin/true >/dev/null 2>&1
}

if ! ubuntu_installed; then
  log "[INFO] Installing Ubuntu in proot-distro"
  if ! proot-distro install ubuntu 2>&1 | tee -a "$LOG_FILE"; then
    fail "proot-distro could not install Ubuntu" 21
  fi
  ubuntu_installed || fail "Ubuntu was installed but does not start" 21
else
  log "[INFO] Ubuntu proot-distro already present"
fi

ubuntu_has_openclaw() {
  local openclaw_path
  openclaw_path="$(
    "${UBUNTU_LOGIN[@]}" 'command -v openclaw || true' 2>/dev/null | tr -d '\r' | tail -n 1
  )"
  [ -n "$openclaw_path" ] || return 1
  case "$openclaw_path" in
    /usr/*|/bin/*) return 0 ;;
    *) return 1 ;;
  esac
}

cat > "$HOME/server/bin/openclaw_ubuntu.sh" <<'EOF'
#!/data/data/com.termux/files/usr/bin/bash
export HOME=/data/user/0/com.termux/files/home
export PREFIX=/data/user/0/com.termux/files/usr
export PATH="$PREFIX/bin:/system/bin"
exec "$PREFIX/bin/proot-distro" login ubuntu --shared-tmp -- env -i HOME=/root USER=root LOGNAME=root PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin /bin/bash -lc '
  export NODE_OPTIONS="-r /root/hijack.js ${NODE_OPTIONS:-}"
  cd /root
  openclaw "$@"
  printf "\nOpenClaw exited. You are still in Ubuntu.\n\n"
  exec /bin/bash -il
' bash "$@"
EOF
chmod 755 "$HOME/server/bin/openclaw_ubuntu.sh"

cat > "$PREFIX/bin/claw" <<'EOF'
#!/data/data/com.termux/files/usr/bin/bash
exec /data/user/0/com.termux/files/home/server/bin/openclaw_ubuntu.sh "$@"
EOF
chmod 755 "$PREFIX/bin/claw"

cat > "$HOME/server/bin/enter_ubuntu.sh" <<'EOF'
#!/data/data/com.termux/files/usr/bin/bash
export HOME=/data/user/0/com.termux/files/home
export PREFIX=/data/user/0/com.termux/files/usr
export PATH="$PREFIX/bin:/system/bin"
exec "$PREFIX/bin/proot-distro" login ubuntu --shared-tmp -- env -i HOME=/root USER=root LOGNAME=root PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin /bin/bash -il
EOF
chmod 755 "$HOME/server/bin/enter_ubuntu.sh"

cat > "$HOME/server/bin/start_openclaw.sh" <<'EOF'
#!/data/data/com.termux/files/usr/bin/bash
export HOME=/data/user/0/com.termux/files/home
export PREFIX=/data/user/0/com.termux/files/usr
export PATH="$PREFIX/bin:/system/bin"
exec "$PREFIX/bin/proot-distro" login ubuntu --shared-tmp -- env -i HOME=/root USER=root LOGNAME=root PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin /bin/bash -lc '
  export NODE_OPTIONS="-r /root/hijack.js ${NODE_OPTIONS:-}"
  cd /root
  openclaw gateway --verbose
  printf "\nGateway exited. You are still in Ubuntu.\n\n"
  exec /bin/bash -il
'
EOF
chmod 755 "$HOME/server/bin/start_openclaw.sh"

if ubuntu_has_openclaw; then
  log "[INFO] Ubuntu and Ubuntu-installed OpenClaw already present"
  echo "success" > "$STATUS_FILE"
  log "[INFO] Launching OpenClaw inside Ubuntu"
  exec "$PREFIX/bin/proot-distro" login ubuntu --shared-tmp -- env -i HOME=/root USER=root LOGNAME=root PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin /bin/bash -lc '
    export NODE_OPTIONS="-r /root/hijack.js ${NODE_OPTIONS:-}"
    cd /root
    openclaw
    printf "\nOpenClaw exited. You are still in Ubuntu.\n\n"
    exec /bin/bash -il
  '
fi

# Ubuntu resolves names through its own /etc/resolv.conf, not Android's resolver. Ubuntu images
# often ship it as a link to systemd-resolved's stub (127.0.0.53), which nothing serves in proot,
# and then every apt download fails with "Temporary failure resolving".
ubuntu_dns_ok() {
  "${UBUNTU_LOGIN[@]}" 'getent hosts archive.ubuntu.com >/dev/null 2>&1'
}
if ! ubuntu_dns_ok; then
  log "[WARN] Ubuntu cannot resolve archive.ubuntu.com; its resolver configuration was:"
  "${UBUNTU_LOGIN[@]}" 'ls -l /etc/resolv.conf; cat /etc/resolv.conf' 2>&1 | tee -a "$LOG_FILE" || true
  log "[INFO] Writing public name servers to Ubuntu's /etc/resolv.conf"
  "${UBUNTU_LOGIN[@]}" 'rm -f /etc/resolv.conf && printf "nameserver %s\n" 1.1.1.1 8.8.8.8 9.9.9.9 > /etc/resolv.conf' 2>&1 | tee -a "$LOG_FILE" || true
  ubuntu_dns_ok || fail "Ubuntu cannot resolve host names (tried 1.1.1.1, 8.8.8.8, 9.9.9.9)" 24
  log "[OK] Ubuntu resolves host names"
fi

log "[INFO] Configuring Ubuntu environment and installing OpenClaw"
# proot-distro itself must run with Termux's PATH (it looks up `proot` there); only the shell
# inside Ubuntu gets the clean Ubuntu environment. Inside `if`, so a failed apt or npm step is
# reported as such instead of ending the script at the pipe ("unexpected installer exit").
if ! "$PREFIX/bin/proot-distro" login ubuntu --shared-tmp -- \
  env -i HOME=/root USER=root LOGNAME=root PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
  /bin/bash <<'EOF' 2>&1 | tee -a "$LOG_FILE"; then
set -euo pipefail
export HOME=/root
export USER=root
export LOGNAME=root
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
export DEBIAN_FRONTEND=noninteractive

apt update
apt upgrade -y
apt install -y curl git build-essential ca-certificates

# OpenClaw's preinstall check requires Node >=24.16.0 <25 or >=26.1.0 (openclaw@2026.12.x).
node_ok() {
  node -e 'const [a, b] = process.versions.node.split(".").map(Number); process.exit((a === 24 && b >= 16) || (a === 26 && b >= 1) || a > 26 ? 0 : 1)' 2>/dev/null
}
if ! command -v node >/dev/null 2>&1 || ! node_ok; then
  curl -fsSL https://deb.nodesource.com/setup_24.x | bash -
  apt install -y nodejs
fi
if ! node_ok; then
  echo "OpenClaw needs Node.js >=24.16 (<25) or >=26.1; found $(node -v 2>&1)" >&2
  exit 26
fi

npm install -g openclaw@latest

cat > /root/hijack.js <<'EOJS'
const os = require('os');
os.networkInterfaces = () => ({});
EOJS

if ! grep -Fq 'export NODE_OPTIONS="-r /root/hijack.js ${NODE_OPTIONS:-}"' /root/.bashrc 2>/dev/null; then
  printf '\nexport NODE_OPTIONS="-r /root/hijack.js ${NODE_OPTIONS:-}"\n' >> /root/.bashrc
fi
EOF
  fail "Ubuntu package setup failed (apt, Node.js or npm); see $LOG_FILE" 25
fi

if ! "${UBUNTU_LOGIN[@]}" 'test -f /root/hijack.js'; then
  fail "Ubuntu setup verification failed" 22
fi
if ! ubuntu_has_openclaw; then
  fail "OpenClaw was not installed inside Ubuntu" 23
fi

python "$HOME/server/scripts/test.py" 2>&1 | tee -a "$LOG_FILE"
log "[OK] OpenClaw files installed"
log "[OK] Ubuntu helper written to $HOME/server/bin/openclaw_ubuntu.sh"
log "[OK] Claw launcher written to $PREFIX/bin/claw"
log "[OK] Ubuntu shell helper written to $HOME/server/bin/enter_ubuntu.sh"
log "[INFO] You can now run: claw"
log "[INFO] Launching OpenClaw onboarding inside Ubuntu"
echo "success" > "$STATUS_FILE"
exec "$PREFIX/bin/proot-distro" login ubuntu --shared-tmp -- env -i HOME=/root USER=root LOGNAME=root PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin /bin/bash -lc '
  export NODE_OPTIONS="-r /root/hijack.js ${NODE_OPTIONS:-}"
  cd /root
  openclaw onboard
  printf "\nOpenClaw onboarding finished. You are now in Ubuntu.\nUse: claw\nOr inside Ubuntu use: openclaw gateway --verbose\n\n"
  exec /bin/bash -il
'
'''


def run_subprocess(cmd, **kwargs):
    merged = {"capture_output": True, "text": True}
    merged.update(kwargs)
    print(f"[HOST] Running: {format_command(cmd)}")
    try:
        result = subprocess.run(cmd, **merged)
    except subprocess.TimeoutExpired as exc:
        # Report a hung adb call like a failed one so polling loops keep going.
        result = subprocess.CompletedProcess(cmd, 124, stdout="", stderr=f"timed out after {exc.timeout} s")
    log_completed_process(result)
    return result


def format_command(cmd):
    parts = []
    for item in cmd:
        text = str(item)
        if sys.platform == "win32":
            parts.append(subprocess.list2cmdline([text]))
        else:
            parts.append(shlex.quote(text))
    return " ".join(parts)


def log_completed_process(result):
    if result.stdout:
        for line in result.stdout.strip().splitlines():
            print(f"[HOST][stdout] {line}")
    if result.stderr:
        for line in result.stderr.strip().splitlines():
            print(f"[HOST][stderr] {line}")
    print(f"[HOST] Exit code: {result.returncode}")


def adb_shell(device_id, *args, timeout=120):
    return run_subprocess([ADB, "-s", device_id, "shell", *args], timeout=timeout)


def get_device_model(device_id):
    result = adb_shell(device_id, "getprop", "ro.product.model", timeout=20)
    return (result.stdout or "").strip() or "Unknown"


def is_termux_installed(device_id):
    result = adb_shell(device_id, "pm", "list", "packages", TERMUX_PACKAGE, timeout=20)
    # Exact match: an add-on such as com.termux.boot alone is not Termux.
    return f"package:{TERMUX_PACKAGE}" in (result.stdout or "").split()


def create_ssl_context():
    """Return a certificate-verifying context; add certifi's CA bundle when available."""
    context = ssl.create_default_context()
    try:
        import certifi  # optional: embedded Python builds often lack system CAs
    except ImportError:
        return context
    context.load_verify_locations(certifi.where())
    return context


def published_sha256(release_data, asset):
    """Return the asset's SHA-256 from GitHub's digest field or the release checksum file."""
    digest = asset.get("digest") or ""
    if re.fullmatch(r"sha256:[0-9a-fA-F]{64}", digest):
        return digest[7:].lower()
    for candidate in release_data.get("assets", []):
        name = candidate.get("name", "").lower()
        url = candidate.get("browser_download_url", "")
        if "sha256" not in name or name.endswith(".apk") or not url.startswith("https://github.com/termux/"):
            continue
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=30, context=create_ssl_context()) as response:
            text = response.read(1024 * 1024).decode("utf-8", "replace")
        for line in text.splitlines():
            parts = line.split()
            if (len(parts) == 2 and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0])
                    and parts[1].lstrip("*").split("/")[-1] == asset["name"]):
                return parts[0].lower()
    return None


def fetch_termux_apk():
    """Return URL, name and published SHA-256 of the latest universal Termux APK."""
    request = urllib.request.Request(TERMUX_RELEASES_API, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=30, context=create_ssl_context()) as response:
        release_data = json.loads(response.read().decode("utf-8"))
    for asset in release_data.get("assets", []):
        name = asset.get("name", "")
        if not name.endswith("universal.apk") or "apt-android-5" in name:
            continue
        url = asset["browser_download_url"]
        if not url.startswith("https://github.com/termux/termux-app/releases/download/"):
            raise RuntimeError(f"Unexpected Termux APK source: {url}")
        expected = published_sha256(release_data, asset)
        if not expected:
            raise RuntimeError("Termux release publishes no SHA-256 for the APK; install Termux manually")
        return url, name, expected
    raise RuntimeError("No universal Termux APK found in latest release")


def download_file(url, path, expected_sha256):
    """Download and verify the SHA-256 before anything is installed."""
    print(f"[*] Downloading: {url}")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    digest = hashlib.sha256()
    with urllib.request.urlopen(request, timeout=180, context=create_ssl_context()) as response, open(path, "wb") as handle:
        while True:
            chunk = response.read(1024 * 64)
            if not chunk:
                break
            handle.write(chunk)
            digest.update(chunk)
    if digest.hexdigest() != expected_sha256:
        os.remove(path)
        raise RuntimeError(f"SHA-256 mismatch for {os.path.basename(path)}; download discarded")


def install_termux_apk(device_id, apk_path):
    result = run_subprocess([ADB, "-s", device_id, "install", "-r", apk_path], timeout=180)
    combined = (result.stdout or "") + (result.stderr or "")
    return result.returncode == 0 or "Success" in combined, combined.strip()


def ensure_termux_permissions(device_id):
    for permission in [
        "android.permission.READ_EXTERNAL_STORAGE",
        "android.permission.WRITE_EXTERNAL_STORAGE",
        "android.permission.WAKE_LOCK",
        "android.permission.FOREGROUND_SERVICE",
        "android.permission.POST_NOTIFICATIONS",
    ]:
        result = adb_shell(device_id, "pm", "grant", TERMUX_PACKAGE, permission, timeout=15)
        if result.returncode != 0:
            print(f"[WARN] Could not grant {permission}; continuing")
    adb_shell(device_id, "settings", "put", "global", "stay_on_while_plugged_in", "3", timeout=15)


def push_file(device_id, local_path, remote_path):
    result = run_subprocess([ADB, "-s", device_id, "push", local_path, remote_path], timeout=180)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip() or f"adb push failed: {local_path}")


def write_temp_script(contents):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", delete=False, suffix=".sh") as handle:
        handle.write(contents)
        return handle.name


def wait_for_termux_bootstrap(device_id, timeout_sec=300, poll_sec=5):
    """Wait until Termux finished its first-run bootstrap, so typed input is not lost."""
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        result = adb_shell(device_id, "run-as", TERMUX_PACKAGE, "test", "-x", f"{TERMUX_PREFIX}/bin/bash", timeout=15)
        if result.returncode == 0:
            return True
        output = f"{result.stdout or ''}{result.stderr or ''}".lower()
        if "not debuggable" in output or "unknown package" in output:
            # Non-debug (F-Droid/Play) builds cannot be inspected; give the bootstrap time instead.
            print(f"[{device_id}] [WARN] Cannot inspect Termux (not a debug build); waiting 30 s for its bootstrap")
            time.sleep(30)
            return False
        time.sleep(poll_sec)
    print(f"[{device_id}] [WARN] Termux bootstrap not detected after {timeout_sec} s; continuing")
    return False


def termux_inspectable(device_id):
    """True for the GitHub (debug) build of Termux, whose files run-as can read."""
    return adb_shell(device_id, "run-as", TERMUX_PACKAGE, "true", timeout=20).returncode == 0


def type_command(device_id, command_text):
    # Clear whatever a busy or half-ready Termux left on the prompt line, then type.
    adb_shell(device_id, "input", "keyevent", "123", *(["67"] * 80), timeout=30)
    adb_shell(device_id, "input", "text", command_text, timeout=30)
    time.sleep(0.5)
    adb_shell(device_id, "input", "keyevent", "66", timeout=30)


def open_termux_and_run(device_id, command_text):
    """Type the command into Termux. Returns "started", "unverifiable" or "lost"."""
    print(f"[{device_id}] Opening Termux on the phone for visible execution")
    adb_shell(device_id, "am", "force-stop", TERMUX_PACKAGE, timeout=15)
    adb_shell(device_id, "am", "start", "-n", "com.termux/com.termux.app.TermuxActivity", timeout=30)
    wait_for_termux_bootstrap(device_id)
    time.sleep(5)
    if not termux_inspectable(device_id):
        # Store builds of Termux cannot be checked from ADB: one attempt, the user sees the result.
        type_command(device_id, command_text)
        return "unverifiable"
    # Termux is stopped and restarted above, so an old status file cannot be rewritten by an old run.
    reset_termux_run_state(device_id)
    # A phone under load can drop typed input, so check the setup script really started.
    for attempt in range(1, LAUNCH_ATTEMPTS + 1):
        type_command(device_id, command_text)
        for _ in range(10):
            time.sleep(3)
            if adb_shell(device_id, "run-as", TERMUX_PACKAGE, "test", "-f", STATUS_PATH, timeout=20).returncode == 0:
                return "started"
        print(f"[{device_id}] The setup did not start (attempt {attempt}/{LAUNCH_ATTEMPTS}); typing the command again")
    return "lost"


def read_termux_file(device_id, path, timeout=15):
    return adb_shell(device_id, "run-as", TERMUX_PACKAGE, "cat", path, timeout=timeout)


def reset_termux_run_state(device_id):
    for path in [
        STATUS_PATH,
        f"{TERMUX_HOME}/server/logs/openclaw-install.log",
    ]:
        adb_shell(device_id, "run-as", TERMUX_PACKAGE, "rm", "-f", path, timeout=15)


def wait_for_status(device_id, timeout_sec=2400, poll_sec=10):
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        result = read_termux_file(device_id, STATUS_PATH, timeout=15)
        status = (result.stdout or "").strip()
        if status == "success":
            return "success"
        if status.startswith("failed:"):
            return status
        time.sleep(poll_sec)
    return "timeout"


def process_device(device_id, apk_path, setup_script):
    print(f"[{device_id}] Model: {get_device_model(device_id)}")
    print(f"[{device_id}] OpenClaw itself will only be started inside the phone's Termux session")

    if not is_termux_installed(device_id):
        ok, output = install_termux_apk(device_id, apk_path)
        if not ok:
            return f"[{device_id}] FAILED - Termux install failed: {output}"
    else:
        print(f"[{device_id}] Termux already installed")

    ensure_termux_permissions(device_id)

    push_file(device_id, setup_script, "/data/local/tmp/openclaw-termux-setup.sh")
    adb_shell(device_id, "chmod", "755", "/data/local/tmp/openclaw-termux-setup.sh", timeout=15)
    launch = open_termux_and_run(device_id, "bash%s/data/local/tmp/openclaw-termux-setup.sh")
    if launch == "unverifiable":
        return f"[{device_id}] UNVERIFIED - Typed the setup command into Termux; this Termux build cannot be checked from the PC, follow it on the phone"
    if launch == "lost":
        return f"[{device_id}] FAILED - Setup did not start in Termux; open Termux and run: bash /data/local/tmp/openclaw-termux-setup.sh"
    print(f"[{device_id}] Waiting for Termux setup status")
    status = wait_for_status(device_id)
    if status == "success":
        return f"[{device_id}] OK - Ubuntu and OpenClaw were installed inside Termux"
    if status == "timeout":
        return f"[{device_id}] INCOMPLETE - Setup is still running on the phone; check ~/server/logs/openclaw-install.log"
    return f"[{device_id}] FAILED - {status.removeprefix('failed:')}"


def main():
    print("=" * 68)
    print(" OpenClaw Android Termux Installer for Cellhasher")
    print("=" * 68)
    print("Validated pieces on a real Android 13 Samsung device:")
    print(" - visible Termux package install on the phone")
    print(" - Ubuntu provisioning with proot-distro")
    print(" - Node.js 24 and OpenClaw install inside Ubuntu")
    print()

    if not DEVICES:
        print("[ERROR] No devices found in environment variable 'devices'")
        return

    print("Manual prerequisites:")
    print("  1. USB debugging enabled and authorized")
    print("  2. Phone on stable power")
    print("  3. Phone has working Wi-Fi or mobile data")
    print()

    try:
        apk_url, apk_name, apk_sha256 = fetch_termux_apk()
        apk_path = os.path.join(tempfile.gettempdir(), apk_name)
        print(f"[*] Downloading Termux APK: {apk_name}")
        download_file(apk_url, apk_path, apk_sha256)

    except Exception as exc:
        print(f"[ERROR] Host-side dependency preparation failed: {exc}")
        raise SystemExit(1) from exc
    setup_script = write_temp_script(TERMUX_SETUP_SCRIPT)

    print(f"[*] Devices selected: {len(DEVICES)}")
    for idx, device_id in enumerate(DEVICES, 1):
        print(f"  {idx}. {device_id}")
    print()

    results = []
    with ThreadPoolExecutor(max_workers=max(1, min(len(DEVICES), 4))) as pool:
        future_map = {
            pool.submit(process_device, device_id, apk_path, setup_script): device_id
            for device_id in DEVICES
        }
        for future in as_completed(future_map):
            device_id = future_map[future]
            try:
                result = future.result()
            except Exception as exc:
                result = f"[{device_id}] FAILED - {exc}"
            results.append(result)
            print(result)

    for path in (apk_path, setup_script):
        try:
            if os.path.exists(path):
                os.unlink(path)
        except OSError:
            pass

    print()
    print("=" * 68)
    print(" Summary")
    print("=" * 68)
    for line in results:
        print(line)
    print()
    print("If install succeeds, complete the visible `openclaw onboard` flow in Ubuntu.")
    print("The terminal will remain inside Ubuntu afterward for manual OpenClaw use.")
    print("You can then use `claw` to enter Ubuntu and run OpenClaw.")
    print("Or later run `~/server/bin/enter_ubuntu.sh` to enter Ubuntu directly.")


if __name__ == "__main__":
    main()
