#!/usr/bin/env python3
"""
Cellhasher Android NAS Hub
"""

import hashlib
import json
import os
import re
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed


if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
ADB = os.environ.get("adb_path", "adb")
devices = [device for device in os.environ.get("devices", "").split() if device]
USER_AGENT = "Cellhasher-Android-NAS-Hub/1.0"
TERMUX_RELEASES_API = "https://api.github.com/repos/termux/termux-app/releases/latest"

SCRIPT_META = {
    "id": "android-nas-hub-v1",
    "name": "Android NAS Hub",
    "description": "Interactive Android NAS management hub for Cellhasher. Installs and manages a small multi-user WebDAV NAS in Termux, supports tunnel access, and syncs with external datakeeper targets.",
    "category": "Storage",
    "type": "python",
    "version": "1.2.0",
    "author": "Cellhasher Team",
    "difficulty": "Advanced",
    "estimatedTime": "10-20 min",
    "tags": ["android", "nas", "termux", "webdav", "cloudflared", "rclone", "storage", "backup"],
    "effects": {
        "power": {"reboot": False, "shutdown": False},
        "security": {"modifiesLockScreen": False},
    },
    "estimatedDurationSec": 1200,
    "downloads": 0,
    "rating": 5.0,
    "lastUpdated": "2026-12-17",
}

