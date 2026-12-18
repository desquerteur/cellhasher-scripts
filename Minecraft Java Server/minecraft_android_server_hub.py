#!/usr/bin/env python3
"""
Cellhasher Minecraft Android Server Hub

Pushes an interactive Termux management script to Android devices. The on-device
menu can install Paper, Vanilla, Fabric, or Bukkit servers, change RAM, install
mods/plugins from Modrinth or CurseForge links, and set up remote access with
playit or Pinggy.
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

USER_AGENT = "Cellhasher-Minecraft-Hub/1.0"
TERMUX_RELEASES_API = "https://api.github.com/repos/termux/termux-app/releases/latest"

SCRIPT_META = {
    "id": "minecraft-android-server-hub-v1",
    "name": "Minecraft Android Server Hub",
    "description": "Interactive Android Minecraft server hub for Cellhasher. Installs Paper, Vanilla, Fabric, or Bukkit in Termux, lets you set RAM, install add-ons from Modrinth or CurseForge links, and sets up remote access with playit or Pinggy.",
    "category": "Gaming",
    "type": "python",
    "version": "1.0.0",
    "author": "Cellhasher Team",
    "difficulty": "Advanced",
    "estimatedTime": "10-20 min",
    "tags": [
        "minecraft",
        "server",
        "android",
        "termux",
        "paper",
        "vanilla",
        "fabric",
        "bukkit",
        "modrinth",
        "curseforge",
        "playit",
        "pinggy",
    ],
    "effects": {
        "power": {"reboot": False, "shutdown": False},
        "security": {"modifiesLockScreen": False},
    },
    "estimatedDurationSec": 1200,
    "downloads": 0,
    "rating": 5.0,
    "lastUpdated": "2026-03-20",
}


TERMUX_HUB_SCRIPT = r"""#!/data/data/com.termux/files/usr/bin/bash
set -e

BASE_DIR="$HOME/cellhasher-mc"
SERVER_DIR="$BASE_DIR/server"
STATE_DIR="$BASE_DIR/state"
STATE_FILE="$STATE_DIR/server.env"
START_SCRIPT="$BASE_DIR/start-server.sh"
HUB_SCRIPT="$BASE_DIR/mcs-hub.sh"
MCS_COMMAND_FILE="$PREFIX/bin/mcs"
PLAYIT_DIR="$BASE_DIR/playit"
PLAYIT_CONFIG_DIR="$PLAYIT_DIR"
PLAYIT_CONFIG_FILE="$PLAYIT_DIR/playit.toml"
PLAYIT_SECRET_FILE="$PLAYIT_DIR/secret_key.txt"
PLAYIT_VERSION_FILE="$PLAYIT_DIR/version.txt"
PLAYIT_PID_FILE="$PLAYIT_DIR/playit.pid"
PLAYIT_LOG_FILE="$PLAYIT_DIR/playit.log"
PLAYIT_AGENT_BOOT_LOG="$PLAYIT_DIR/playit-boot.log"
PLAYIT_SECRET_URL="https://playit.gg/account/agents"
PLAYIT_API_BASE="https://api.playit.gg"
PINGGY_DIR="$BASE_DIR/pinggy"
PINGGY_PID_FILE="$PINGGY_DIR/pinggy.pid"
PINGGY_LOG_FILE="$PINGGY_DIR/pinggy.log"
PINGGY_API_PORT="4300"
USER_AGENT="Cellhasher-Minecraft-Hub/1.0 (https://github.com/)"

mkdir -p "$BASE_DIR" "$SERVER_DIR" "$STATE_DIR"
# Tells the PC-side launcher that the typed command really started this hub.
date +%s > "$STATE_DIR/hub.launched" 2>/dev/null || true

install_mcs_command() {
    mkdir -p "$BASE_DIR" "$STATE_DIR"

    if [ "$0" != "$HUB_SCRIPT" ]; then
        cp "$0" "$HUB_SCRIPT" 2>/dev/null || cat "$0" > "$HUB_SCRIPT"
        chmod 755 "$HUB_SCRIPT" 2>/dev/null || true
    fi

    cat > "$MCS_COMMAND_FILE" <<EOF
#!/data/data/com.termux/files/usr/bin/bash
exec "$HUB_SCRIPT" "\$@"
EOF
    chmod 755 "$MCS_COMMAND_FILE" 2>/dev/null || true
}

install_mcs_command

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

load_state() {
    SERVER_TYPE=""
    MC_VERSION=""
    RAM_GB="2"
    SERVER_JAR="server.jar"
    JAVA_MAJOR=""

    if [ -f "$STATE_FILE" ]; then
        # shellcheck disable=SC1090
        . "$STATE_FILE"
    fi

    sync_state_with_installation
    # A state saved before the version check existed may hold anything; never use it as a version.
    if [ -n "$MC_VERSION" ] && ! is_valid_minecraft_version "$MC_VERSION"; then
        MC_VERSION=""
    fi
    if ! printf '%s' "$JAVA_MAJOR" | grep -Eq '^[0-9]+$'; then
        JAVA_MAJOR="$(fallback_java_major "$MC_VERSION")"
    fi
}

save_state() {
    cat > "$STATE_FILE" <<EOF
SERVER_TYPE="$SERVER_TYPE"
MC_VERSION="$MC_VERSION"
RAM_GB="$RAM_GB"
SERVER_JAR="$SERVER_JAR"
JAVA_MAJOR="$JAVA_MAJOR"
EOF
}

sync_state_with_installation() {
    local detected_type detected_version detected_ram detected_jar detected_max_mb found_install state_changed first_jar
    found_install=0
    state_changed=0

    if [ -f "$START_SCRIPT" ]; then
        detected_jar=$(sed -n 's/^SERVER_JAR="\([^"]*\)"$/\1/p' "$START_SCRIPT" | head -n1)
        detected_type=$(sed -n 's/^echo "Starting \([^ ]*\) .*$/\1/p' "$START_SCRIPT" | head -n1)
        detected_version=$(sed -n 's/^echo "Starting [^ ]* \([^ ]*\) with -Xms.*$/\1/p' "$START_SCRIPT" | head -n1)
        detected_max_mb=$(sed -n 's/^MAX_MB="\([0-9][0-9]*\)"$/\1/p' "$START_SCRIPT" | head -n1)

        [ -z "$detected_jar" ] && detected_jar="server.jar"

        if [ -f "$SERVER_DIR/$detected_jar" ]; then
            found_install=1
            if [ -n "$detected_max_mb" ] && [ $((detected_max_mb % 1024)) -eq 0 ]; then
                detected_ram=$((detected_max_mb / 1024))
            fi
        fi
    fi

    if [ "$found_install" -eq 0 ]; then
        first_jar=$(find "$SERVER_DIR" -maxdepth 1 -type f -name '*.jar' | head -n1)
        if [ -n "$first_jar" ]; then
            found_install=1
            detected_jar=$(basename "$first_jar")
            if [ -d "$SERVER_DIR/mods" ]; then
                detected_type="fabric"
            elif [ -d "$SERVER_DIR/plugins" ]; then
                detected_type="paper"
            fi
        fi
    fi

    if [ "$found_install" -eq 1 ]; then
        if [ -n "$detected_type" ] && [ "$SERVER_TYPE" != "$detected_type" ]; then
            SERVER_TYPE="$detected_type"
            state_changed=1
        fi
        if [ -n "$detected_version" ] && [ "$MC_VERSION" != "$detected_version" ]; then
            MC_VERSION="$detected_version"
            state_changed=1
        fi
        if [ -n "$detected_ram" ] && [ "$RAM_GB" != "$detected_ram" ]; then
            RAM_GB="$detected_ram"
            state_changed=1
        fi
        if [ -n "$detected_jar" ] && [ "$SERVER_JAR" != "$detected_jar" ]; then
            SERVER_JAR="$detected_jar"
            state_changed=1
        fi
    else
        if [ -n "$SERVER_TYPE" ] || [ -n "$MC_VERSION" ] || [ "$SERVER_JAR" != "server.jar" ]; then
            SERVER_TYPE=""
            MC_VERSION=""
            SERVER_JAR="server.jar"
            state_changed=1
        fi
    fi

    if [ "$state_changed" -eq 1 ]; then
        save_state
    fi
}

get_device_ip() {
    local ip_addr
    ip_addr=$(ip addr show wlan0 2>/dev/null | awk '/inet / {print $2}' | cut -d/ -f1 | head -n1)
    if [ -z "$ip_addr" ]; then
        ip_addr=$(ip route 2>/dev/null | awk '/src/ {print $NF}' | head -n1)
    fi
    if [ -z "$ip_addr" ]; then
        ip_addr="Unknown"
    fi
    printf '%s' "$ip_addr"
}

show_connection_info() {
    load_state
    local ip_addr playit_endpoint pinggy_endpoint remote_auto_status
    ip_addr=$(get_device_ip)
    clear
    line
    echo "Minecraft Android Server Hub"
    line
    echo "Server type : ${SERVER_TYPE:-not installed}"
    echo "Version     : ${MC_VERSION:-not installed}"
    echo "RAM         : ${RAM_GB} GB"
    echo "IP          : ${ip_addr}"
    echo "Port        : 25565"
    echo "LAN join    : ${ip_addr}:25565"
    if playit_has_secret || [ -f "$PLAYIT_CONFIG_FILE" ]; then
        remote_auto_status="playit"
    elif [ -f "$PINGGY_LOG_FILE" ] || pinggy_is_running; then
        remote_auto_status="pinggy"
    else
        remote_auto_status="off"
    fi
    echo "Remote auto : ${remote_auto_status}"
    playit_endpoint=$(playit_get_endpoint || true)
    if [ -n "$playit_endpoint" ]; then
        echo "playit      : $playit_endpoint"
    elif playit_is_running; then
        echo "playit      : running"
    elif [ -x "$PLAYIT_DIR/playit" ]; then
        echo "playit      : installed"
    else
        echo "playit      : not installed"
    fi
    pinggy_endpoint=$(pinggy_get_endpoint || true)
    if [ -n "$pinggy_endpoint" ]; then
        echo "pinggy      : $pinggy_endpoint"
    elif pinggy_is_running; then
        echo "pinggy      : running"
    elif [ -f "$PINGGY_LOG_FILE" ]; then
        echo "pinggy      : configured"
    else
        echo "pinggy      : not running"
    fi
}

ensure_packages() {
    clear
    line
    echo "Preparing Termux packages"
    line
    pkg update -y || true
    yes '' | pkg upgrade -y 2>/dev/null || true
    # Java comes later, once the Minecraft version (and so the Java it needs) is known.
    pkg install -y curl jq unzip tar git openssh
}

fallback_java_major() {
    # Used only when Mojang's version data cannot be read: year-based releases (26.x, since 2026)
    # need Java 25, the 1.x line up to 1.21.11 runs on Java 21.
    case "$1" in
        ""|1.*) printf '21' ;;
        *) printf '25' ;;
    esac
}

java_major_for_version() {
    # The Java major the chosen Minecraft version needs, from Mojang's own version JSON.
    local version="$1" version_url major
    version_url=$(fetch_minecraft_version_manifest 2>/dev/null | jq -r --arg version "$version" '.versions[] | select(.id == $version) | .url' 2>/dev/null | head -n1)
    if [ -n "$version_url" ]; then
        major=$(curl -fsSL "$version_url" 2>/dev/null | jq -r '.javaVersion.majorVersion // empty' 2>/dev/null)
    fi
    if ! printf '%s' "$major" | grep -Eq '^[0-9]+$'; then
        major="$(fallback_java_major "$version")"
    fi
    # Termux ships OpenJDK 17, 21 and 25; older Minecraft releases run on 21.
    if [ "$major" -le 21 ]; then
        printf '21'
    else
        printf '25'
    fi
}

java_bin_for() {
    # With several JDKs installed, plain `java` follows Termux's alternatives (21 wins over 25),
    # so the hub always calls the JDK it installed for this server by its full path.
    local candidate="$PREFIX/lib/jvm/java-$1-openjdk/bin/java"
    if [ -x "$candidate" ]; then
        printf '%s' "$candidate"
    else
        command -v java 2>/dev/null || printf 'java'
    fi
}

ensure_java() {
    local major="$1"
    if [ ! -x "$PREFIX/lib/jvm/java-${major}-openjdk/bin/java" ]; then
        cecho "36" "Installing OpenJDK ${major} (needed by Minecraft ${MC_VERSION})"
        pkg install -y "openjdk-${major}" || {
            cecho "31" "Could not install openjdk-${major}."
            return 1
        }
    fi
    JAVA_MAJOR="$major"
    JAVA_BIN="$(java_bin_for "$major")"
}

verify_download_checksum() {
    # verify_download_checksum <sha1|sha256> <file> <expected hex>
    local algorithm="$1" file="$2" expected actual
    expected=$(printf '%s' "$3" | tr 'A-F' 'a-f')
    local length=64
    [ "$algorithm" = "sha1" ] && length=40
    if ! printf '%s' "$expected" | grep -Eq "^[0-9a-f]{${length}}\$"; then
        cecho "31" "The download source published no usable ${algorithm} checksum; refusing the file."
        rm -f "$file"
        return 1
    fi
    actual=$("${algorithm}sum" "$file" 2>/dev/null | awk '{print $1}')
    if [ "$actual" != "$expected" ]; then
        cecho "31" "${algorithm} mismatch for $(basename "$file"); download discarded."
        rm -f "$file"
        return 1
    fi
    cecho "32" "${algorithm} checksum verified."
}

prompt_server_type() {
    while true; do
        clear
        line
        echo "Choose server software"
        line
        echo "1. Paper"
        echo "2. Vanilla"
        echo "3. Fabric"
        echo "4. Bukkit (BuildTools / CraftBukkit)"
        printf '\nSelect [1-4]: '
        read -r choice || {
            echo
            return 1
        }
        case "$choice" in
            1) SERVER_TYPE="paper"; return ;;
            2) SERVER_TYPE="vanilla"; return ;;
            3) SERVER_TYPE="fabric"; return ;;
            4) SERVER_TYPE="bukkit"; return ;;
        esac
    done
}

get_latest_release_version() {
    fetch_minecraft_version_manifest | jq -r '.latest.release // empty'
}

is_valid_minecraft_version() {
    # Release ids only: the 1.x line (1.21.11 was its last) and the year-based ones from 2026 (26.1, 26.4.1).
    # The id also ends up in the saved state and the start script, so nothing else may pass.
    local version="$1"
    printf '%s' "$version" | grep -Eq '^(1|[2-9][0-9])\.[0-9]+(\.[0-9]+)?$'
}

version_is_older() {
    # version_is_older A B: true when release A is older than release B.
    [ "$1" != "$2" ] && [ "$(printf '%s\n%s\n' "$1" "$2" | sort -t. -k1,1n -k2,2n -k3,3n | head -n1)" = "$1" ]
}

fetch_minecraft_version_manifest() {
    local manifest_url

    for manifest_url in \
        "https://piston-meta.mojang.com/mc/game/version_manifest_v2.json" \
        "https://launchermeta.mojang.com/mc/game/version_manifest_v2.json"
    do
        if curl -fsSL "$manifest_url"; then
            return 0
        fi
    done

    cecho "31" "Could not download the Minecraft version manifest from Mojang."
    return 1
}

paper_has_stable_build() {
    local version="$1"
    local builds_json

    builds_json=$(curl -fsSL -H "User-Agent: $USER_AGENT" "https://fill.papermc.io/v3/projects/paper/versions/${version}/builds" 2>/dev/null) || return 1
    printf '%s' "$builds_json" | jq -e 'any(.[]?; .channel == "STABLE" and .downloads."server:default".url != null)' >/dev/null 2>&1
}

get_latest_paper_version() {
    local versions_json version
    versions_json=$(curl -fsSL -H "User-Agent: $USER_AGENT" "https://fill.papermc.io/v3/projects/paper" 2>/dev/null) || return 1

    while IFS= read -r version; do
        [ -z "$version" ] && continue
        if paper_has_stable_build "$version"; then
            printf '%s' "$version"
            return 0
        fi
    done < <(printf '%s' "$versions_json" | jq -r '[.versions[][] | select(test("^[0-9]+\\.[0-9]+(\\.[0-9]+)?$"))] | unique | sort_by(split(".") | map(tonumber)) | reverse[]')

    return 1
}

prompt_minecraft_version() {
    local latest_version prompt_default prompt_label
    if [ "$SERVER_TYPE" = "paper" ]; then
        latest_version=$(get_latest_paper_version || true)
    fi
    if [ -z "$latest_version" ]; then
        latest_version=$(get_latest_release_version || true)
    fi
    if is_valid_minecraft_version "$latest_version"; then
        prompt_default="$latest_version"
        prompt_label="latest"
    elif is_valid_minecraft_version "$MC_VERSION"; then
        prompt_default="$MC_VERSION"
        prompt_label="saved"
    else
        prompt_default="1.21.4"
        prompt_label="default"
        if [ -n "$MC_VERSION" ]; then
            MC_VERSION=""
            save_state
        fi
    fi
    while true; do
        printf '\nMinecraft version [%s=%s, press ENTER for %s]: ' "$prompt_label" "$prompt_default" "$prompt_default"
        read -r requested_version || requested_version=""
        if [ -z "$requested_version" ]; then
            MC_VERSION="$prompt_default"
            return
        fi
        if is_valid_minecraft_version "$requested_version"; then
            MC_VERSION="$requested_version"
            return
        fi
        cecho "33" "Enter a release version such as 26.4.1 or 1.21.11."
    done
}

prompt_ram() {
    local default_value="${1:-2}"
    while true; do
        printf '\nRAM in GB [%s]: ' "$default_value"
        read -r requested_ram || requested_ram=""
        if [ -z "$requested_ram" ]; then
            RAM_GB="$default_value"
            return
        fi
        if [[ "$requested_ram" =~ ^[0-9]+$ ]] && [ "$requested_ram" -ge 1 ] && [ "$requested_ram" -le 16 ]; then
            RAM_GB="$requested_ram"
            return
        fi
        cecho "33" "Enter a whole number between 1 and 16."
    done
}

get_memory_flags() {
    local max_mb min_mb
    max_mb=$((RAM_GB * 1024))
    min_mb=$((max_mb / 2))
    if [ "$min_mb" -lt 512 ]; then
        min_mb=512
    fi
    printf '%s %s' "$min_mb" "$max_mb"
}