TERMUX_HUB_SCRIPT = r"""#!/data/data/com.termux/files/usr/bin/bash
set +e

BASE_DIR="$HOME/cellhasher-nas"
BIN_DIR="$BASE_DIR/bin"
ETC_DIR="$BASE_DIR/etc"
DATA_DIR="$BASE_DIR/data"
LOG_DIR="$BASE_DIR/logs"
STATE_DIR="$BASE_DIR/state"
TMP_DIR="$BASE_DIR/tmp"
RUNTIME_ENV="$ETC_DIR/runtime.env"
DUFS_BIN="$BIN_DIR/webdav"
DUFS_CONFIG="$ETC_DIR/webdav.yaml"
DUFS_PID_FILE="$STATE_DIR/webdav.pid"
DUFS_LOG_FILE="$LOG_DIR/webdav.log"
INSTALL_LOG_FILE="$LOG_DIR/install.log"
SYNC_LOG_FILE="$LOG_DIR/sync.log"
TUNNEL_PID_FILE="$STATE_DIR/tunnel.pid"
TUNNEL_LOG_FILE="$LOG_DIR/tunnel.log"
TUNNEL_STATUS_FILE="$STATE_DIR/tunnel.status"
TUNNEL_TOOL_FILE="$STATE_DIR/tunnel.tool"
APPLIED_FILE="$STATE_DIR/webdav.applied"
UPDATE_DIR="$BASE_DIR/update"
# Pinned on purpose: webdav 6 changed its config format and broke "latest" installs.
WEBDAV_VERSION="6.0.0"

ensure_base_dirs() {
    mkdir -p "$BASE_DIR" "$BIN_DIR" "$ETC_DIR" "$DATA_DIR" "$LOG_DIR" "$STATE_DIR" "$TMP_DIR"
}

ensure_base_dirs
# Tells the PC-side launcher that the typed command really started the hub.
date +%s > "$STATE_DIR/hub.launched" 2>/dev/null

cecho() {
    local color="$1"
    shift
    printf '\033[%sm%s\033[0m\n' "$color" "$*"
}

line() {
    printf '%s\n' "------------------------------------------------------------"
}

pause() {
    printf '\nPress ENTER to continue...'
    read -r _ || true
}

clear_log_if_huge() {
    local file="$1"
    if [ -f "$file" ]; then
        local size
        size=$(wc -c < "$file" 2>/dev/null || printf '0')
        if [ "${size:-0}" -gt 1048576 ]; then
            tail -n 400 "$file" > "$file.tmp" 2>/dev/null && mv "$file.tmp" "$file"
        fi
    fi
}

safe_value() {
    printf "%s" "$1" | sed "s/'/'\\\\''/g"
}

yaml_value() {
    printf "%s" "$1" | sed "s/'/''/g"
}

load_runtime() {
    ensure_base_dirs
    NAS_PORT="8080"
    NAS_BIND="0.0.0.0"
    NAS_ROOT="$DATA_DIR/storage"
    EXTERNAL_MODE="none"
    EXTERNAL_PATH=""
    RCLONE_REMOTE=""
    TUNNEL_PROVIDER="cloudflared"
    TUNNEL_HOST=""
    TUNNEL_LOCAL_HOST="127.0.0.1"
    TUNNEL_SUBDOMAIN=""
    TUNNEL_URL=""
    LAST_LAN_IP=""
    DUFS_VERSION=""
    LAST_INSTALL_AT=""
    ADMIN_USER="admin"
    ADMIN_HASH=""
    UPLOADER_USER="uploader"
    UPLOADER_HASH=""
    VIEWER_USER="viewer"
    VIEWER_HASH=""
    # Plain-text passwords exist only in runtime.env files written before
    # passwords were hashed; ensure_password_hashes migrates and drops them.
    ADMIN_PASS=""
    UPLOADER_PASS=""
    VIEWER_PASS=""

    if [ -f "$RUNTIME_ENV" ]; then
        . "$RUNTIME_ENV"
    fi

    [ -z "$NAS_ROOT" ] && NAS_ROOT="$DATA_DIR/storage"
    return 0
}

random_password() {
    local value=""
    while [ "${#value}" -lt 16 ]; do
        value="$value$(head -c 256 /dev/urandom | tr -dc 'A-Za-z0-9')"
    done
    printf '%s' "${value:0:16}"
}

is_default_password() {
    case "$1" in admin123|upload123|viewer123) return 0 ;; *) return 1 ;; esac
}

valid_hash() {
    printf '%s' "$1" | grep -Eq '^\{bcrypt\}\$2[aby]\$[0-9]{2}\$[./A-Za-z0-9]{53}$'
}

password_hashes_valid() {
    valid_hash "$ADMIN_HASH" && valid_hash "$UPLOADER_HASH" && valid_hash "$VIEWER_HASH"
}

legacy_passwords_present() {
    [ -n "$ADMIN_PASS$UPLOADER_PASS$VIEWER_PASS" ]
}

# Passwords created in this run; the only time they are ever shown.
NEW_CREDENTIALS=""

show_credentials() {
    echo "Users: $ADMIN_USER (admin), $UPLOADER_USER (uploader), $VIEWER_USER (viewer)"
    if [ -n "$NEW_CREDENTIALS" ]; then
        cecho "33" "New passwords - write them down now, they are stored only as hashes and not shown again:"
        printf '%s' "$NEW_CREDENTIALS"
        NEW_CREDENTIALS=""
    else
        echo "Passwords are stored only as bcrypt hashes. Set a new one in Users menu -> Edit passwords."
    fi
}

# Left behind only by an interrupted update with hub version 1.1.0.
LEGACY_BACKUP_DIR="$STATE_DIR/pre-hash-backup"

# Turns every login into a bcrypt hash. An existing install keeps its own
# passwords; a well-known default (admin123, ...) or a missing one is replaced
# by a random password shown once. The old files stay in UPDATE_DIR/old until
# the NAS has answered with the new config.
ensure_password_hashes() {
    local role user plain hash_var hash changed=0
    for role in ADMIN UPLOADER VIEWER; do
        hash_var="${role}_HASH"
        valid_hash "${!hash_var}" && continue
        eval "user=\$${role}_USER; plain=\$${role}_PASS"
        if [ -z "$plain" ] || is_default_password "$plain"; then
            plain=$(random_password)
            NEW_CREDENTIALS="${NEW_CREDENTIALS}  $user / $plain"$'\n'
        fi
        hash=$(hash_password "$plain") || { cecho "31" "Could not hash the password for $user."; return 1; }
        printf -v "$hash_var" '%s' "$hash"
        changed=1
    done
    plain=""
    if [ "$changed" -eq 1 ] || legacy_passwords_present; then
        ADMIN_PASS=""; UPLOADER_PASS=""; VIEWER_PASS=""
        save_runtime
    fi
}

# Called once the NAS runs with hashed logins: the backup holds plain passwords.
drop_legacy_backup() {
    [ -d "$LEGACY_BACKUP_DIR" ] || return 0
    rm -rf -- "$LEGACY_BACKUP_DIR"
    echo "Old plain-text password files removed."
}

save_runtime() {
    ensure_base_dirs
    # Written next to the file and renamed, so an interruption cannot lose the logins.
    local tmp="$RUNTIME_ENV.tmp"
    : > "$tmp" || return 1
    chmod 600 "$tmp" 2>/dev/null || true
    cat > "$tmp" <<EOF || return 1
NAS_PORT='$(safe_value "$NAS_PORT")'
NAS_BIND='$(safe_value "$NAS_BIND")'
NAS_ROOT='$(safe_value "$NAS_ROOT")'
EXTERNAL_MODE='$(safe_value "$EXTERNAL_MODE")'
EXTERNAL_PATH='$(safe_value "$EXTERNAL_PATH")'
RCLONE_REMOTE='$(safe_value "$RCLONE_REMOTE")'
TUNNEL_PROVIDER='$(safe_value "$TUNNEL_PROVIDER")'
TUNNEL_HOST='$(safe_value "$TUNNEL_HOST")'
TUNNEL_LOCAL_HOST='$(safe_value "$TUNNEL_LOCAL_HOST")'
TUNNEL_SUBDOMAIN='$(safe_value "$TUNNEL_SUBDOMAIN")'
TUNNEL_URL='$(safe_value "$TUNNEL_URL")'
LAST_LAN_IP='$(safe_value "$LAST_LAN_IP")'
DUFS_VERSION='$(safe_value "$DUFS_VERSION")'
LAST_INSTALL_AT='$(safe_value "$LAST_INSTALL_AT")'
ADMIN_USER='$(safe_value "$ADMIN_USER")'
ADMIN_HASH='$(safe_value "$ADMIN_HASH")'
UPLOADER_USER='$(safe_value "$UPLOADER_USER")'
UPLOADER_HASH='$(safe_value "$UPLOADER_HASH")'
VIEWER_USER='$(safe_value "$VIEWER_USER")'
VIEWER_HASH='$(safe_value "$VIEWER_HASH")'
EOF
    # Plain-text passwords of an install that is not migrated yet stay until
    # ensure_password_hashes has replaced them; they are never written anew.
    if legacy_passwords_present; then
        cat >> "$tmp" <<EOF || return 1
ADMIN_PASS='$(safe_value "$ADMIN_PASS")'
UPLOADER_PASS='$(safe_value "$UPLOADER_PASS")'
VIEWER_PASS='$(safe_value "$VIEWER_PASS")'
EOF
    fi
    mv -f "$tmp" "$RUNTIME_ENV"
}

ensure_storage_layout() {
    mkdir -p "$NAS_ROOT" "$NAS_ROOT/shared" "$NAS_ROOT/shared/public" "$NAS_ROOT/shared/upload" "$NAS_ROOT/users" "$NAS_ROOT/users/$ADMIN_USER" "$NAS_ROOT/users/$UPLOADER_USER" "$NAS_ROOT/users/$VIEWER_USER"
    [ -f "$NAS_ROOT/README.txt" ] || cat > "$NAS_ROOT/README.txt" <<EOF
Cellhasher Android NAS

shared/public   : read-mostly shared files
shared/upload   : uploader drop area
users/*         : per-user folders
EOF
}

validate_simple_token() {
    printf "%s" "$1" | grep -Eq '^[A-Za-z0-9._@-]{1,32}$'
}

valid_port() {
    printf '%s' "$1" | grep -Eq '^[1-9][0-9]{3,4}$' && [ "$1" -ge 1024 ] && [ "$1" -le 65535 ]
}

valid_tunnel_url() {
    printf '%s' "$1" | grep -Eq '^https://[^[:space:]]+$'
}

get_device_ip() {
    local ip_addr iface

    ip_addr=$(ip route get 1.1.1.1 2>/dev/null | awk '/src/ {for (i=1; i<=NF; i++) if ($i == "src") { print $(i+1); exit }}')
    if [ -n "$ip_addr" ]; then
        printf '%s' "$ip_addr"
        return 0
    fi

    for iface in wlan0 wifi0 eth0 rmnet_data0 rmnet0; do
        ip_addr=$(ip -4 addr show "$iface" 2>/dev/null | awk '/inet / {print $2}' | cut -d/ -f1 | head -n1)
        if [ -n "$ip_addr" ]; then
            printf '%s' "$ip_addr"
            return 0
        fi
    done

    ip_addr=$(ip -4 addr show up scope global 2>/dev/null | awk '/inet / {print $2}' | cut -d/ -f1 | grep -Ev '^127\.' | head -n1)
    if [ -n "$ip_addr" ]; then
        printf '%s' "$ip_addr"
        return 0
    fi

    ip_addr=$(getprop dhcp.wlan0.ipaddress 2>/dev/null | tr -d '\r')
    if [ -n "$ip_addr" ]; then
        printf '%s' "$ip_addr"
        return 0
    fi

    ip_addr=$(getprop dhcp.eth0.ipaddress 2>/dev/null | tr -d '\r')
    if [ -n "$ip_addr" ]; then
        printf '%s' "$ip_addr"
        return 0
    fi

    printf '%s' "Unknown"
}

nas_binary_installed() {
    [ -x "$DUFS_BIN" ]
}

nas_config_present() {
    [ -f "$DUFS_CONFIG" ]
}

nas_config_valid() {
    nas_config_present || return 1
    grep -q '^address:' "$DUFS_CONFIG" 2>/dev/null || return 1
    grep -q '^port:' "$DUFS_CONFIG" 2>/dev/null || return 1
    grep -q '^directory:' "$DUFS_CONFIG" 2>/dev/null || return 1
    grep -q '^users:' "$DUFS_CONFIG" 2>/dev/null || return 1
}

nas_installed() {
    nas_binary_installed && nas_config_valid
}

nas_install_state() {
    if nas_installed; then
        printf '%s' 'installed'
    elif nas_binary_installed && nas_config_present; then
        printf '%s' 'partial (config invalid)'
    elif nas_binary_installed; then
        printf '%s' 'partial (binary only)'
    elif nas_config_present; then
        printf '%s' 'partial (config only)'
    else
        printf '%s' 'not installed'
    fi
}

# A PID file can outlive its process (force-stop, reboot) and Android reuses PIDs,
# so the command line has to match as well.
pid_runs() {
    kill -0 "$1" 2>/dev/null || return 1
    [ -r "/proc/$1/cmdline" ] || return 0
    tr '\0' ' ' < "/proc/$1/cmdline" 2>/dev/null | grep -q "$2"
}

nas_is_running() {
    local pid
    if [ ! -f "$DUFS_PID_FILE" ]; then
        return 1
    fi
    pid=$(cat "$DUFS_PID_FILE" 2>/dev/null || true)
    if [ -z "$pid" ]; then
        rm -f "$DUFS_PID_FILE"
        return 1
    fi
    if pid_runs "$pid" webdav; then
        return 0
    fi
    rm -f "$DUFS_PID_FILE"
    return 1
}

tunnel_is_running() {
    local pid
    if [ ! -f "$TUNNEL_PID_FILE" ]; then
        return 1
    fi
    pid=$(cat "$TUNNEL_PID_FILE" 2>/dev/null || true)
    if [ -z "$pid" ]; then
        rm -f "$TUNNEL_PID_FILE"
        return 1
    fi
    if pid_runs "$pid" cloudflared; then
        return 0
    fi
    rm -f "$TUNNEL_PID_FILE"
    return 1
}

extract_tunnel_url() {
    local file url
    for file in "$TUNNEL_STATUS_FILE" "$TUNNEL_LOG_FILE"; do
        [ -f "$file" ] || continue
        url=$(grep -Eo 'https://[A-Za-z0-9.-]+\.trycloudflare\.com' "$file" | grep -v '//api\.' | tail -n1)
        if [ -n "$url" ]; then
            printf '%s\n' "$url"
            return 0
        fi
    done
    return 1
}

dashboard_header() {
    load_runtime
    local ip_addr install_state run_state tunnel_state tunnel_url
    ip_addr=$(get_device_ip)
    if [ "$ip_addr" != "Unknown" ]; then
        LAST_LAN_IP="$ip_addr"
    else
        ip_addr="$LAST_LAN_IP"
    fi
    install_state=$(nas_install_state)
    if nas_is_running; then run_state="running"; else run_state="stopped"; fi
    if tunnel_is_running; then tunnel_state="running"; else tunnel_state="stopped"; fi
    tunnel_url=$(extract_tunnel_url || true)
    if valid_tunnel_url "$tunnel_url"; then
        TUNNEL_URL="$tunnel_url"
    elif ! valid_tunnel_url "$TUNNEL_URL"; then
        TUNNEL_URL=""
    fi
    save_runtime
    clear
    line
    echo "Cellhasher Android NAS Hub"
    line
    echo "NAS state    : $install_state / $run_state"
    echo "NAS root     : $NAS_ROOT"
    echo "WebDAV port  : $NAS_PORT"
    if [ -z "$ip_addr" ] || [ "$ip_addr" = "Unknown" ]; then
        echo "LAN address  : unavailable"
    else
        echo "LAN address  : http://$ip_addr:$NAS_PORT"
    fi
    echo "Tunnel       : $tunnel_state"
    if valid_tunnel_url "$TUNNEL_URL"; then echo "Tunnel URL   : $TUNNEL_URL"; else echo "Tunnel URL   : not assigned"; fi
    echo "External     : ${EXTERNAL_MODE}${EXTERNAL_PATH:+ -> $EXTERNAL_PATH}${RCLONE_REMOTE:+ -> $RCLONE_REMOTE}"
    echo "Users        : $ADMIN_USER, $UPLOADER_USER, $VIEWER_USER"
    echo "Last install : ${LAST_INSTALL_AT:-never}"
    if nas_binary_installed && { ! webdav_current || legacy_passwords_present || ! password_hashes_valid; }; then
        cecho "33" "UPDATE       : choose 'Install or reinstall NAS' to update webdav and hash the passwords (files and logins are kept)."
    fi
}
show_status_screen() {
    dashboard_header
    printf '\n'
    line
    echo "Detailed status"
    line
    if nas_is_running; then echo "NAS PID      : $(cat "$DUFS_PID_FILE" 2>/dev/null)"; else echo "NAS PID      : not running"; fi
    if tunnel_is_running; then
        echo "Tunnel PID   : $(cat "$TUNNEL_PID_FILE" 2>/dev/null)"
        echo "Tunnel tool  : $(cat "$TUNNEL_TOOL_FILE" 2>/dev/null || echo unknown)"
    else
        echo "Tunnel PID   : not running"
        echo "Tunnel tool  : $(cat "$TUNNEL_TOOL_FILE" 2>/dev/null || echo not set)"
    fi
    if command -v curl >/dev/null 2>&1; then
        if curl -sS -o /dev/null --max-time 5 "http://127.0.0.1:$NAS_PORT/" 2>/dev/null; then echo "Loopback     : reachable"; else echo "Loopback     : not reachable"; fi
    else
        echo "Loopback     : curl not installed yet"
    fi
    echo "webdav bin   : $( [ -x "$DUFS_BIN" ] && printf yes || printf no )"
    echo "webdav conf  : $( [ -f "$DUFS_CONFIG" ] && printf yes || printf no )"
    echo "conf valid   : $( nas_config_valid && printf yes || printf no )"
}

show_info_screen() {
    dashboard_header
    printf '\n'
    line
    echo "Info"
    line
    echo "This phone exposes a small WebDAV NAS through the MIT-licensed hacdias/webdav server inside Termux."
    echo ""
    echo "Access layers:"
    echo "  admin    -> full read/write access to the whole NAS"
    echo "  uploader -> read/write on shared/upload and own user folder, read-only on shared/public"
    echo "  viewer   -> read-only on shared/public and own user folder"
    echo ""
    show_credentials
}

ensure_base_packages() {
    local rc
    ensure_base_dirs
    {
        echo "[$(date '+%F %T')] Updating Termux packages"
        pkg update -y || true
        yes '' | pkg upgrade -y 2>/dev/null || true
        echo "[$(date '+%F %T')] Installing required packages"
        pkg install -y curl jq tar gzip unzip procps psmisc rsync rclone termux-tools
        rc=$?
        echo "[$(date '+%F %T')] Package step finished with exit code $rc"
    } >> "$INSTALL_LOG_FILE" 2>&1
    return "$rc"
}

ensure_termux_storage_access() {
    if [ -d "$HOME/storage/shared" ]; then
        echo "Termux shared storage already available."
        return 0
    fi

    echo "Requesting Termux shared-storage setup..."
    echo "If Android shows a permission dialog, keep Termux open and tap Allow."
    termux-setup-storage >/dev/null 2>&1 &

    local wait_seconds
    for wait_seconds in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do
        if [ -d "$HOME/storage/shared" ]; then
            echo "Shared storage permission granted."
            return 0
        fi
        sleep 1
    done

    echo "Shared storage is still unavailable."
    echo "Continuing with app-private NAS storage only."
    echo "You can grant storage later in Termux by running: termux-setup-storage"
    return 1
}

# Upstream linux builds are static, non-PIE executables. Termux builds that start
# every program through Android's linker (the Play Store build) refuse them with
# "unexpected e_type: 2"; for those the hub uses an unmodified GOOS=android build
# of the same version, published with this repository and pinned below.
ANDROID_WEBDAV_URL="https://github.com/desquerteur/cellhasher-scripts/releases/download/webdav-android-v$WEBDAV_VERSION"
WEBDAV_PROBE_OUTPUT=""

# Downloads one webdav archive, checks its SHA-256, installs it and runs it once.
# Returns 2 when the download or checksum failed, 3 when the binary does not run.
fetch_webdav() {
    local download_url="$1" expected_sha256="$2" archive_path="$TMP_DIR/webdav.tar.gz" extract_dir="$TMP_DIR/webdav-extract" webdav_path probe_rc
    rm -rf "$extract_dir"
    mkdir -p "$extract_dir"
    echo "This can take a minute on mobile data or slow Wi-Fi."
    curl --progress-bar -fL --connect-timeout 20 --max-time 300 --retry 3 --retry-delay 2 "$download_url" -o "$archive_path" 2>> "$INSTALL_LOG_FILE" || { cecho "31" "Failed to download webdav."; return 2; }
    echo "[3/4] Verifying the download..."
    if ! printf '%s  %s\n' "$expected_sha256" "$archive_path" | sha256sum -c - >> "$INSTALL_LOG_FILE" 2>&1; then
        rm -f "$archive_path"
        cecho "31" "webdav download does not match its SHA-256 and was discarded."
        return 2
    fi
    echo "[4/4] Unpacking and testing webdav..."
    tar -xzf "$archive_path" -C "$extract_dir" >> "$INSTALL_LOG_FILE" 2>&1 || { cecho "31" "Failed to unpack webdav."; return 2; }
    webdav_path=$(find "$extract_dir" -type f -name webdav | head -n1)
    if [ -z "$webdav_path" ]; then cecho "31" "webdav binary was not found after unpacking."; return 2; fi
    cp "$webdav_path" "$DUFS_BIN" || { cecho "31" "Could not install the webdav binary."; return 2; }
    chmod 755 "$DUFS_BIN"
    rm -rf "$extract_dir" "$archive_path"
    WEBDAV_PROBE_OUTPUT=$("$DUFS_BIN" version 2>&1); probe_rc=$?
    printf '[%s] webdav version check (rc=%s): %s\n' "$(date '+%F %T')" "$probe_rc" "$WEBDAV_PROBE_OUTPUT" >> "$INSTALL_LOG_FILE"
    [ "$probe_rc" -eq 0 ] || return 3
}

install_dufs() {
    local arch expected_sha256 android_sha256="" rc
    case "$(uname -m)" in
        aarch64|arm64) arch="arm64"; expected_sha256="8e34f043a4a324a4d5b7c827631556b48f266846124ceb5ad75e59b288b5d79a"
                       android_sha256="e8881aba166a4451cb5b01f938bf14063cefa1f1c521de3ef9db9280c17613fc" ;;
        armv7l|armv8l|arm) arch="armv7"; expected_sha256="eaa094e6e30b858df9183485d7cffbdaadb2e0aa7efa7aadd1ad147cefa0ae0d"
                       android_sha256="04c7d56c03af3e1d9e2cfe3bc950e894b3c313748f6b44f8e310dbd5e72d42d0" ;;
        x86_64) arch="amd64"; expected_sha256="ad2d01a60344e7089d0ecf8fb11cd69d69f3c0b740365007d8fa0023f2ed9cb9"
                       android_sha256="d54de206b1c7000f3b20fad782055e796532adfe64e3b269d286876c30725c49" ;;
        i686|i386) arch="386"; expected_sha256="96384c4d8439d25e21dccc73754e40fbc0b3506eb3fcf5bd25f57d9404af65f4" ;;
        *) cecho "31" "Unsupported device architecture for webdav: $(uname -m)"; return 1 ;;
    esac
    echo "[2/4] Downloading webdav $WEBDAV_VERSION ($arch)..."
    fetch_webdav "https://github.com/hacdias/webdav/releases/download/v$WEBDAV_VERSION/linux-$arch-webdav.tar.gz" "$expected_sha256"
    rc=$?
    if [ "$rc" -eq 3 ] && [ -n "$android_sha256" ] && printf '%s' "$WEBDAV_PROBE_OUTPUT" | grep -q 'unexpected e_type'; then
        cecho "33" "This Termux starts programs through Android's linker, which refuses the standard webdav build."
        echo "[2/4] Downloading the Android build of webdav $WEBDAV_VERSION ($arch)..."
        fetch_webdav "$ANDROID_WEBDAV_URL/android-$arch-webdav.tar.gz" "$android_sha256"
        rc=$?
    fi
    if [ "$rc" -eq 3 ]; then
        cecho "31" "webdav installed but does not run on this device."
        printf '%s\n' "$WEBDAV_PROBE_OUTPUT" | tail -n 10
    fi
    [ "$rc" -eq 0 ] || return 1
    DUFS_VERSION="$WEBDAV_VERSION"
}

# webdav 6 only accepts bcrypt hashes. The password goes in through stdin
# (printf is a shell builtin), so it never shows up in a process list.
hash_password() {
    local hash
    hash=$(printf '%s\n' "$1" | "$DUFS_BIN" bcrypt 2>/dev/null | tr -d '\r')
    hash="{bcrypt}$hash"
    valid_hash "$hash" || return 1
    printf '%s' "$hash"
}

webdav_current() {
    nas_binary_installed && [ "$DUFS_VERSION" = "$WEBDAV_VERSION" ]
}

# Identifies the settings a running server was started with.
settings_fingerprint() {
    printf '%s\n' "$DUFS_VERSION" "$NAS_BIND" "$NAS_PORT" "$NAS_ROOT" "$ADMIN_USER" "$ADMIN_HASH" \
        "$UPLOADER_USER" "$UPLOADER_HASH" "$VIEWER_USER" "$VIEWER_HASH" | sha256sum | cut -d' ' -f1
}

write_dufs_config() {
    local admin_hash="$ADMIN_HASH" uploader_hash="$UPLOADER_HASH" viewer_hash="$VIEWER_HASH"
    if ! webdav_current; then
        cecho "33" "webdav $WEBDAV_VERSION is not installed yet. Use install or reinstall NAS (files and logins are kept)."
        return 1
    fi
    if ! password_hashes_valid; then
        cecho "31" "The NAS passwords are not hashed yet. Use install or reinstall NAS."
        return 1
    fi
    ensure_storage_layout
    local tmp="$DUFS_CONFIG.tmp"
    : > "$tmp" || return 1
    chmod 600 "$tmp" 2>/dev/null || true
    cat > "$tmp" <<EOF || return 1
address: '$(yaml_value "$NAS_BIND")'
port: $NAS_PORT
directory: '$(yaml_value "$NAS_ROOT")'
permissions: R
log:
  format: console
  colors: false
  outputs:
    - stderr
users:
  - username: '$(yaml_value "$ADMIN_USER")'
    password: '$admin_hash'
    permissions: CRUD
  - username: '$(yaml_value "$UPLOADER_USER")'
    password: '$uploader_hash'
    permissions: none
    rules:
      - path: /shared/public/
        permissions: R
      - path: /shared/upload/
        permissions: CRUD
      - path: '/users/$(yaml_value "$UPLOADER_USER")/'
        permissions: CRUD
  - username: '$(yaml_value "$VIEWER_USER")'
    password: '$viewer_hash'
    permissions: none
    rules:
      - path: /shared/public/
        permissions: R
      - path: '/users/$(yaml_value "$VIEWER_USER")/'
        permissions: R
EOF
    mv -f "$tmp" "$DUFS_CONFIG"
}

# --- Update: staged next to the running NAS, tried out, swapped, undone on failure ---
# UPDATE_DIR/new    new program, config and settings, not used by the running NAS
# UPDATE_DIR/old    the files that were live before the swap
# UPDATE_DIR/phase  missing: nothing live was changed yet; swapping: undo from old;
#                   verified: the new NAS answered, only old is left to delete
# UPDATE_DIR/owner  PID and start time of the hub session doing the update

process_start() { awk '{print $22}' "/proc/$1/stat" 2>/dev/null; }

update_owned_elsewhere() {
    local pid start
    [ -f "$UPDATE_DIR/owner" ] || return 1
    read -r pid start < "$UPDATE_DIR/owner" || return 1
    [ "$pid" != "$$" ] && [ -n "$start" ] && [ "$(process_start "$pid")" = "$start" ]
}

claim_update() {
    local claim="$UPDATE_DIR.$$"
    rm -rf -- "$claim"
    mkdir -p "$claim" && chmod 700 "$claim" && echo "$$ $(process_start "$$")" > "$claim/owner" \
        && mv -T "$claim" "$UPDATE_DIR"
}

set_update_phase() {
    sync 2>/dev/null
    echo "$1" > "$UPDATE_DIR/phase.tmp" && mv -f "$UPDATE_DIR/phase.tmp" "$UPDATE_DIR/phase"
}

launch_webdav() {
    nohup "$1" -c "$2" >> "$DUFS_LOG_FILE" 2>&1 &
    echo $! > "$3"
}

# True once the process answers a request without a login with 401.
wait_for_login() {
    local address="$1" pid="$2" try
    for try in 1 2 3 4 5 6 7 8 9 10; do
        kill -0 "$pid" 2>/dev/null || return 1
        if [ "$(login_probe "http://$address/")" = "401" ]; then
            kill -0 "$pid" 2>/dev/null
            return
        fi
        sleep 1
    done
    return 1
}

nas_probe_address() {
    case "$NAS_BIND" in ""|0.0.0.0|::) printf '127.0.0.1:%s' "$NAS_PORT" ;; *) printf '%s:%s' "$NAS_BIND" "$NAS_PORT" ;; esac
}

# Starts the new version with the new logins on a free local port.
trial_run() {
    local DUFS_CONFIG="$UPDATE_DIR/trial.yaml" NAS_BIND="127.0.0.1" NAS_PORT="" port pid rc=0
    for port in 18081 18082 18083 18084 18085; do
        if [ "$(login_probe "http://127.0.0.1:$port/")" = "000" ]; then NAS_PORT="$port"; break; fi
    done
    [ -n "$NAS_PORT" ] || { echo "No free local port for the trial run."; return 1; }
    write_dufs_config || return 1
    launch_webdav "$DUFS_BIN" "$DUFS_CONFIG" "$UPDATE_DIR/trial.pid"
    pid=$(cat "$UPDATE_DIR/trial.pid")
    wait_for_login "127.0.0.1:$port" "$pid" || rc=1
    kill "$pid" 2>/dev/null
    wait "$pid" 2>/dev/null
    rm -f "$UPDATE_DIR/trial.pid" "$DUFS_CONFIG"
    return "$rc"
}

# The shared helpers work on these three paths; here they point to the staged copies.
stage_update() {
    local DUFS_BIN="$UPDATE_DIR/new/webdav" DUFS_CONFIG="$UPDATE_DIR/new/webdav.yaml" RUNTIME_ENV="$UPDATE_DIR/new/runtime.env"
    mkdir -p "$UPDATE_DIR/new" || return 1
    install_dufs || return 1
    ensure_password_hashes || return 1
    LAST_INSTALL_AT=$(date '+%F %T')
    write_dufs_config && save_runtime || return 1
    echo "Trying out the new version on a local port..."
    trial_run || { cecho "31" "The new version did not answer with a login request."; return 1; }
}

swap_update() {
    local old="$UPDATE_DIR/old" new="$UPDATE_DIR/new" live
    mkdir -p "$old" || return 1
    for live in "$DUFS_BIN" "$DUFS_CONFIG" "$RUNTIME_ENV"; do
        [ ! -f "$live" ] || cp -p "$live" "$old/" || return 1
    done
    if nas_is_running; then : > "$old/was-running" || return 1; fi
    set_update_phase swapping || return 1
    stop_nas >/dev/null 2>&1
    mv -f "$new/webdav" "$DUFS_BIN" && mv -f "$new/webdav.yaml" "$DUFS_CONFIG" \
        && mv -f "$new/runtime.env" "$RUNTIME_ENV" || return 1
    start_nas || return 1
    wait_for_login "$(nas_probe_address)" "$(cat "$DUFS_PID_FILE" 2>/dev/null)"
}

# Can itself be interrupted and repeated: old stays until every file is back.
undo_update() {
    local old="$UPDATE_DIR/old" live name restart=0
    stop_nas >/dev/null 2>&1
    for live in "$DUFS_BIN" "$DUFS_CONFIG" "$RUNTIME_ENV"; do
        name="${live##*/}"
        if [ -f "$old/$name" ]; then
            cp -p "$old/$name" "$live.tmp" && mv -f "$live.tmp" "$live" \
                || { cecho "31" "Could not restore $name. The old files are in $old; free some space and open the hub again."; return 1; }
        else
            rm -f "$live"
        fi
    done
    rm -f "$APPLIED_FILE"
    [ -f "$old/was-running" ] && restart=1
    rm -rf -- "$UPDATE_DIR"
    NEW_CREDENTIALS=""
    load_runtime
    if tunnel_is_running; then stop_tunnel; fi
    cecho "33" "The previous NAS version, its settings and logins are back. Your files were not touched."
    if [ "$restart" -eq 1 ]; then start_nas; fi
}

finish_update() {
    rm -rf -- "$UPDATE_DIR"
    drop_legacy_backup
}

# Cleans up after an update that was cut off (Termux closed, reboot, error).
recover_update() {
    local pid
    [ -d "$UPDATE_DIR" ] || return 0
    if update_owned_elsewhere; then cecho "33" "An update is running in another Termux session."; return 1; fi
    pid=$(cat "$UPDATE_DIR/trial.pid" 2>/dev/null)
    if [ -n "$pid" ] && pid_runs "$pid" webdav; then kill "$pid" 2>/dev/null; fi
    case "$(cat "$UPDATE_DIR/phase" 2>/dev/null)" in
        swapping) cecho "33" "The last update did not finish. Going back to the previous version..."; undo_update ;;
        verified) finish_update ;;
        *) rm -rf -- "$UPDATE_DIR"; NEW_CREDENTIALS=""; load_runtime
           cecho "33" "The update was not applied; the installed NAS was not changed." ;;
    esac
}

install_or_reinstall_nas() {
    load_runtime
    dashboard_header
    printf '\nContinue? [Y/n]: '
    read -r answer || answer=""
    if [ -n "$answer" ] && ! printf '%s' "$answer" | grep -Eq '^[Yy]$'; then cecho "33" "Installation cancelled."; return 0; fi
    printf '\n'
    line
    echo "Installing NAS"
    line
    echo "[1/4] Preparing Termux packages..."
    ensure_base_packages
    if [ $? -ne 0 ]; then
        cecho "31" "Package preparation failed."
        [ -f "$INSTALL_LOG_FILE" ] && tail -n 40 "$INSTALL_LOG_FILE"
        return 1
    fi
    ensure_termux_storage_access || true
    recover_update || return 1
    load_runtime
    claim_update || { cecho "31" "Could not prepare the update. Is the storage full?"; return 1; }
    if ! stage_update; then
        tail -n 20 "$INSTALL_LOG_FILE" 2>/dev/null
        recover_update
        return 1
    fi
    echo "Switching to the new version..."
    if ! swap_update; then
        cecho "31" "The new version could not take over."
        recover_update
        return 1
    fi
    local keep_stopped=0
    if [ -f "$UPDATE_DIR/old/webdav" ] && [ ! -f "$UPDATE_DIR/old/was-running" ]; then keep_stopped=1; fi
    set_update_phase verified
    finish_update
    cecho "32" "NAS installed or refreshed with webdav $WEBDAV_VERSION."
    if [ "$keep_stopped" -eq 1 ]; then stop_nas >/dev/null; echo "It was stopped before the update and stays stopped."; fi
    echo ""
    show_credentials
}

installed_webdav_version() { "$DUFS_BIN" version 2>/dev/null | grep -Eo '[0-9]+\.[0-9]+\.[0-9]+' | head -n1; }

# A webdav 5 install still works with its old config. It may run in the LAN until
# it is updated; the tunnel stays refused for it.
start_previous_nas() {
    if nas_is_running; then cecho "33" "NAS is already running."; return 0; fi
    rm -f "$APPLIED_FILE"
    launch_webdav "$DUFS_BIN" "$DUFS_CONFIG" "$DUFS_PID_FILE"
    sleep 3
    if ! nas_is_running; then cecho "31" "The old NAS version did not start."; tail -n 15 "$DUFS_LOG_FILE"; return 1; fi
    command -v termux-wake-lock >/dev/null 2>&1 && termux-wake-lock >/dev/null 2>&1
    cecho "32" "NAS started with the old webdav version."
    cecho "33" "Its passwords are still stored in plain text. Use 'Install or reinstall NAS' to update; files and logins are kept."
}

start_nas() {
    load_runtime
    if ! nas_binary_installed; then
        cecho "31" "NAS binary is not installed yet. Use install or reinstall first."
        return 1
    fi
    if ! webdav_current || ! password_hashes_valid || legacy_passwords_present; then
        if nas_config_valid; then
            case "$(installed_webdav_version)" in 5.*) start_previous_nas; return ;; esac
        fi
        cecho "33" "This NAS needs the update to webdav $WEBDAV_VERSION with hashed passwords."
        cecho "33" "Use 'Install or reinstall NAS': your files and passwords are kept."
        return 1
    fi
    if ! nas_config_valid; then
        cecho "31" "NAS config is missing or invalid."
        cecho "33" "Use install or reinstall NAS, or save/regenerate the NAS config first."
        if nas_config_present; then
            echo ""
            echo "Current config file:"
            cat "$DUFS_CONFIG"
        fi
        return 1
    fi
    if nas_is_running; then cecho "33" "NAS is already running."; return 0; fi
    write_dufs_config || return 1
    if ! "$DUFS_BIN" version >/dev/null 2>&1; then
        cecho "31" "webdav binary is installed but could not execute."
        cecho "31" "Reinstall the NAS and check the install log."
        return 1
    fi
    clear_log_if_huge "$DUFS_LOG_FILE"
    launch_webdav "$DUFS_BIN" "$DUFS_CONFIG" "$DUFS_PID_FILE"
    settings_fingerprint > "$APPLIED_FILE"
    sleep 3
    if nas_is_running; then
        # Without a wake lock Android suspends the NAS once the screen is off.
        command -v termux-wake-lock >/dev/null 2>&1 && termux-wake-lock >/dev/null 2>&1
        cecho "32" "NAS started."
        if [ "$(login_probe "http://$(nas_probe_address)/")" = "401" ]; then drop_legacy_backup; fi
        local ip_addr
        ip_addr=$(get_device_ip)
        if [ "$ip_addr" != "Unknown" ]; then
            LAST_LAN_IP="$ip_addr"
            save_runtime
        else
            ip_addr="$LAST_LAN_IP"
        fi
        if [ -z "$ip_addr" ] || [ "$ip_addr" = "Unknown" ]; then
            cecho "33" "LAN URL could not be detected automatically on this device."
        else
            cecho "32" "LAN URL: http://$ip_addr:$NAS_PORT/"
        fi
    else
        cecho "31" "NAS failed to stay running."
        if [ -f "$DUFS_LOG_FILE" ]; then
            echo ""
            echo "Recent NAS log:"
            tail -n 30 "$DUFS_LOG_FILE"
        fi
        return 1
    fi
}

stop_nas() {
    local pid
    if ! nas_is_running; then cecho "33" "NAS is not running."; return 0; fi
    pid=$(cat "$DUFS_PID_FILE" 2>/dev/null || true)
    kill "$pid" 2>/dev/null || true
    sleep 1
    if nas_is_running; then kill -9 "$pid" 2>/dev/null || true; fi
    rm -f "$DUFS_PID_FILE"
    command -v termux-wake-unlock >/dev/null 2>&1 && termux-wake-unlock >/dev/null 2>&1
    cecho "32" "NAS stopped."
}

restart_nas() {
    stop_nas || true
    start_nas
}

uninstall_nas() {
    load_runtime
    dashboard_header
    printf '\nThis removes the NAS files in %s, including all data stored in the NAS.\n' "$BASE_DIR"
    printf 'Installed Termux packages are kept.\n'
    printf 'Continue uninstall? [y/N]: '
    read -r answer || answer=""
    if ! printf '%s' "$answer" | grep -Eq '^[Yy]$'; then
        echo "Uninstall cancelled."
        return 0
    fi

    stop_tunnel >/dev/null 2>&1 || true
    stop_nas >/dev/null 2>&1 || true
    rm -rf "$BASE_DIR"
    cecho "32" "NAS uninstalled."
}

show_runtime_config() {
    load_runtime
    dashboard_header
    printf '\n'
    cat <<EOF
NAS_PORT=$NAS_PORT
NAS_BIND=$NAS_BIND
NAS_ROOT=$NAS_ROOT
EXTERNAL_MODE=$EXTERNAL_MODE
EXTERNAL_PATH=$EXTERNAL_PATH
RCLONE_REMOTE=$RCLONE_REMOTE
TUNNEL_HOST=$TUNNEL_HOST
TUNNEL_LOCAL_HOST=$TUNNEL_LOCAL_HOST
TUNNEL_SUBDOMAIN=$TUNNEL_SUBDOMAIN
TUNNEL_URL=$TUNNEL_URL
EOF
}

show_full_nas_config() {
    dashboard_header
    printf '\n'
    if [ -f "$DUFS_CONFIG" ]; then
        cat "$DUFS_CONFIG"
        echo ""
        echo "Valid config: $( nas_config_valid && printf yes || printf no )"
    else
        echo "No NAS config written yet."
    fi
}

change_nas_port() {
    load_runtime
    dashboard_header
    printf '\nCurrent port [%s], new port: ' "$NAS_PORT"
    read -r new_port || new_port=""
    if [ -z "$new_port" ]; then echo "Port unchanged."; return 0; fi
    if ! valid_port "$new_port"; then echo "Invalid port. Use a number from 1024 to 65535."; return 1; fi
    NAS_PORT="$new_port"
    save_runtime
    echo "Port updated to $NAS_PORT. Restart the NAS to apply it."
}

show_current_users() { dashboard_header; printf '\n'; echo "admin=$ADMIN_USER"; echo "uploader=$UPLOADER_USER"; echo "viewer=$VIEWER_USER"; echo "Passwords are set for all three users."; }
show_access_layers() { dashboard_header; printf '\n'; echo "admin: read/write /"; echo "uploader: read/write shared/upload + own folder, read-only shared/public"; echo "viewer: read-only shared/public + own folder"; }

edit_username() {
    load_runtime
    dashboard_header
    printf '\nEdit which user? [1=admin 2=uploader 3=viewer]: '
    read -r role || role=""
    printf 'New username: '
    read -r value || value=""
    if ! validate_simple_token "$value"; then echo "Invalid username."; return 1; fi
    case "$value" in .|..) echo "Invalid username."; return 1 ;; esac
    case "$value" in "$ADMIN_USER"|"$UPLOADER_USER"|"$VIEWER_USER") echo "This username is already in use."; return 1 ;; esac
    case "$role" in
        1) ADMIN_USER="$value" ;;
        2) UPLOADER_USER="$value" ;;
        3) VIEWER_USER="$value" ;;
        *) echo "Invalid role."; return 1 ;;
    esac
    ensure_storage_layout
    save_runtime
    echo "Username updated. Restart the NAS to apply it."
}

edit_password() {
    load_runtime
    dashboard_header
    printf '\nEdit which password? [1=admin 2=uploader 3=viewer]: '
    read -r role || role=""
    case "$role" in 1|2|3) ;; *) echo "Invalid role."; return 1 ;; esac
    if ! webdav_current; then echo "Install or reinstall the NAS first."; return 1; fi
    printf 'New password (10-64 characters, empty = generate one): '
    read -rs value || value=""
    printf '\n'
    if [ -z "$value" ]; then
        value=$(random_password)
        echo "New password: $value  (write it down now, it is not shown again)"
    elif [ "${#value}" -lt 10 ] || [ "${#value}" -gt 64 ] || is_default_password "$value" \
            || ! printf '%s' "$value" | grep -Eq '^[[:graph:]]+$'; then
        value=""
        echo "Invalid password: use 10-64 visible characters, no spaces, no default password."
        return 1
    fi
    local hash
    hash=$(hash_password "$value") || { value=""; echo "Could not hash the password."; return 1; }
    value=""
    case "$role" in
        1) ADMIN_HASH="$hash" ;;
        2) UPLOADER_HASH="$hash" ;;
        3) VIEWER_HASH="$hash" ;;
    esac
    save_runtime
    echo "Password updated. Restart the NAS to apply it."
}

rewrite_nas_config_after_user_edits() { write_dufs_config || return 1; save_runtime; echo "NAS config regenerated. Restart the NAS to apply it."; }

show_user_folders() { dashboard_header; printf '\n'; printf '%s\n' "$NAS_ROOT/shared/public" "$NAS_ROOT/shared/upload" "$NAS_ROOT/users/$ADMIN_USER" "$NAS_ROOT/users/$UPLOADER_USER" "$NAS_ROOT/users/$VIEWER_USER"; }

ensure_cloudflared() { command -v cloudflared >/dev/null 2>&1 || pkg install -y cloudflared >> "$INSTALL_LOG_FILE" 2>&1; command -v cloudflared >/dev/null 2>&1; }

show_tunnel_status() { dashboard_header; printf '\n'; if tunnel_is_running; then echo "Tunnel: running"; else echo "Tunnel: stopped"; fi; extract_tunnel_url || true; }

# HTTP status of an unauthenticated request, or 000 when nothing answers.
login_probe() {
    command -v curl >/dev/null 2>&1 || { printf '000'; return; }
    curl -s -o /dev/null -m 10 -w '%{http_code}' "$1" 2>/dev/null || true
}

# Fails closed: the tunnel opens only when every check proves the NAS is protected.
tunnel_safety_check() {
    local target="http://$TUNNEL_LOCAL_HOST:$NAS_PORT/" status users hashes
    if ! webdav_current; then
        echo "webdav $WEBDAV_VERSION is not installed; use install or reinstall NAS."; return 1
    fi
    if legacy_passwords_present || ! password_hashes_valid; then
        echo "The passwords are not stored as hashes yet; use install or reinstall NAS."; return 1
    fi
    if [ "$(cat "$APPLIED_FILE" 2>/dev/null)" != "$(settings_fingerprint)" ]; then
        echo "The running NAS does not use the saved settings; restart the NAS first."; return 1
    fi
    users=$(grep -c '^  - username:' "$DUFS_CONFIG" 2>/dev/null)
    hashes=$(grep -Ec "^    password: '\{bcrypt\}\\\$2" "$DUFS_CONFIG" 2>/dev/null)
    if [ "$users" != "3" ] || [ "$hashes" != "3" ] || [ "$(grep -c 'password:' "$DUFS_CONFIG")" != "3" ] \
            || grep -Eq '^ *(no_password|noPassword):' "$DUFS_CONFIG"; then
        echo "The NAS config does not have exactly three hashed logins."; return 1
    fi
    status=$(login_probe "$target")
    if [ "$status" != "401" ]; then
        echo "$target answered HTTP $status without a login instead of 401."; return 1
    fi
}

start_tunnel() {
    local waited=0 reason
    load_runtime
    if ! nas_is_running; then echo "Start the NAS first."; return 1; fi
    if tunnel_is_running; then echo "The tunnel is already running."; extract_tunnel_url; return 0; fi
    # The running server keeps the logins it was started with, so saved changes
    # (above all a new password) must be live before it goes public.
    if [ "$(cat "$APPLIED_FILE" 2>/dev/null)" != "$(settings_fingerprint)" ] && webdav_current && password_hashes_valid; then
        echo "Restarting the NAS so the saved settings and passwords are active..."
        restart_nas || return 1
    fi
    if ! reason=$(tunnel_safety_check); then
        cecho "31" "Refusing to publish the NAS: $reason"
        return 1
    fi
    ensure_cloudflared || { echo "cloudflared install failed."; return 1; }
    : > "$TUNNEL_LOG_FILE"
    : > "$TUNNEL_STATUS_FILE"
    nohup cloudflared tunnel --url "http://$TUNNEL_LOCAL_HOST:$NAS_PORT" --no-autoupdate > "$TUNNEL_LOG_FILE" 2>&1 &
    echo $! > "$TUNNEL_PID_FILE"
    echo "cloudflared" > "$TUNNEL_TOOL_FILE"
    echo "Waiting for the tunnel URL..."
    TUNNEL_URL=""
    while [ "$waited" -lt 40 ]; do
        sleep 1
        waited=$((waited + 1))
        TUNNEL_URL=$(extract_tunnel_url) && break
        tunnel_is_running || break
    done
    save_runtime
    if ! tunnel_is_running; then
        cecho "31" "The tunnel stopped right away. Recent log:"
        tail -n 15 "$TUNNEL_LOG_FILE"
        return 1
    fi
    if valid_tunnel_url "$TUNNEL_URL"; then
        printf '%s\n' "$TUNNEL_URL" > "$TUNNEL_STATUS_FILE"
        cecho "32" "Tunnel URL: $TUNNEL_URL"
    else
        cecho "33" "The tunnel is running but has no URL yet; check the tunnel log."
    fi
}

stop_tunnel() {
    if tunnel_is_running; then kill "$(cat "$TUNNEL_PID_FILE")" 2>/dev/null || true; fi
    rm -f "$TUNNEL_PID_FILE" "$TUNNEL_STATUS_FILE" "$TUNNEL_LOG_FILE"
    TUNNEL_URL=""
    save_runtime
    echo "Tunnel stopped."
}
show_tunnel_config() { dashboard_header; printf '\n'; echo "TUNNEL_PROVIDER=$TUNNEL_PROVIDER"; echo "TUNNEL_LOCAL_HOST=$TUNNEL_LOCAL_HOST"; echo "TUNNEL_URL=$TUNNEL_URL"; echo "TUNNEL_HOST=${TUNNEL_HOST:-auto}"; echo "TUNNEL_SUBDOMAIN=${TUNNEL_SUBDOMAIN:-auto}"; }
edit_tunnel_settings() { dashboard_header; printf '\nLocal host [%s]: ' "$TUNNEL_LOCAL_HOST"; read -r v || v=""; [ -n "$v" ] && TUNNEL_LOCAL_HOST="$v"; TUNNEL_PROVIDER="cloudflared"; TUNNEL_HOST=""; TUNNEL_SUBDOMAIN=""; save_runtime; echo "Tunnel settings saved. Cloudflare quick tunnel is used automatically."; }

show_external_target() { dashboard_header; printf '\n'; echo "mode=$EXTERNAL_MODE"; echo "path=$EXTERNAL_PATH"; echo "remote=$RCLONE_REMOTE"; }
configure_external_target() {
    dashboard_header
    printf '\n1.none 2.local/shared/SD folder 3.rclone remote\nSelect [1-3]: '
    read -r c || return 0
    case "$c" in
        1) EXTERNAL_MODE="none"; EXTERNAL_PATH=""; RCLONE_REMOTE="" ;;
        2) printf 'Folder path (absolute): '; read -r p || p=""
           if ! valid_external_path "$p"; then echo "Invalid folder. Use an absolute path outside the NAS folder, e.g. /sdcard/nas-backup."; return 1; fi
           EXTERNAL_MODE="local"; EXTERNAL_PATH="$p"; RCLONE_REMOTE="" ;;
        3) printf 'rclone remote:path: '; read -r p || p=""
           if ! valid_rclone_remote "$p"; then echo "Invalid remote. Use the form remote:path."; return 1; fi
           EXTERNAL_MODE="rclone"; RCLONE_REMOTE="$p"; EXTERNAL_PATH="" ;;
        *) echo "Nothing changed."; return 0 ;;
    esac
    save_runtime
    echo "External target saved."
}

# Never "/" and never a folder that contains, or lies inside, the NAS itself.
valid_external_path() {
    local target root
    case "$1" in /*) ;; *) return 1 ;; esac
    target=$(realpath -m -- "$1" 2>/dev/null) || return 1
    root=$(realpath -m -- "$BASE_DIR" 2>/dev/null) || return 1
    case "$target" in *[!/]*) ;; *) return 1 ;; esac
    case "$root/" in "$target"/*) return 1 ;; esac
    case "$target/" in "$root"/*) return 1 ;; esac
    return 0
}

valid_rclone_remote() { printf '%s' "$1" | grep -Eq '^[A-Za-z0-9_][A-Za-z0-9_.+@ -]*:'; }

# Copies only: nothing is ever deleted on the receiving side, so a mistyped
# folder or an empty source cannot wipe data. --update keeps a file that is
# newer on the receiving side; FAT cards store times in 2 s steps.
run_sync() {
    local label="$1"
    shift
    echo "[$(date '+%F %T')] $label" >> "$SYNC_LOG_FILE"
    if "$@" >> "$SYNC_LOG_FILE" 2>&1; then
        cecho "32" "$label finished."
    else
        cecho "31" "$label failed. Recent sync log:"
        tail -n 8 "$SYNC_LOG_FILE"
        return 1
    fi
}
push_data_to_external() {
    case "$EXTERNAL_MODE" in
        local)
            if ! valid_external_path "$EXTERNAL_PATH"; then echo "The external folder is not valid. Configure it again."; return 1; fi
            mkdir -p "$EXTERNAL_PATH" || { echo "Cannot create $EXTERNAL_PATH. Is storage access granted?"; return 1; }
            run_sync "Push" rsync -rt --update --modify-window=2 --omit-dir-times "$NAS_ROOT"/ "$EXTERNAL_PATH"/ ;;
        rclone)
            if ! valid_rclone_remote "$RCLONE_REMOTE"; then echo "The rclone remote is not valid. Configure it again."; return 1; fi
            run_sync "Push" rclone copy --update "$NAS_ROOT" "$RCLONE_REMOTE" ;;
        *) echo "No external target configured."; return 1 ;;
    esac
}
pull_data_from_external() {
    case "$EXTERNAL_MODE" in
        local)
            if ! valid_external_path "$EXTERNAL_PATH" || [ ! -d "$EXTERNAL_PATH" ]; then echo "The external folder does not exist or is not valid."; return 1; fi
            run_sync "Pull" rsync -rt --update --modify-window=2 --omit-dir-times "$EXTERNAL_PATH"/ "$NAS_ROOT"/ ;;
        rclone)
            if ! valid_rclone_remote "$RCLONE_REMOTE"; then echo "The rclone remote is not valid. Configure it again."; return 1; fi
            run_sync "Pull" rclone copy --update "$RCLONE_REMOTE" "$NAS_ROOT" ;;
        *) echo "No external target configured."; return 1 ;;
    esac
}

logs_menu() {
    while true; do
        dashboard_header
        printf '\n'
        echo "1. Show install log"
        echo "2. Show NAS log"
        echo "3. Show tunnel log"
        echo "4. Show sync log"
        echo "5. Clear logs"
        echo "6. Back"
        printf '\nSelect [1-6]: '
        read -r c || return 0
        case "$c" in
            1) [ -f "$INSTALL_LOG_FILE" ] && tail -n 80 "$INSTALL_LOG_FILE" || echo none; pause ;;
            2) [ -f "$DUFS_LOG_FILE" ] && tail -n 80 "$DUFS_LOG_FILE" || echo none; pause ;;
            3) [ -f "$TUNNEL_LOG_FILE" ] && tail -n 80 "$TUNNEL_LOG_FILE" || echo none; pause ;;
            4) [ -f "$SYNC_LOG_FILE" ] && tail -n 80 "$SYNC_LOG_FILE" || echo none; pause ;;
            5) : > "$INSTALL_LOG_FILE"; : > "$DUFS_LOG_FILE"; : > "$TUNNEL_LOG_FILE"; : > "$SYNC_LOG_FILE"; echo cleared; pause ;;
            6|0|b|B|q|Q) return 0 ;;
        esac
    done
}

config_menu() {
    while true; do
        dashboard_header
        printf '\n'
        echo "1. Show runtime config"
        echo "2. Show full NAS config"
        echo "3. Change NAS/WebDAV port"
        echo "4. Configure external target"
        echo "5. Show tunnel config"
        echo "6. Save changes on-device"
        echo "7. Back"
        printf '\nSelect [1-7]: '
        read -r c || return 0
        case "$c" in
            1) show_runtime_config; pause ;;
            2) show_full_nas_config; pause ;;
            3) change_nas_port; pause ;;
            4) configure_external_target; pause ;;
            5) show_tunnel_config; pause ;;
            6) rewrite_nas_config_after_user_edits; pause ;;
            7|0|b|B|q|Q) return 0 ;;
        esac
    done
}

users_menu() {
    while true; do
        dashboard_header
        printf '\n'
        echo "1. Show current users"
        echo "2. Show access layers"
        echo "3. Edit usernames"
        echo "4. Edit passwords"
        echo "5. Regenerate/write NAS config"
        echo "6. Show user folders"
        echo "7. Back"
        printf '\nSelect [1-7]: '
        read -r c || return 0
        case "$c" in
            1) show_current_users; pause ;;
            2) show_access_layers; pause ;;
            3) edit_username; pause ;;
            4) edit_password; pause ;;
            5) rewrite_nas_config_after_user_edits; pause ;;
            6) show_user_folders; pause ;;
            7|0|b|B|q|Q) return 0 ;;
        esac
    done
}

tunnel_menu() {
    while true; do
        dashboard_header
        printf '\n'
        echo "1. Show tunnel status"
        echo "2. Start tunnel"
        echo "3. Stop tunnel"
        echo "4. Show tunnel config"
        echo "5. Edit tunnel settings"
        echo "6. Back"
        printf '\nSelect [1-6]: '
        read -r c || return 0
        case "$c" in
            1) show_tunnel_status; pause ;;
            2) start_tunnel; pause ;;
            3) stop_tunnel; pause ;;
            4) show_tunnel_config; pause ;;
            5) edit_tunnel_settings; pause ;;
            6|0|b|B|q|Q) return 0 ;;
        esac
    done
}

external_datakeepers_menu() {
    while true; do
        dashboard_header
        printf '\n'
        echo "1. Show current external target"
        echo "2. Configure mode"
        echo "3. Push: NAS -> external (replaces older files on the external target)"
        echo "4. Pull: external -> NAS (replaces older files on the NAS)"
        echo "5. Back"
        echo "Newer files on the receiving side are kept; nothing is deleted."
        printf '\nSelect [1-5]: '
        read -r c || return 0
        case "$c" in
            1) show_external_target; pause ;;
            2) configure_external_target; pause ;;
            3) push_data_to_external; pause ;;
            4) pull_data_from_external; pause ;;
            5|0|b|B|q|Q) return 0 ;;
        esac
    done
}

# Opening the hub from the PC force-stops Termux, which also ends a running NAS.
# A PID file without its process means the NAS was not stopped on purpose.
resume_nas() {
    [ -f "$DUFS_PID_FILE" ] || return 0
    nas_is_running && return 0
    nas_installed || return 0
    cecho "33" "The NAS was running before Termux was closed. Starting it again..."
    start_nas
    [ -f "$TUNNEL_PID_FILE" ] && echo "The public tunnel stays off until you start it again."
    pause
}

main_menu() {
    load_runtime
    recover_update
    resume_nas
    while true; do
        dashboard_header
        printf '\n1. Install or reinstall NAS\n2. Start NAS\n3. Stop NAS\n4. Restart NAS\n5. Uninstall NAS\n6. Show status\n7. Show info\n8. Config menu\n9. Users menu\n10. Tunnel menu\n11. External datakeepers\n12. Logs\n13. Refresh\n14. Exit\n\nSelect [1-14]: '
        read -r choice || exit 0
        case "$choice" in
            1) install_or_reinstall_nas; pause ;;
            2) start_nas; pause ;;
            3) stop_nas; pause ;;
            4) restart_nas; pause ;;
            5) uninstall_nas; pause ;;
            6) show_status_screen; pause ;;
            7) show_info_screen; pause ;;
            8) config_menu ;;
            9) users_menu ;;
            10) tunnel_menu ;;
            11) external_datakeepers_menu ;;
            12) logs_menu ;;
            13) ;;
            14|0|q|Q|exit|Exit|quit|Quit) exit 0 ;;
        esac
    done
}

main_menu
"""