write_start_script() {
    local min_mb max_mb java_bin
    read -r min_mb max_mb <<< "$(get_memory_flags)"
    java_bin="$(java_bin_for "$JAVA_MAJOR")"

cat > "$START_SCRIPT" <<EOF
#!/data/data/com.termux/files/usr/bin/bash
set -e
BASE_DIR="\$HOME/cellhasher-mc"
SERVER_DIR="\$BASE_DIR/server"
SERVER_TYPE_VALUE="${SERVER_TYPE}"
MC_VERSION_VALUE="${MC_VERSION}"
SERVER_JAR="${SERVER_JAR}"
MIN_MB="${min_mb}"
MAX_MB="${max_mb}"
JAVA_REQUIRED="${JAVA_MAJOR}"
JAVA_BIN="${java_bin}"

get_start_ip() {
    local ip_addr
    ip_addr=\$(ip addr show wlan0 2>/dev/null | awk '/inet / {print \$2}' | cut -d/ -f1 | head -n1)
    if [ -z "\$ip_addr" ]; then
        ip_addr=\$(ip route 2>/dev/null | awk '/src/ {print \$NF}' | head -n1)
    fi
    if [ -z "\$ip_addr" ]; then
        ip_addr="Unknown"
    fi
    printf '%s' "\$ip_addr"
}

get_java_major_version() {
    local version_line version_token major
    version_line=\$("\$JAVA_BIN" -version 2>&1 | head -n1)
    version_token=\$(printf '%s' "\$version_line" | sed -n 's/.*version "\(.*\)".*/\1/p')
    if [ -z "\$version_token" ]; then
        return 1
    fi
    major=\$(printf '%s' "\$version_token" | cut -d. -f1)
    if [ "\$major" = "1" ]; then
        major=\$(printf '%s' "\$version_token" | cut -d. -f2)
    fi
    if ! printf '%s' "\$major" | grep -Eq '^[0-9]+$'; then
        return 1
    fi
    printf '%s' "\$major"
}

if [ ! -f "\$SERVER_DIR/\$SERVER_JAR" ]; then
    echo "Server jar not found: \$SERVER_DIR/\$SERVER_JAR"
    exit 1
fi

if ! command -v "\$JAVA_BIN" >/dev/null 2>&1; then
    echo "Java \$JAVA_REQUIRED is not installed in Termux."
    echo "Run the install step again to install openjdk-\$JAVA_REQUIRED."
    exit 1
fi

cd "\$SERVER_DIR"
SERVER_IP="\$(get_start_ip)"
JAVA_MAJOR="\$(get_java_major_version || true)"
if [ -n "\$JAVA_MAJOR" ] && [ "\$JAVA_MAJOR" -lt "\$JAVA_REQUIRED" ]; then
    echo "Java \$JAVA_REQUIRED or newer is required to run Minecraft \$MC_VERSION_VALUE."
    echo "Current Java major version: \$JAVA_MAJOR"
    echo "Run the install step again to install openjdk-\$JAVA_REQUIRED."
    exit 1
fi
if [ "\$SERVER_TYPE_VALUE" = "vanilla" ] && ! printf '%s' "\$MC_VERSION_VALUE" | grep -Eq '^(1|[2-9][0-9])\\.[0-9]+(\\.[0-9]+)?$'; then
    echo "Saved Minecraft version looks invalid for Vanilla: \$MC_VERSION_VALUE"
    echo "Reinstall the server and pick a release version such as 26.4.1 or 1.21.11."
    exit 1
fi
echo "Starting ${SERVER_TYPE} ${MC_VERSION} with -Xms\${MIN_MB}M -Xmx\${MAX_MB}M"
echo "Connect to: \${SERVER_IP}:25565"
"\$JAVA_BIN" -Xms\${MIN_MB}M -Xmx\${MAX_MB}M -jar "\$SERVER_JAR" nogui
EOF
    chmod +x "$START_SCRIPT"
}

verify_server_jar() {
    local jar_path="$1"

    if [ ! -f "$jar_path" ]; then
        cecho "31" "Server jar is missing: $jar_path"
        return 1
    fi

    if ! unzip -tq "$jar_path" >/dev/null 2>&1; then
        cecho "31" "Downloaded server jar is invalid or incomplete."
        return 1
    fi
}

apply_mobile_tuning() {
    if [ -f "$SERVER_DIR/server.properties" ]; then
        sed -i 's/^view-distance=.*/view-distance=6/' "$SERVER_DIR/server.properties" 2>/dev/null || true
        sed -i 's/^simulation-distance=.*/simulation-distance=4/' "$SERVER_DIR/server.properties" 2>/dev/null || true
        sed -i 's/^max-players=.*/max-players=5/' "$SERVER_DIR/server.properties" 2>/dev/null || true
        sed -i 's/^motd=.*/motd=Cellhasher Android Server/' "$SERVER_DIR/server.properties" 2>/dev/null || true
        if grep -q '^pause-when-empty-seconds=' "$SERVER_DIR/server.properties" 2>/dev/null; then
            sed -i 's/^pause-when-empty-seconds=.*/pause-when-empty-seconds=-1/' "$SERVER_DIR/server.properties" 2>/dev/null || true
        else
            printf '\npause-when-empty-seconds=-1\n' >> "$SERVER_DIR/server.properties"
        fi
    fi
}

accept_eula() {
    cd "$SERVER_DIR"
    "$JAVA_BIN" -Xms512M -Xmx1024M -jar "$SERVER_JAR" nogui >/dev/null 2>&1 || true
    if [ -f "$SERVER_DIR/eula.txt" ]; then
        sed -i 's/eula=false/eula=true/' "$SERVER_DIR/eula.txt"
    else
        echo "eula=true" > "$SERVER_DIR/eula.txt"
    fi
    apply_mobile_tuning
}

install_paper() {
    local builds_json build_json download_url build_channel expected_sha256
    SERVER_JAR="server.jar"

    cecho "36" "Installing Paper ${MC_VERSION}"
    builds_json=$(curl -fsSL -H "User-Agent: $USER_AGENT" "https://fill.papermc.io/v3/projects/paper/versions/${MC_VERSION}/builds")
    build_json=$(printf '%s' "$builds_json" | jq -c 'sort_by(.id) | reverse | first(.[] | select(.channel == "STABLE" and .downloads."server:default".url != null)) // empty')
    build_channel="STABLE"

    if [ -z "$build_json" ]; then
        build_json=$(printf '%s' "$builds_json" | jq -c 'sort_by(.id) | reverse | first(.[] | select(.downloads."server:default".url != null)) // empty')
        build_channel=$(printf '%s' "$build_json" | jq -r '.channel // empty')
    fi
    download_url=$(printf '%s' "$build_json" | jq -r '.downloads."server:default".url // empty')
    expected_sha256=$(printf '%s' "$build_json" | jq -r '.downloads."server:default".checksums.sha256 // empty')

    if [ -z "$download_url" ]; then
        cecho "31" "No Paper build found for ${MC_VERSION}."
        return 1
    fi

    if [ "$build_channel" != "STABLE" ]; then
        cecho "33" "No stable Paper build found for ${MC_VERSION}; using latest ${build_channel} build instead."
    fi

    rm -f "$SERVER_DIR/$SERVER_JAR"
    curl -fL -o "$SERVER_DIR/$SERVER_JAR" "$download_url" || return 1
    verify_download_checksum sha256 "$SERVER_DIR/$SERVER_JAR" "$expected_sha256"
}

install_vanilla() {
    local manifest_json version_json_url version_json download_url expected_sha1
    SERVER_JAR="server.jar"

    cecho "36" "Installing Vanilla ${MC_VERSION}"
    manifest_json=$(fetch_minecraft_version_manifest) || return 1
    version_json_url=$(printf '%s' "$manifest_json" | jq -r --arg version "$MC_VERSION" '.versions[] | select(.id == $version) | .url' | head -n1)

    if [ -z "$version_json_url" ]; then
        cecho "31" "Minecraft version ${MC_VERSION} was not found in the Mojang manifest."
        return 1
    fi

    version_json=$(curl -fsSL "$version_json_url")
    download_url=$(printf '%s' "$version_json" | jq -r '.downloads.server.url // empty')
    expected_sha1=$(printf '%s' "$version_json" | jq -r '.downloads.server.sha1 // empty')

    if [ -z "$download_url" ]; then
        cecho "31" "No official server download found for ${MC_VERSION}."
        return 1
    fi

    rm -f "$SERVER_DIR/$SERVER_JAR"
    curl -fL -o "$SERVER_DIR/$SERVER_JAR" "$download_url" || return 1
    # Mojang publishes SHA-1 for its server jars, fetched over HTTPS from its own manifest.
    verify_download_checksum sha1 "$SERVER_DIR/$SERVER_JAR" "$expected_sha1"
}

install_fabric() {
    local loader_version installer_version fabric_url
    SERVER_JAR="server.jar"

    cecho "36" "Installing Fabric ${MC_VERSION}"
    loader_version=$(curl -fsSL "https://meta.fabricmc.net/v2/versions/loader/${MC_VERSION}" | jq -r '.[0].loader.version // empty')
    installer_version=$(curl -fsSL "https://meta.fabricmc.net/v2/versions/installer" | jq -r '.[0].version // empty')

    if [ -z "$loader_version" ] || [ -z "$installer_version" ]; then
        cecho "31" "Could not resolve Fabric loader or installer for ${MC_VERSION}."
        return 1
    fi

    fabric_url="https://meta.fabricmc.net/v2/versions/loader/${MC_VERSION}/${loader_version}/${installer_version}/server/jar"
    rm -f "$SERVER_DIR/$SERVER_JAR"
    curl -fL -o "$SERVER_DIR/$SERVER_JAR" "$fabric_url"
}

install_bukkit() {
    local buildtools_jar output_jar
    SERVER_JAR="server.jar"
    buildtools_jar="$BASE_DIR/BuildTools.jar"
    output_jar="$BASE_DIR/craftbukkit-${MC_VERSION}.jar"

    cecho "36" "Installing Bukkit ${MC_VERSION}"
    cecho "33" "CraftBukkit build generation is much slower than Paper or Vanilla on Android."
    curl -fL -o "$buildtools_jar" "https://hub.spigotmc.org/jenkins/job/BuildTools/lastSuccessfulBuild/artifact/target/BuildTools.jar"

    cd "$BASE_DIR"
    rm -f "$output_jar"
    "$JAVA_BIN" -jar "$buildtools_jar" --rev "$MC_VERSION" --compile craftbukkit

    if [ ! -f "$output_jar" ]; then
        cecho "31" "BuildTools did not produce $output_jar"
        return 1
    fi

    rm -f "$SERVER_DIR/$SERVER_JAR"
    cp "$output_jar" "$SERVER_DIR/$SERVER_JAR"
}