def create_ssl_context():
    """Return a certificate-verifying context; add certifi's CA bundle when available."""
    context = ssl.create_default_context()
    try:
        import certifi  # optional: embedded Python builds often lack system CAs
    except ImportError:
        return context
    context.load_verify_locations(certifi.where())
    return context


def run_command(command, *, text=False, timeout=None):
    kwargs = {"capture_output": True, "timeout": timeout}
    if text:
        kwargs["text"] = True
    if sys.platform == "win32":
        kwargs["creationflags"] = CREATE_NO_WINDOW
    return subprocess.run(command, **kwargs)


def fetch_json(url):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=30, context=create_ssl_context()) as response:
        return json.loads(response.read().decode("utf-8"))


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


def get_latest_termux_apk():
    """Pick the universal APK (works on arm64, armv7 and x86 phones) and its SHA-256."""
    release_data = fetch_json(TERMUX_RELEASES_API)
    assets = [
        asset for asset in release_data.get("assets", [])
        if asset.get("name", "").lower().endswith(".apk") and "apt-android-5" not in asset.get("name", "")
    ]
    assets.sort(key=lambda asset: "universal" not in asset["name"].lower())
    if not assets or "universal" not in assets[0]["name"].lower():
        raise RuntimeError("No universal Termux APK found in latest release")
    asset = assets[0]
    url = asset["browser_download_url"]
    if not url.startswith("https://github.com/termux/termux-app/releases/download/"):
        raise RuntimeError(f"Unexpected Termux APK source: {url}")
    expected = published_sha256(release_data, asset)
    if not expected:
        raise RuntimeError("Termux release publishes no SHA-256 for the APK; install Termux manually")
    return url, asset["name"], release_data.get("tag_name", "latest"), expected


def download_file(url, filename, expected_sha256):
    """Download to the temp dir and verify the SHA-256 before anything is installed."""
    local_path = os.path.join(tempfile.gettempdir(), filename)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    digest = hashlib.sha256()
    with urllib.request.urlopen(request, timeout=180, context=create_ssl_context()) as response, open(local_path, "wb") as handle:
        while True:
            chunk = response.read(1024 * 128)
            if not chunk:
                break
            handle.write(chunk)
            digest.update(chunk)
    if digest.hexdigest() != expected_sha256:
        os.remove(local_path)
        raise RuntimeError(f"SHA-256 mismatch for {filename}; download discarded")
    return local_path


def check_termux_installed(device_id):
    result = run_command([ADB, "-s", device_id, "shell", "pm", "list", "packages", "com.termux"], text=True, timeout=30)
    # "pm list packages" matches substrings, so com.termux.boot alone must not count.
    return "package:com.termux" in (result.stdout or "").split()


def install_termux(device_id, apk_path):
    result = run_command([ADB, "-s", device_id, "install", "-r", apk_path], text=True, timeout=180)
    output = f"{result.stdout or ''}\n{result.stderr or ''}"
    return result.returncode == 0 or "Success" in output


def grant_termux_permissions(device_id):
    permissions = [
        "android.permission.WRITE_EXTERNAL_STORAGE",
        "android.permission.READ_EXTERNAL_STORAGE",
        "android.permission.INTERNET",
        "android.permission.ACCESS_NETWORK_STATE",
        "android.permission.WAKE_LOCK",
        "android.permission.FOREGROUND_SERVICE",
    ]
    for permission in permissions:
        try:
            run_command([ADB, "-s", device_id, "shell", "pm", "grant", "com.termux", permission], timeout=20)
        except Exception:
            pass