server_level_name() {
    # The world folder the server uses (level-name in server.properties), "world" when unset or unsafe.
    local level
    level=$(sed -n 's/^level-name=//p' "$1/server.properties" 2>/dev/null | head -n1 | tr -d '\r')
    case "$level" in
        ""|.|..|*/*) level="world" ;;
    esac
    printf '%s' "$level"
}

carry_over_server_data() {
    # carry_over_server_data <old dir> <new dir> <same type 0|1>
    # Moves worlds, settings and player lists from the old server into the new one. With the same
    # server software it also keeps plugins, mods and their configs; only the new jar and the
    # files Paper/Fabric generate for that jar (libraries, versions, cache) come from the new install.
    local from="$1" to="$2" same_type="$3" level item name
    level="$(server_level_name "$from")"
    for item in "$level" "${level}_nether" "${level}_the_end" server.properties ops.json whitelist.json \
                banned-players.json banned-ips.json usercache.json; do
        [ -e "$from/$item" ] || continue
        rm -rf "${to:?}/$item"
        mv "$from/$item" "$to/$item" || return 1
    done
    [ "$same_type" = "1" ] || return 0
    for item in "$from"/* "$from"/.[!.]*; do
        [ -e "$item" ] || continue
        name="$(basename "$item")"
        case "$name" in
            "$SERVER_JAR"|eula.txt|libraries|versions|cache|logs|.fabric) continue ;;
        esac
        rm -rf "${to:?}/$name"
        mv "$item" "$to/$name" || return 1
    done
}

install_server() {
    local live_server_dir temp_server_dir backup_server_dir previous_server_dir install_ok
    local old_type old_version keep_data answer same_type item
    old_type="$SERVER_TYPE"
    old_version="$MC_VERSION"
    ensure_packages
    prompt_server_type || return 1
    prompt_minecraft_version
    prompt_ram "$RAM_GB"

    live_server_dir="$BASE_DIR/server"
    temp_server_dir="$BASE_DIR/server.installing"
    backup_server_dir="$BASE_DIR/server.backup"
    previous_server_dir="$BASE_DIR/server.previous"
    install_ok=0

    keep_data=0
    if [ -d "$live_server_dir/$(server_level_name "$live_server_dir")" ] || [ -f "$live_server_dir/server.properties" ]; then
        printf '\nKeep the existing world, settings and player lists? [Y/n]: '
        read -r answer || answer=""
        if [ -z "$answer" ] || [[ "$answer" =~ ^[Yy]$ ]]; then
            keep_data=1
        else
            cecho "33" "The new server starts with a fresh world; the old one stays in $previous_server_dir."
        fi
        if [ "$keep_data" -eq 1 ] && is_valid_minecraft_version "$old_version" && version_is_older "$MC_VERSION" "$old_version"; then
            cecho "33" "Minecraft ${MC_VERSION} is older than ${old_version}. A world saved by a newer version"
            cecho "33" "may not load, or may break, on an older one. A copy stays in $previous_server_dir."
            printf 'Install the older version anyway? [y/N]: '
            read -r answer || answer=""
            if ! [[ "$answer" =~ ^[Yy]$ ]]; then
                cecho "33" "Cancelled; the server was not changed."
                return 1
            fi
        fi
    fi
    same_type=0
    [ "$old_type" = "$SERVER_TYPE" ] && same_type=1

    ensure_java "$(java_major_for_version "$MC_VERSION")" || return 1

    rm -rf "$temp_server_dir" "$backup_server_dir"
    mkdir -p "$temp_server_dir"
    SERVER_DIR="$temp_server_dir"

    case "$SERVER_TYPE" in
        paper) install_paper || true ;;
        vanilla) install_vanilla || true ;;
        fabric) install_fabric || true ;;
        bukkit) install_bukkit || true ;;
        *)
            cecho "31" "Unsupported server type: $SERVER_TYPE"
            SERVER_DIR="$live_server_dir"
            rm -rf "$temp_server_dir"
            return 1
            ;;
    esac

    if verify_server_jar "$SERVER_DIR/$SERVER_JAR" && accept_eula; then
        install_ok=1
    fi

    if [ "$install_ok" -ne 1 ]; then
        SERVER_DIR="$live_server_dir"
        rm -rf "$temp_server_dir"
        cecho "31" "Server installation failed."
        return 1
    fi

    if [ -d "$live_server_dir" ]; then
        mv "$live_server_dir" "$backup_server_dir"
    fi
    if ! mv "$temp_server_dir" "$live_server_dir"; then
        SERVER_DIR="$live_server_dir"
        rm -rf "$temp_server_dir"
        if [ -d "$backup_server_dir" ]; then
            mv "$backup_server_dir" "$live_server_dir" 2>/dev/null || true
        fi
        cecho "31" "Could not finalize server installation."
        return 1
    fi

    SERVER_DIR="$live_server_dir"
    if [ -d "$backup_server_dir" ]; then
        if [ "$keep_data" -eq 1 ] && ! carry_over_server_data "$backup_server_dir" "$live_server_dir" "$same_type"; then
            # Put everything back as it was: the old server returns whole, the new install is dropped.
            cecho "31" "Could not move the world into the new server; restoring the old server."
            for item in "$live_server_dir"/* "$live_server_dir"/.[!.]*; do
                [ -e "$item" ] || continue
                [ -e "$backup_server_dir/$(basename "$item")" ] || mv "$item" "$backup_server_dir/" 2>/dev/null || true
            done
            rm -rf "$live_server_dir"
            mv "$backup_server_dir" "$live_server_dir"
            return 1
        fi
        # What was not carried over (old jar, a fresh-world install's old world, other software's
        # plugins) stays one install back, so nothing a reinstall replaces is lost for good.
        rm -rf "$previous_server_dir"
        mv "$backup_server_dir" "$previous_server_dir"
        cecho "36" "Files of the previous install that were not carried over are in $previous_server_dir."
    fi

    write_start_script
    save_state

    cecho "32" "Server installed."
    cecho "32" "Type: ${SERVER_TYPE}"
    cecho "32" "Version: ${MC_VERSION}"
    cecho "32" "RAM: ${RAM_GB} GB"
}

addon_dir_for_server() {
    case "$SERVER_TYPE" in
        fabric) printf '%s' "$SERVER_DIR/mods" ;;
        paper|bukkit) printf '%s' "$SERVER_DIR/plugins" ;;
        *) printf '%s' "" ;;
    esac
}

modrinth_loader_candidates() {
    case "$SERVER_TYPE" in
        fabric) echo "fabric quilt" ;;
        paper) echo "paper purpur bukkit spigot" ;;
        bukkit) echo "bukkit spigot paper purpur" ;;
        *) echo "" ;;
    esac
}

resolve_modrinth_url() {
    local input_url="$1"
    local slug version_id api_url candidate response resolved_url

    if [[ "$input_url" =~ ^https://cdn\.modrinth\.com/ ]]; then
        printf '%s' "$input_url"
        return 0
    fi

    if [[ "$input_url" =~ modrinth\.com/.*/version/([^/?#]+) ]]; then
        version_id="${BASH_REMATCH[1]}"
        resolved_url=$(curl -fsSL "https://api.modrinth.com/v2/version/${version_id}" | jq -r 'first(.files[] | select(.primary == true) | .url) // first(.files[]?.url) // empty')
        if [ -n "$resolved_url" ]; then
            printf '%s' "$resolved_url"
            return 0
        fi
    fi

    if [[ "$input_url" =~ modrinth\.com/(mod|plugin)/([^/?#]+) ]]; then
        slug="${BASH_REMATCH[2]}"
    fi

    if [ -z "$slug" ]; then
        return 1
    fi

    for candidate in $(modrinth_loader_candidates); do
        api_url="https://api.modrinth.com/v2/project/${slug}/version?loaders=%5B%22${candidate}%22%5D&game_versions=%5B%22${MC_VERSION}%22%5D"
        response=$(curl -fsSL "$api_url" || true)
        resolved_url=$(printf '%s' "$response" | jq -r '.[0].files | (first(map(select(.primary == true))) // .[0]) | .url // empty' 2>/dev/null || true)
        if [ -n "$resolved_url" ]; then
            printf '%s' "$resolved_url"
            return 0
        fi
    done

    return 1
}

resolve_curseforge_url() {
    local input_url="$1"
    local prefix file_id

    if [[ "$input_url" =~ ^https://(mediafilez|edge)\.forgecdn\.net/ ]]; then
        printf '%s' "$input_url"
        return 0
    fi

    if [[ "$input_url" =~ ^https://www\.curseforge\.com/.*/download/([0-9]+)/file/?$ ]]; then
        printf '%s' "$input_url"
        return 0
    fi

    if [[ "$input_url" =~ ^https://www\.curseforge\.com/.*/download/([0-9]+)/?$ ]]; then
        printf '%s/file' "$input_url"
        return 0
    fi

    if [[ "$input_url" =~ ^(https://www\.curseforge\.com/.*/files)/([0-9]+)/?.*$ ]]; then
        prefix="${BASH_REMATCH[1]}"
        file_id="${BASH_REMATCH[2]}"
        printf '%s/download/%s/file' "${prefix%/files}" "$file_id"
        return 0
    fi

    return 1
}

download_addon() {
    local source_url="$1"
    local target_dir="$2"
    local tmp_file effective_url filename

    mkdir -p "$target_dir"
    tmp_file=$(mktemp)
    effective_url=$(curl -fL -sS -o "$tmp_file" -w '%{url_effective}' "$source_url")
    filename=$(basename "${effective_url%%\?*}")

    if [ -z "$filename" ] || [ "$filename" = "file" ]; then
        rm -f "$tmp_file"
        cecho "31" "Could not determine filename for $source_url"
        return 1
    fi

    mv "$tmp_file" "$target_dir/$filename"
    cecho "32" "Installed: $filename"
}

install_addons() {
    load_state
    local target_dir raw_input token resolved_url

    if [ -z "$SERVER_TYPE" ] || [ ! -f "$SERVER_DIR/$SERVER_JAR" ]; then
        cecho "31" "Install a server first."
        return 1
    fi

    target_dir=$(addon_dir_for_server)
    if [ -z "$target_dir" ]; then
        cecho "31" "Vanilla does not support server mods/plugins here. Use Fabric, Paper, or Bukkit instead."
        return 1
    fi

    clear
    line
    echo "Add-on installer"
    line
    echo "Paste one or more Modrinth or CurseForge links."
    echo "Modrinth project URLs work."
    echo "CurseForge needs a file page or direct download URL."
    echo "Examples:"
    echo "  https://modrinth.com/mod/fabric-api"
    echo "  https://www.curseforge.com/minecraft/mc-mods/example/files/1234567"
    printf '\nLinks (space separated): '
    read -r raw_input || raw_input=""

    if [ -z "$raw_input" ]; then
        return 0
    fi

    for token in $raw_input; do
        resolved_url=""

        if [[ "$token" == *"modrinth.com"* ]] || [[ "$token" == https://cdn.modrinth.com/* ]]; then
            resolved_url=$(resolve_modrinth_url "$token" || true)
        elif [[ "$token" == *"curseforge.com"* ]] || [[ "$token" == https://mediafilez.forgecdn.net/* ]] || [[ "$token" == https://edge.forgecdn.net/* ]]; then
            resolved_url=$(resolve_curseforge_url "$token" || true)
        else
            cecho "31" "Unsupported source: $token"
            continue
        fi

        if [ -z "$resolved_url" ]; then
            cecho "31" "Could not resolve a download URL for: $token"
            continue
        fi

        download_addon "$resolved_url" "$target_dir" || true
    done
}

install_playit() {
    local arch asset_name asset_url release_json release_tag

    mkdir -p "$PLAYIT_DIR"
    arch=$(uname -m)
    release_json=$(curl -fsSL -A "$USER_AGENT" "https://api.github.com/repos/playit-cloud/playit-agent/releases/latest")
    release_tag=$(printf '%s' "$release_json" | jq -r '.tag_name // empty' | sed 's/^v//')

    case "$arch" in
        aarch64|arm64) asset_name="playit-linux-aarch64" ;;
        armv7l|armv8l) asset_name="playit-linux-armv7" ;;
        x86_64) asset_name="playit-linux-amd64" ;;
        *)
            cecho "31" "Unsupported CPU architecture: $arch"
            return 1
            ;;
    esac

    asset_url=$(printf '%s' "$release_json" | jq -r --arg name "$asset_name" '.assets[] | select(.name == $name) | .browser_download_url' | head -n1)
    if [ -z "$asset_url" ]; then
        cecho "31" "Could not find a Playit release asset for $asset_name"
        return 1
    fi

    curl -fL -o "$PLAYIT_DIR/playit" "$asset_url"
    chmod +x "$PLAYIT_DIR/playit"

    if [ -n "$release_tag" ]; then
        printf '%s' "$release_tag" > "$PLAYIT_VERSION_FILE"
    fi

    cecho "32" "Playit installed."
}

playit_get_secret_key() {
    if [ ! -f "$PLAYIT_CONFIG_FILE" ]; then
        return 1
    fi
    awk -F= '/secret_key/ {gsub(/["[:space:]]/, "", $2); print $2; exit}' "$PLAYIT_CONFIG_FILE"
}

playit_write_secret_config() {
    local secret_key="$1"
    mkdir -p "$PLAYIT_DIR"
    cat > "$PLAYIT_CONFIG_FILE" <<EOF
secret_key = "$secret_key"
EOF
    chmod 600 "$PLAYIT_CONFIG_FILE" 2>/dev/null || true
    printf '%s' "$secret_key" > "$PLAYIT_SECRET_FILE"
    chmod 600 "$PLAYIT_SECRET_FILE" 2>/dev/null || true
}

playit_get_agent_version() {
    local version_text

    version_text=$(cat "$PLAYIT_VERSION_FILE" 2>/dev/null || true)
    if [ -n "$version_text" ]; then
        printf '%s' "$version_text"
        return 0
    fi

    if [ -x "$PLAYIT_DIR/playit" ]; then
        version_text=$("$PLAYIT_DIR/playit" --version 2>/dev/null | grep -Eo '[0-9]+\.[0-9]+\.[0-9]+' | head -n1)
        if [ -n "$version_text" ]; then
            printf '%s' "$version_text" > "$PLAYIT_VERSION_FILE"
            printf '%s' "$version_text"
            return 0
        fi
    fi

    return 1
}

playit_has_secret() {
    [ -n "$(playit_get_secret_key 2>/dev/null || true)" ]
}

playit_api_post() {
    local endpoint="$1"
    local auth_header="$2"
    local payload="$3"
    local response_file

    response_file=$(mktemp)

    if [ -n "$auth_header" ]; then
        if ! curl -sS -A "$USER_AGENT" -H "Authorization: $auth_header" -H "Content-Type: application/json" -d "$payload" "$PLAYIT_API_BASE/$endpoint" > "$response_file"; then
            rm -f "$response_file"
            return 1
        fi
    else
        if ! curl -sS -A "$USER_AGENT" -H "Content-Type: application/json" -d "$payload" "$PLAYIT_API_BASE/$endpoint" > "$response_file"; then
            rm -f "$response_file"
            return 1
        fi
    fi

    cat "$response_file"
    rm -f "$response_file"
}

playit_connectivity_check() {
    if ! curl -sS -I --connect-timeout 10 https://api.playit.gg >/dev/null 2>&1; then
        cecho "31" "Cannot reach api.playit.gg from Termux right now."
        return 1
    fi
}

playit_claim_code_from_log() {
    grep -ao 'https://playit.gg/claim/[A-Za-z0-9]\{10\}' "$PLAYIT_AGENT_BOOT_LOG" 2>/dev/null | tail -n1 | awk -F/ '{print $NF}' | tr '[:upper:]' '[:lower:]'
}

playit_start_boot_agent() {
    rm -f "$PLAYIT_AGENT_BOOT_LOG"
    cd "$PLAYIT_DIR"
    "$PLAYIT_DIR/playit" -s --secret_path "$PLAYIT_CONFIG_FILE" > "$PLAYIT_AGENT_BOOT_LOG" 2>&1 &
    echo $!
}

playit_stop_boot_agent() {
    local pid="$1"
    if [ -n "$pid" ]; then
        kill "$pid" 2>/dev/null || true
        wait "$pid" 2>/dev/null || true
    fi
}

playit_auto_claim_secret() {
    local boot_pid claim_code guest_json session_key agent_version details_json setup_json accept_json exchange_json secret_key attempt

    playit_connectivity_check || return 1

    if [ ! -x "$PLAYIT_DIR/playit" ]; then
        cecho "31" "Playit is not installed."
        return 1
    fi

    agent_version=$(playit_get_agent_version || true)
    if [ -z "$agent_version" ]; then
        cecho "31" "Could not determine the Playit agent version."
        return 1
    fi

    boot_pid=$(playit_start_boot_agent)
    claim_code=""

    for attempt in $(seq 1 60); do
        claim_code=$(playit_claim_code_from_log || true)
        if [ -n "$claim_code" ]; then
            break
        fi
        sleep 1
    done

    if [ -z "$claim_code" ]; then
        playit_stop_boot_agent "$boot_pid"
        cecho "31" "Could not read a Playit claim code from the agent."
        [ -f "$PLAYIT_AGENT_BOOT_LOG" ] && tail -n 20 "$PLAYIT_AGENT_BOOT_LOG"
        return 1
    fi

    guest_json=$(playit_api_post "login/create/guest" "" "{}" || true)
    session_key=$(printf '%s' "$guest_json" | jq -r '.data.session_key // empty' 2>/dev/null)
    if [ -z "$session_key" ]; then
        playit_stop_boot_agent "$boot_pid"
        cecho "31" "Playit guest-session creation failed."
        printf '%s\n' "$guest_json"
        return 1
    fi

    for attempt in $(seq 1 60); do
        details_json=$(playit_api_post "claim/details" "bearer $session_key" "{\"code\":\"$claim_code\",\"agent_type\":\"self-managed\",\"version\":\"$agent_version\"}" || true)
        if [ "$(printf '%s' "$details_json" | jq -r '.status // empty' 2>/dev/null)" = "success" ]; then
            break
        fi
        if [ "$(printf '%s' "$details_json" | jq -r '.data // empty' 2>/dev/null)" != "WaitingForAgent" ]; then
            playit_stop_boot_agent "$boot_pid"
            cecho "31" "Playit claim/details failed."
            printf '%s\n' "$details_json"
            return 1
        fi
        sleep 1
    done

    setup_json=$(playit_api_post "claim/setup" "bearer $session_key" "{\"code\":\"$claim_code\",\"agent_type\":\"self-managed\",\"version\":\"$agent_version\"}" || true)
    if [ "$(printf '%s' "$setup_json" | jq -r '.status // empty' 2>/dev/null)" != "success" ]; then
        playit_stop_boot_agent "$boot_pid"
        cecho "31" "Playit claim/setup failed."
        printf '%s\n' "$setup_json"
        return 1
    fi

    accept_json=$(playit_api_post "claim/accept" "bearer $session_key" "{\"code\":\"$claim_code\",\"name\":\"cellhasher-${claim_code:0:4}\",\"agent_type\":\"self-managed\"}" || true)
    if [ "$(printf '%s' "$accept_json" | jq -r '.status // empty' 2>/dev/null)" != "success" ]; then
        playit_stop_boot_agent "$boot_pid"
        cecho "31" "Playit claim/accept failed."
        printf '%s\n' "$accept_json"
        return 1
    fi

    secret_key=""
    for attempt in $(seq 1 30); do
        exchange_json=$(playit_api_post "claim/exchange" "bearer $session_key" "{\"code\":\"$claim_code\"}" || true)
        secret_key=$(printf '%s' "$exchange_json" | jq -r '.data.secret_key // empty' 2>/dev/null)
        if [ -n "$secret_key" ]; then
            break
        fi
        if [ "$(printf '%s' "$exchange_json" | jq -r '.data // empty' 2>/dev/null)" != "NotAccepted" ]; then
            playit_stop_boot_agent "$boot_pid"
            cecho "31" "Playit claim/exchange failed."
            printf '%s\n' "$exchange_json"
            return 1
        fi
        sleep 1
    done

    playit_stop_boot_agent "$boot_pid"

    if [ -z "$secret_key" ]; then
        cecho "31" "Playit claim/exchange returned no secret key."
        return 1
    fi

    playit_write_secret_config "$secret_key"
    cecho "32" "Playit claimed successfully."
}

playit_get_agent_id() {
    local secret_key agent_json

    secret_key=$(playit_get_secret_key || true)
    if [ -z "$secret_key" ]; then
        return 1
    fi

    agent_json=$(playit_api_post "agents/rundata" "agent-key $secret_key" "{}" || true)
    printf '%s' "$agent_json" | jq -r '.data.agent_id // empty' 2>/dev/null
}

playit_ensure_tunnel() {
    local port="${1:-25565}"
    local protocol="${2:-tcp}"
    local secret_key agent_id tunnels_json existing_id tunnel_budget create_payload create_json

    secret_key=$(playit_get_secret_key || true)
    if [ -z "$secret_key" ]; then
        cecho "31" "No Playit secret key is configured."
        return 1
    fi

    agent_id=$(playit_get_agent_id || true)
    if [ -z "$agent_id" ]; then
        cecho "31" "Could not retrieve the Playit agent ID."
        return 1
    fi

    tunnels_json=$(playit_api_post "tunnels/list" "agent-key $secret_key" "{\"agent_id\":\"$agent_id\"}" || true)
    existing_id=$(printf '%s' "$tunnels_json" | jq -r --arg p "$port" --arg proto "$protocol" '.data.tunnels[]? | select((.origin.data.local_port|tostring) == $p and .port_type == $proto) | .id' 2>/dev/null | head -n1)
    if [ -n "$existing_id" ]; then
        cecho "32" "Playit tunnel already exists for port $port."
        return 0
    fi

    tunnel_budget=$(printf '%s' "$tunnels_json" | jq -r '[.data.tunnels[]? | .port_count] | add // 0' 2>/dev/null)
    if [ -n "$tunnel_budget" ] && [ "$tunnel_budget" -ge 4 ]; then
        cecho "33" "Playit tunnel limit reached."
        return 1
    fi

    create_payload=$(cat <<EOF
{"name":"minecraft-java-$(date +%s)","tunnel_type":"minecraft-java","port_type":"$protocol","port_count":1,"enabled":true,"origin":{"type":"agent","data":{"agent_id":"$agent_id","local_ip":"127.0.0.1","local_port":$port}}}
EOF
)

    create_json=$(playit_api_post "tunnels/create" "agent-key $secret_key" "$create_payload" || true)
    if [ "$(printf '%s' "$create_json" | jq -r '.status // empty' 2>/dev/null)" = "success" ]; then
        cecho "32" "Playit tunnel created for port $port."
        return 0
    fi

    cecho "31" "Failed to create the Playit tunnel."
    printf '%s\n' "$create_json"
    return 1
}

playit_is_running() {
    local pid

    if [ ! -f "$PLAYIT_PID_FILE" ]; then
        return 1
    fi

    pid=$(cat "$PLAYIT_PID_FILE" 2>/dev/null || true)
    if [ -z "$pid" ]; then
        rm -f "$PLAYIT_PID_FILE"
        return 1
    fi

    if kill -0 "$pid" 2>/dev/null; then
        return 0
    fi

    rm -f "$PLAYIT_PID_FILE"
    return 1
}

playit_get_endpoint() {
    local secret_key agent_id tunnels_json endpoint

    secret_key=$(playit_get_secret_key || true)
    if [ -z "$secret_key" ]; then
        return 1
    fi

    agent_id=$(playit_get_agent_id || true)
    if [ -z "$agent_id" ]; then
        return 1
    fi

    tunnels_json=$(playit_api_post "tunnels/list" "agent-key $secret_key" "{\"agent_id\":\"$agent_id\"}" || true)
    endpoint=$(printf '%s' "$tunnels_json" | jq -r '
        .data.tunnels[]?
        | select((.origin.data.local_port|tostring) == "25565")
        | (
            .assigned_domain // .domain // .tunnel_domain // .hostname // .public_host // .host // empty
          ) as $host
        | (
            .assigned_port // .port // .public_port // .external_port // empty
          ) as $port
        | if ($host | tostring | length) > 0 and ($port | tostring | length) > 0 then
            "\($host):\($port)"
          elif ($host | tostring | length) > 0 then
            $host
          else
            empty
          end
    ' 2>/dev/null | head -n1)

    if [ -n "$endpoint" ]; then
        printf '%s' "$endpoint"
        return 0
    fi

    return 1
}

playit_status() {
    local secret_key agent_version agent_id endpoint

    clear
    line
    echo "Playit status"
    line

    if [ -x "$PLAYIT_DIR/playit" ]; then
        echo "Binary : installed"
    else
        echo "Binary : not installed"
    fi

    if playit_has_secret; then
        echo "Config : ready"
    else
        echo "Config : not ready"
    fi

    agent_version=$(playit_get_agent_version || true)
    if [ -n "$agent_version" ]; then
        echo "Version: $agent_version"
    else
        echo "Version: unknown"
    fi

    secret_key=$(playit_get_secret_key || true)
    if [ -n "$secret_key" ]; then
        echo "Secret : saved"
        agent_id=$(playit_get_agent_id || true)
        if [ -n "$agent_id" ]; then
            echo "Agent  : $agent_id"
        fi
        endpoint=$(playit_get_endpoint || true)
        if [ -n "$endpoint" ]; then
            echo "Tunnel : $endpoint"
        fi
    else
        echo "Secret : not saved"
    fi

    if playit_is_running; then
        echo "State  : running (PID $(cat "$PLAYIT_PID_FILE"))"
    else
        echo "State  : stopped"
    fi

    if [ -f "$PLAYIT_LOG_FILE" ]; then
        printf '\nRecent log:\n'
        tail -n 12 "$PLAYIT_LOG_FILE" 2>/dev/null || true
    fi
}

link_playit() {
    if [ ! -x "$PLAYIT_DIR/playit" ]; then
        cecho "31" "Install playit first."
        return 1
    fi

    clear
    line
    echo "Link playit"
    line
    echo "The playit agent will run in the foreground now."
    echo "Use the shown URL/code to link the device to your playit account."
    echo "After linking succeeds, press Ctrl+C to return to this menu."
    printf '\nPress ENTER to continue...'
    read -r _ || true

    cd "$PLAYIT_DIR"
    "$PLAYIT_DIR/playit" -s --secret_path "$PLAYIT_CONFIG_FILE" || true
}

prompt_playit_secret_key() {
    local secret_key
    printf '\nEnter Playit secret key (leave blank to skip): '
    read -r -s secret_key || secret_key=""
    printf '\n'

    if [ -z "$secret_key" ]; then
        return 1
    fi

    playit_write_secret_config "$secret_key"
    cecho "32" "Playit secret key saved."
    return 0
}

open_playit_secret_page() {
    clear
    line
    echo "Open Playit secret-key page"
    line
    echo "Opening: $PLAYIT_SECRET_URL"
    echo ""
    echo "If Android asks which browser to use, pick one."
    echo "After copying the key, return to Termux."
    termux-open-url "$PLAYIT_SECRET_URL" 2>/dev/null || am start -a android.intent.action.VIEW -d "$PLAYIT_SECRET_URL" >/dev/null 2>&1 || true
}

auto_setup_playit() {
    clear
    line
    echo "Auto playit setup"
    line
    echo "This mode tries the automatic Playit guest-claim flow first."
    echo "If Playit fails, it falls back to Pinggy automatically."

    if [ ! -x "$PLAYIT_DIR/playit" ]; then
        echo "Installing playit..."
        install_playit || true
    fi

    if [ ! -x "$PLAYIT_DIR/playit" ]; then
        cecho "31" "playit could not be installed."
        return 1
    fi

    if ! playit_has_secret; then
        echo ""
        echo "Trying full automatic Playit claim..."
        if ! playit_auto_claim_secret; then
            cecho "33" "Automatic Playit setup failed."
            cecho "33" "Trying Pinggy fallback instead..."
            auto_setup_pinggy
            return $?
        fi
    fi

    if playit_has_secret; then
        playit_ensure_tunnel 25565 tcp || true
        if ! start_playit_background; then
            cecho "33" "Playit could not stay running."
            cecho "33" "Trying Pinggy fallback instead..."
            auto_setup_pinggy
            return $?
        fi
        cecho "32" "Auto playit setup finished using automatic API mode."
        return 0
    fi
    cecho "31" "Automatic Playit setup could not complete."
    return 1
}

auto_playit_site_only() {
    clear
    line
    echo "Browser-assisted Playit key setup"
    line
    open_playit_secret_page
    printf '\nPress ENTER after you copied the key and returned to Termux...'
    read -r _ || true
    prompt_playit_secret_key
}

pinggy_get_endpoint() {
    local endpoint

    endpoint=$(curl -fsSL "http://127.0.0.1:${PINGGY_API_PORT}/urls" 2>/dev/null | jq -r '.tcp_urls[0] // .urls[0] // empty' 2>/dev/null || true)
    if [ -n "$endpoint" ]; then
        printf '%s' "$endpoint"
        return 0
    fi

    if [ ! -f "$PINGGY_LOG_FILE" ]; then
        return 1
    fi

    grep -ao 'tcp://[^[:space:]]*' "$PINGGY_LOG_FILE" 2>/dev/null | tail -n1
}

pinggy_is_running() {
    local pid

    if [ ! -f "$PINGGY_PID_FILE" ]; then
        return 1
    fi

    pid=$(cat "$PINGGY_PID_FILE" 2>/dev/null || true)
    if [ -z "$pid" ]; then
        rm -f "$PINGGY_PID_FILE"
        return 1
    fi

    if kill -0 "$pid" 2>/dev/null; then
        return 0
    fi

    rm -f "$PINGGY_PID_FILE"
    return 1
}

pinggy_start_background() {
    local ssh_cmd endpoint attempt

    mkdir -p "$PINGGY_DIR"

    if pinggy_is_running; then
        cecho "33" "pinggy is already running."
        return 0
    fi

    ssh_cmd='while true; do yes "" | ssh -p 443 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o NumberOfPasswordPrompts=1 -o ServerAliveInterval=30 -o ServerAliveCountMax=3 -o ExitOnForwardFailure=yes -L'"${PINGGY_API_PORT}"':127.0.0.1:4300 -R0:localhost:25565 tcp@a.pinggy.io; sleep 5; done'

    : > "$PINGGY_LOG_FILE"
    nohup sh -c "$ssh_cmd" > "$PINGGY_LOG_FILE" 2>&1 &
    echo $! > "$PINGGY_PID_FILE"

    endpoint=""
    for attempt in $(seq 1 20); do
        if ! pinggy_is_running; then
            break
        fi
        endpoint=$(pinggy_get_endpoint || true)
        if [ -n "$endpoint" ]; then
            cecho "32" "pinggy started in the background."
            cecho "32" "Public tunnel: $endpoint"
            return 0
        fi
        sleep 1
    done

    cecho "31" "pinggy did not report a tunnel endpoint."
    [ -f "$PINGGY_LOG_FILE" ] && tail -n 20 "$PINGGY_LOG_FILE"
    return 1
}

pinggy_stop() {
    local pid

    if ! pinggy_is_running; then
        cecho "33" "pinggy is not running."
        return 0
    fi

    pid=$(cat "$PINGGY_PID_FILE" 2>/dev/null || true)
    kill "$pid" 2>/dev/null || true
    sleep 1

    if pinggy_is_running; then
        kill -9 "$pid" 2>/dev/null || true
    fi

    rm -f "$PINGGY_PID_FILE"
    cecho "32" "pinggy stopped."
}

pinggy_status() {
    local endpoint

    clear
    line
    echo "Pinggy status"
    line

    if command -v ssh >/dev/null 2>&1; then
        echo "SSH client : installed"
    else
        echo "SSH client : missing"
    fi

    if pinggy_is_running; then
        echo "State      : running (PID $(cat "$PINGGY_PID_FILE"))"
    else
        echo "State      : stopped"
    fi

    endpoint=$(pinggy_get_endpoint || true)
    if [ -n "$endpoint" ]; then
        echo "Tunnel     : $endpoint"
    else
        echo "Tunnel     : not detected yet"
    fi

    if [ -f "$PINGGY_LOG_FILE" ]; then
        printf '\nRecent log:\n'
        tail -n 12 "$PINGGY_LOG_FILE" 2>/dev/null || true
    fi
}

auto_setup_pinggy() {
    clear
    line
    echo "Auto Pinggy setup"
    line
    echo "This mode installs SSH if needed and starts a free TCP tunnel to port 25565."
    echo "Pinggy does not need an account, but free tunnels are temporary and the address changes after reconnect."

    if ! command -v ssh >/dev/null 2>&1; then
        echo "Installing OpenSSH..."
        pkg install -y openssh || true
    fi

    if ! command -v ssh >/dev/null 2>&1; then
        cecho "31" "OpenSSH could not be installed."
        return 1
    fi

    pinggy_start_background
}

start_playit_background() {
    local secret_key

    if [ ! -x "$PLAYIT_DIR/playit" ]; then
        cecho "31" "Install playit first."
        return 1
    fi

    mkdir -p "$PLAYIT_DIR"

    if playit_is_running; then
        cecho "33" "playit is already running."
        return 0
    fi

    cd "$PLAYIT_DIR"

    if playit_has_secret; then
        secret_key=$(playit_get_secret_key || true)
        if [ -z "$secret_key" ]; then
            cecho "31" "Saved Playit secret key is empty."
            return 1
        fi
        playit_write_secret_config "$secret_key"
        nohup "$PLAYIT_DIR/playit" -s --secret_path "$PLAYIT_CONFIG_FILE" > "$PLAYIT_LOG_FILE" 2>&1 &
    else
        if [ ! -f "$PLAYIT_CONFIG_FILE" ]; then
            cecho "31" "playit is not linked yet. Use secret-key mode or 'Link playit' first."
            return 1
        fi
        nohup "$PLAYIT_DIR/playit" -s --secret_path "$PLAYIT_CONFIG_FILE" > "$PLAYIT_LOG_FILE" 2>&1 &
    fi

    echo $! > "$PLAYIT_PID_FILE"
    sleep 2

    if playit_is_running; then
        cecho "32" "playit started in the background."
        cecho "32" "Use 'Playit status' to inspect the tunnel log."
    else
        cecho "31" "playit failed to stay running."
        [ -f "$PLAYIT_LOG_FILE" ] && tail -n 20 "$PLAYIT_LOG_FILE"
        return 1
    fi
}

stop_playit() {
    if ! playit_is_running; then
        cecho "33" "playit is not running."
        return 0
    fi

    local pid
    pid=$(cat "$PLAYIT_PID_FILE")
    kill "$pid" 2>/dev/null || true
    sleep 1

    if playit_is_running; then
        kill -9 "$pid" 2>/dev/null || true
    fi

    rm -f "$PLAYIT_PID_FILE"
    cecho "32" "playit stopped."
}

playit_menu() {
    while true; do
        playit_status
        printf '\n'
        line
        echo "1. Auto remote setup (Playit, then Pinggy fallback)"
        echo "2. Auto Pinggy setup"
        echo "3. Browser-assisted Playit key setup"
        echo "4. Manual playit setup"
        echo "5. Show playit status"
        echo "6. Show Pinggy status"
        echo "7. Stop remote tunnels"
        echo "8. Back"
        printf '\nSelect [1-8, b, q]: '
        read -r choice || {
            echo
            return 1
        }

        case "$choice" in
            1) auto_setup_playit || true; pause ;;
            2) auto_setup_pinggy || true; pause ;;
            3) auto_playit_site_only || true; pause ;;
            4) manual_playit_menu ;;
            5) playit_status || true; pause ;;
            6) pinggy_status || true; pause ;;
            7) stop_playit || true; pinggy_stop || true; pause ;;
            8|0|b|B|back|Back|q|Q|quit|Quit|exit|Exit) return 0 ;;
        esac
    done
}

manual_playit_menu() {
    while true; do
        playit_status
        printf '\n'
        line
        echo "Manual playit setup"
        line
        echo "1. Install or update playit"
        echo "2. Link playit account"
        echo "3. Save Playit secret key"
        echo "4. Start playit tunnel"
        echo "0. Back"
        printf '\nSelect [1-5, 0, b, q]: '
        read -r choice || {
            echo
            return 1
        }

        case "$choice" in
            1) install_playit || true; pause ;;
            2) link_playit ;;
            3) prompt_playit_secret_key || true; pause ;;
            4) start_playit_background || true; pause ;;
            5|0|b|B|back|Back|q|Q|quit|Quit|exit|Exit) return 0 ;;
        esac
    done
}

open_server_folder() {
    load_state
    if [ ! -d "$SERVER_DIR" ]; then
        cecho "31" "Server folder does not exist yet."
        return 1
    fi

    local shared_root export_root export_dir doc_uri

    clear
    line
    echo "Open server folder"
    line
    echo "Preparing Android Files view..."

    if [ ! -d "$HOME/storage/shared" ]; then
        echo ""
        echo "Setting up Termux shared storage access..."
        termux-setup-storage >/dev/null 2>&1 || true
        sleep 2
    fi

    shared_root="$HOME/storage/shared"
    if [ ! -d "$shared_root" ]; then
        cecho "31" "Shared storage is not available in Termux."
        cecho "33" "Open Termux and grant storage permission first."
        return 1
    fi

    export_root="$shared_root/CellhasherMCServer"
    export_dir="$export_root/server"
    rm -rf "$export_dir"
    mkdir -p "$export_dir"

    if command -v rsync >/dev/null 2>&1; then
        rsync -a --delete "$SERVER_DIR"/ "$export_dir"/
    else
        cp -a "$SERVER_DIR"/. "$export_dir"/
    fi

    echo "Exported server files to: $export_dir"

    doc_uri="content://com.android.externalstorage.documents/document/primary%3ACellhasherMCServer%2Fserver"

    termux-open "$export_dir" >/dev/null 2>&1 \
        || am start -a android.intent.action.VIEW -d "$doc_uri" >/dev/null 2>&1 \
        || am start -a android.intent.action.VIEW -d "file://$export_dir" >/dev/null 2>&1 \
        || true

    echo ""
    echo "If Android did not open the folder automatically,"
    echo "open Files and browse to: Internal storage/CellhasherMCServer/server"
}

change_ram() {
    load_state
    if [ -z "$SERVER_TYPE" ]; then
        cecho "31" "Install a server first."
        return 1
    fi
    prompt_ram "$RAM_GB"
    write_start_script
    save_state
    cecho "32" "RAM updated to ${RAM_GB} GB"
}

server_config_file() {
    printf '%s' "$SERVER_DIR/server.properties"
}

ensure_server_config_ready() {
    load_state
    if [ -z "$SERVER_TYPE" ] || [ ! -f "$SERVER_DIR/$SERVER_JAR" ]; then
        cecho "31" "Install a server first."
        return 1
    fi
    if [ ! -f "$(server_config_file)" ]; then
        cecho "31" "server.properties was not found yet."
        cecho "33" "Start the server once to let Minecraft create it."
        return 1
    fi
    set_server_property "pause-when-empty-seconds" "-1" || true
}

get_server_property() {
    local key="$1" default_value="$2" config_file value
    config_file="$(server_config_file)"
    value=$(sed -n "s/^${key}=//p" "$config_file" | head -n1)
    if [ -n "$value" ]; then
        printf '%s' "$value"
    else
        printf '%s' "$default_value"
    fi
}

set_server_property() {
    local key="$1" value="$2" config_file
    config_file="$(server_config_file)"
    if grep -q "^${key}=" "$config_file" 2>/dev/null; then
        sed -i "s|^${key}=.*|${key}=${value}|" "$config_file" 2>/dev/null || return 1
    else
        printf '\n%s=%s\n' "$key" "$value" >> "$config_file"
    fi
}

prompt_server_property() {
    local key="$1" label="$2" current_value new_value
    current_value=$(get_server_property "$key" "")
    printf '\n%s [%s]: ' "$label" "$current_value"
    read -r new_value || new_value=""
    if [ -z "$new_value" ]; then
        return 0
    fi
    set_server_property "$key" "$new_value" || return 1
    cecho "32" "${label} updated."
}

server_config_menu() {
    local config_file
    ensure_server_config_ready || {
        pause
        return 1
    }
    config_file="$(server_config_file)"

    while true; do
        clear
        line
        echo "Server config"
        line
        echo "File        : $config_file"
        echo "motd        : $(get_server_property "motd" "Cellhasher Android Server")"
        echo "max-players : $(get_server_property "max-players" "20")"
        echo "gamemode    : $(get_server_property "gamemode" "survival")"
        echo "difficulty  : $(get_server_property "difficulty" "easy")"
        echo "online-mode : $(get_server_property "online-mode" "true")"
        echo "pvp         : $(get_server_property "pvp" "true")"
        echo "allow-flight: $(get_server_property "allow-flight" "false")"
        echo "pause-empty : $(get_server_property "pause-when-empty-seconds" "-1")"
        printf '\n'
        echo "1. Edit MOTD"
        echo "2. Edit max players"
        echo "3. Edit gamemode"
        echo "4. Edit difficulty"
        echo "5. Toggle online mode"
        echo "6. Toggle PvP"
        echo "7. Toggle allow flight"
        echo "8. Edit pause-when-empty-seconds"
        echo "9. Install mods/plugins"
        echo "10. Back"
        printf '\nSelect [1-10]: '
        read -r choice || {
            echo
            return 1
        }

        case "$choice" in
            1) prompt_server_property "motd" "MOTD"; pause ;;
            2) prompt_server_property "max-players" "Max players"; pause ;;
            3) prompt_server_property "gamemode" "Gamemode"; pause ;;
            4) prompt_server_property "difficulty" "Difficulty"; pause ;;
            5)
                if [ "$(get_server_property "online-mode" "true")" = "true" ]; then
                    set_server_property "online-mode" "false"
                else
                    set_server_property "online-mode" "true"
                fi
                cecho "32" "online-mode updated."
                pause
                ;;
            6)
                if [ "$(get_server_property "pvp" "true")" = "true" ]; then
                    set_server_property "pvp" "false"
                else
                    set_server_property "pvp" "true"
                fi
                cecho "32" "PvP updated."
                pause
                ;;
            7)
                if [ "$(get_server_property "allow-flight" "false")" = "true" ]; then
                    set_server_property "allow-flight" "false"
                else
                    set_server_property "allow-flight" "true"
                fi
                cecho "32" "allow-flight updated."
                pause
                ;;
            8) prompt_server_property "pause-when-empty-seconds" "Pause when empty seconds"; pause ;;
            9) install_addons || true; pause ;;
            10) return 0 ;;
        esac
    done
}