def wait_for_termux_bootstrap(device_id, timeout_sec=300, poll_sec=5):
    """Wait until Termux finished its first-run bootstrap, so typed input is not lost."""
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        result = run_command(
            [ADB, "-s", device_id, "shell", "run-as", "com.termux", "test", "-x", "/data/data/com.termux/files/usr/bin/bash"],
            text=True, timeout=20)
        if result.returncode == 0:
            return True
        output = f"{result.stdout or ''}{result.stderr or ''}".lower()
        if "not debuggable" in output or "unknown package" in output:
            # F-Droid/Play builds cannot be inspected; give the bootstrap time instead.
            print(f"[{device_id}] Cannot inspect Termux (not a debug build); waiting 30 s for its bootstrap")
            time.sleep(30)
            return False
        time.sleep(poll_sec)
    print(f"[{device_id}] Termux bootstrap not detected after {timeout_sec} s; continuing")
    return False


HUB_MARKER = "/data/data/com.termux/files/home/cellhasher-nas/state/hub.launched"
LAUNCH_ATTEMPTS = 3


def termux_inspectable(device_id):
    """True for the GitHub (debug) build of Termux, whose files run-as can read."""
    result = run_command([ADB, "-s", device_id, "shell", "run-as", "com.termux", "true"], text=True, timeout=20)
    return result.returncode == 0


def hub_marker_present(device_id):
    result = run_command([ADB, "-s", device_id, "shell", "run-as", "com.termux", "test", "-f", HUB_MARKER],
                         text=True, timeout=20)
    return result.returncode == 0


def type_hub_command(device_id, device_script_path):
    # Clear whatever a busy or half-ready Termux left on the prompt line, then type.
    run_command([ADB, "-s", device_id, "shell", "input", "keyevent", "123", *(["67"] * 80)], timeout=30)
    run_command([ADB, "-s", device_id, "shell", "input", "text", "bash%s" + device_script_path], timeout=20)
    time.sleep(0.5)
    run_command([ADB, "-s", device_id, "shell", "input", "keyevent", "66"], timeout=20)


def launch_hub_on_device(device_id, local_script_path):
    device_script_path = "/data/local/tmp/cellhasher_android_nas_hub.sh"
    run_command([ADB, "-s", device_id, "shell", "am", "force-stop", "com.termux"], timeout=20)
    time.sleep(1)
    push_result = run_command([ADB, "-s", device_id, "push", local_script_path, device_script_path], text=True, timeout=60)
    if push_result.returncode != 0:
        return f"[{device_id}] Error: failed to push Termux NAS hub script"
    run_command([ADB, "-s", device_id, "shell", "chmod", "755", device_script_path], timeout=20)
    grant_termux_permissions(device_id)
    run_command([ADB, "-s", device_id, "shell", "am", "start", "-n", "com.termux/com.termux.app.TermuxActivity"], timeout=30)
    wait_for_termux_bootstrap(device_id)
    time.sleep(5)
    if not termux_inspectable(device_id):
        # Store builds of Termux cannot be checked from ADB: one attempt, the user sees the result.
        type_hub_command(device_id, device_script_path)
        return f"[{device_id}] Typed the NAS hub command into Termux (not verifiable on this Termux build)"
    run_command([ADB, "-s", device_id, "shell", "run-as", "com.termux", "rm", "-f", HUB_MARKER], timeout=20)
    # A phone under load can drop typed input (Termux "isn't responding"), so check the hub really started.
    for attempt in range(1, LAUNCH_ATTEMPTS + 1):
        type_hub_command(device_id, device_script_path)
        for _ in range(10):
            time.sleep(3)
            if hub_marker_present(device_id):
                return f"[{device_id}] Success: Android NAS hub opened in Termux"
        print(f"[{device_id}] The hub did not start (attempt {attempt}/{LAUNCH_ATTEMPTS}); typing the command again")
    return f"[{device_id}] Error: the NAS hub did not start in Termux; open Termux and run: bash {device_script_path}"