auto_start_remote_tunnel() {
    if playit_is_running || pinggy_is_running; then
        cecho "32" "Remote tunnel already running."
        return 0
    fi

    if playit_has_secret || [ -f "$PLAYIT_CONFIG_FILE" ]; then
        cecho "36" "Auto-starting remote tunnel with playit..."
        playit_ensure_tunnel 25565 tcp || true
        if start_playit_background; then
            return 0
        fi
        cecho "33" "playit auto-start failed."
    fi

    if [ -f "$PINGGY_LOG_FILE" ]; then
        cecho "36" "Auto-starting remote tunnel with Pinggy..."
        if pinggy_start_background; then
            return 0
        fi
        cecho "33" "Pinggy auto-start failed."
    fi

    cecho "33" "tunnel not configured"
    return 0
}

start_server() {
    load_state
    if [ ! -x "$START_SCRIPT" ]; then
        cecho "31" "No start script found. Install a server first."
        return 1
    fi
    show_connection_info
    printf '\nStart the server now? [Y/n]: '
    read -r answer || answer=""
    if [ -z "$answer" ] || [[ "$answer" =~ ^[Yy]$ ]]; then
        printf '\n'
        auto_start_remote_tunnel || true
        exec "$START_SCRIPT"
    fi
}

main_menu() {
    load_state
    while true; do
        show_connection_info
        printf '\n'
        line
        echo "1. Install or reinstall server"
        echo "2. Start server + auto tunnel"
        echo "3. Change RAM"
        echo "4. Server config"
        echo "5. Open server folder"
        echo "6. Remote access menu"
        echo "7. Refresh info"
        echo "8. Exit"
        printf '\nSelect [1-8]: '
        read -r choice || {
            echo
            return 1
        }

        case "$choice" in
            1) install_server || true; pause ;;
            2) start_server ;;
            3) change_ram || true; pause ;;
            4) server_config_menu ;;
            5) open_server_folder || true ;;
            6) playit_menu ;;
            7) ;;
            8) exit 0 ;;
        esac
    done
}