def ensure_termux_on_devices(selected_devices):
    ready_devices = []
    missing_devices = []
    for device_id in selected_devices:
        if check_termux_installed(device_id):
            print(f"[{device_id}] Termux already installed")
            ready_devices.append(device_id)
        else:
            print(f"[{device_id}] Termux missing")
            missing_devices.append(device_id)
    if not missing_devices:
        return ready_devices

    print()
    print("[*] Downloading latest Termux APK...")
    apk_url, apk_name, tag_name, apk_sha256 = get_latest_termux_apk()
    print(f"[*] Termux release: {tag_name}")
    apk_path = download_file(apk_url, apk_name, apk_sha256)
    try:
        with ThreadPoolExecutor(max_workers=min(len(missing_devices), 4)) as executor:
            future_map = {executor.submit(install_termux, device_id, apk_path): device_id for device_id in missing_devices}
            for future in as_completed(future_map):
                device_id = future_map[future]
                try:
                    success = future.result()
                except Exception as exc:
                    print(f"[{device_id}] Termux install failed: {exc}")
                    continue
                if success:
                    print(f"[{device_id}] Termux installed")
                    ready_devices.append(device_id)
                else:
                    print(f"[{device_id}] Termux installation failed")
    finally:
        if os.path.exists(apk_path):
            os.remove(apk_path)
    if ready_devices:
        time.sleep(5)
    return ready_devices


def main():
    print("=" * 64)
    print("   Cellhasher Android NAS Hub")
    print("   Termux | webdav | cloudflared | rclone")
    print("=" * 64)
    print()
    if not devices:
        print("[ERROR] No devices found in environment variable 'devices'")
        print("[INFO] Select at least one Android device in Cellhasher and rerun")
        return
    print(f"[*] Devices selected: {len(devices)}")
    for index, device_id in enumerate(devices, start=1):
        print(f"    {index}. {device_id}")
    print()
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", delete=False, suffix=".sh") as handle:
        handle.write(TERMUX_HUB_SCRIPT)
        local_script_path = handle.name
    try:
        ready_devices = ensure_termux_on_devices(devices)
        if not ready_devices:
            print("[ERROR] No device is ready for Termux deployment")
            return
        print()
        print("[*] Launching the Android NAS hub...")
        print()
        with ThreadPoolExecutor(max_workers=min(len(ready_devices), 4)) as executor:
            future_map = {executor.submit(launch_hub_on_device, device_id, local_script_path): device_id for device_id in ready_devices}
            for future in as_completed(future_map):
                try:
                    print(future.result())
                except Exception as exc:
                    device_id = future_map[future]
                    print(f"[{device_id}] Launch failed: {exc}")
    finally:
        if os.path.exists(local_script_path):
            os.remove(local_script_path)
    print()
    print("=" * 64)
    print("   Next step on the phone")
    print("=" * 64)
    print("   1. Termux opens on the selected device.")
    print("   2. The NAS dashboard and menu appear before any install step.")
    print("   3. Use 'Install or reinstall NAS' for first-time setup.")
    print("   4. Use the same hub later to start, stop, reconfigure, sync, and tunnel the NAS.")
    print("=" * 64)


if __name__ == "__main__":
    main()