main_menu || exit 0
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
    request = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT},
    )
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
    # Exact match: an add-on such as com.termux.boot alone is not Termux.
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


HUB_MARKER = "/data/data/com.termux/files/home/cellhasher-mc/state/hub.launched"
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
    device_script_path = "/data/local/tmp/cellhasher_mc_hub.sh"
    run_command([ADB, "-s", device_id, "shell", "am", "force-stop", "com.termux"], timeout=20)
    time.sleep(1)
    push_result = run_command([ADB, "-s", device_id, "push", local_script_path, device_script_path], text=True, timeout=60)
    if push_result.returncode != 0:
        return f"[{device_id}] Error: failed to push Termux hub script"
    run_command([ADB, "-s", device_id, "shell", "chmod", "755", device_script_path], timeout=20)
    grant_termux_permissions(device_id)
    run_command([ADB, "-s", device_id, "shell", "am", "start", "-n", "com.termux/com.termux.app.TermuxActivity"], timeout=30)
    wait_for_termux_bootstrap(device_id)
    time.sleep(5)
    if not termux_inspectable(device_id):
        # Store builds of Termux cannot be checked from ADB: one attempt, the user sees the result.
        type_hub_command(device_id, device_script_path)
        return f"[{device_id}] Typed the Minecraft hub command into Termux (not verifiable on this Termux build)"
    run_command([ADB, "-s", device_id, "shell", "run-as", "com.termux", "rm", "-f", HUB_MARKER], timeout=20)
    # A phone under load can drop typed input (Termux "isn't responding"), so check the hub really started.
    for attempt in range(1, LAUNCH_ATTEMPTS + 1):
        type_hub_command(device_id, device_script_path)
        for _ in range(10):
            time.sleep(3)
            if hub_marker_present(device_id):
                return f"[{device_id}] Success: Minecraft hub opened in Termux"
        print(f"[{device_id}] The hub did not start (attempt {attempt}/{LAUNCH_ATTEMPTS}); typing the command again")
    return f"[{device_id}] Error: the Minecraft hub did not start in Termux; open Termux and run: bash {device_script_path}"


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
            future_map = {
                executor.submit(install_termux, device_id, apk_path): device_id
                for device_id in missing_devices
            }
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
    print("   Cellhasher Minecraft Android Server Hub")
    print("   Paper | Vanilla | Fabric | Bukkit | Modrinth | CurseForge")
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
        print("[*] Launching the Android Minecraft hub...")
        print()

        with ThreadPoolExecutor(max_workers=min(len(ready_devices), 4)) as executor:
            future_map = {
                executor.submit(launch_hub_on_device, device_id, local_script_path): device_id
                for device_id in ready_devices
            }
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
    print("   1. The script opens Termux on the selected device.")
    print("   2. Use the menu to install Paper, Vanilla, Fabric, or Bukkit.")
    print("   3. Set RAM inside the menu.")
    print("   4. Add mods/plugins using Modrinth or CurseForge links.")
    print("   5. Optional: use the remote access menu for playit or Pinggy to expose the server outside your LAN.")
    print("=" * 64)


if __name__ == "__main__":
    main()
