# Emulator scenarios for the NAS hub (run through bash inside Termux's environment).
# Expects $HOME/oldlib.sh (hub 1.1.0, before the webdav 6 fix) and $HOME/newlib.sh (current hub).
set +e
cd "$HOME" || exit 1
PW='mine-own-pw-42'
V5_URL=https://github.com/hacdias/webdav/releases/download/v5.18.1/linux-amd64-webdav.tar.gz
V5_SHA=780ef48b883fddf73bb8c4dd230cce097f7c419740d82e0cb7d76430ddca8c74
say() { printf '\n=== %s\n' "$*"; }
check() { if eval "$2"; then echo "PASS: $1"; else echo "FAIL: $1"; fi; }
code() { curl -s -o /dev/null -w '%{http_code}' "$@"; }

get_v5() {
    [ -x "$HOME/v5/webdav" ] && return
    mkdir -p "$HOME/v5" && curl -fsSL -o "$HOME/v5/w.tgz" "$V5_URL" || return 1
    echo "$V5_SHA  $HOME/v5/w.tgz" | sha256sum -c - || return 1
    tar -xzf "$HOME/v5/w.tgz" -C "$HOME/v5" webdav && chmod 755 "$HOME/v5/webdav"
}

# A NAS as hub 1.1.0 left it: webdav 5.18.1, plain-text passwords, user files.
setup_v5_nas() {
    ( p=$(cat cellhasher-nas/state/webdav.pid 2>/dev/null); [ -n "$p" ] && kill "$p" ) 2>/dev/null
    [ -d cellhasher-nas ] && mv cellhasher-nas "old-nas-$(date +%H%M%S%N)"
    (
        . "$HOME/oldlib.sh"
        ensure_base_dirs; load_runtime
        ADMIN_PASS="$PW"; UPLOADER_PASS='upload123'; VIEWER_PASS='viewer-own-7'
        cp "$HOME/v5/webdav" "$DUFS_BIN"; DUFS_VERSION=5.18.1
        write_dufs_config && save_runtime
        start_nas >/dev/null
    )
    sleep 3
    . "$HOME/newlib.sh"; load_runtime
    mkdir -p "$NAS_ROOT/shared/public"; echo "family photo" > "$NAS_ROOT/shared/public/keep.txt"
}

get_v5 || { echo "FAIL: could not get webdav 5.18.1"; exit 1; }

say "1. v5 NAS before the update"
setup_v5_nas
check "v5 server answers the user's own password" '[ "$(code -u "admin:$PW" -X PROPFIND -H "Depth: 0" http://127.0.0.1:$NAS_PORT/)" = 207 ]'
check "v5 has the plain password on disk (precondition)" 'grep -rqs -- "$PW" cellhasher-nas'

say "2. update v5 -> 6.0.0"
install_or_reinstall_nas <<< y > "$HOME/update.log" 2>&1; echo "update-rc=$?"
tail -n 5 "$HOME/update.log" | grep -v ' / '
load_runtime
check "running version is 6.0.0" '"$DUFS_BIN" version | grep -q 6.0.0'
check "NAS refuses requests without login" '[ "$(code http://127.0.0.1:$NAS_PORT/)" = 401 ]'
check "admin logs in with the old password" '[ "$(code -u "admin:$PW" -X PROPFIND -H "Depth: 0" http://127.0.0.1:$NAS_PORT/)" = 207 ]'
check "viewer logs in with the old password" '[ "$(code -u "viewer:viewer-own-7" http://127.0.0.1:$NAS_PORT/shared/public/keep.txt)" = 200 ]'
check "user file kept and served" '[ "$(curl -s -u "admin:$PW" http://127.0.0.1:$NAS_PORT/shared/public/keep.txt)" = "family photo" ]'
check "no plain password left anywhere (incl. backups)" '! grep -rqs -- "$PW" cellhasher-nas && ! grep -rqs -- viewer-own-7 cellhasher-nas'
check "no update or backup folder left" '[ ! -d "$UPDATE_DIR" ] && [ ! -d "$LEGACY_BACKUP_DIR" ]'

say "3. update killed right after the swap, before the new NAS answered"
setup_v5_nas
( wait_for_login() { [ -f "$UPDATE_DIR/trial.pid" ] && { command -v login_probe >/dev/null; return 0; }; kill -9 $BASHPID; }
  install_or_reinstall_nas <<< y > "$HOME/killed.log" 2>&1 )
echo "phase after kill: $(cat "$UPDATE_DIR/phase" 2>/dev/null || echo none)"
( main_menu < /dev/null > "$HOME/recover.log" 2>&1 )
grep -E 'did not finish|previous NAS|not applied' "$HOME/recover.log" | head -n 3
load_runtime
check "old webdav 5 is back" '"$DUFS_BIN" version | grep -q 5.18.1'
check "old NAS runs again" 'nas_is_running'
check "old password works again" '[ "$(code -u "admin:$PW" -X PROPFIND -H "Depth: 0" http://127.0.0.1:$NAS_PORT/)" = 207 ]'
check "user file kept" '[ "$(cat "$NAS_ROOT/shared/public/keep.txt")" = "family photo" ]'
check "no update folder left" '[ ! -d "$UPDATE_DIR" ]'
say "3b. the next update after the recovery succeeds"
install_or_reinstall_nas <<< y > "$HOME/update2.log" 2>&1; echo "update-rc=$?"
load_runtime
check "now on 6.0.0 with the old password" '"$DUFS_BIN" version | grep -q 6.0.0 && [ "$(code -u "admin:$PW" -X PROPFIND -H "Depth: 0" http://127.0.0.1:$NAS_PORT/)" = 207 ]'
check "no plain password left" '! grep -rqs -- "$PW" cellhasher-nas'

say "4. real rsync keeps the newer file in both directions"
EXT="$HOME/ext-target"; rm -rf "$EXT"; mkdir -p "$EXT"
EXTERNAL_MODE=local; EXTERNAL_PATH="$EXT"; save_runtime
echo old > "$NAS_ROOT/sync.txt"; touch -d '2026-01-01 00:00' "$NAS_ROOT/sync.txt"
echo newer-on-ext > "$EXT/sync.txt"
push_data_to_external > /dev/null 2>&1; echo "push-rc=$?"
check "push did not replace the newer external file" '[ "$(cat "$EXT/sync.txt")" = newer-on-ext ]'
check "push copied the other NAS files" '[ -f "$EXT/shared/public/keep.txt" ]'
pull_data_from_external > /dev/null 2>&1; echo "pull-rc=$?"
check "pull brought the newer file to the NAS" '[ "$(cat "$NAS_ROOT/sync.txt")" = newer-on-ext ]'
echo newest-on-nas > "$NAS_ROOT/sync.txt"; touch -d '2025-01-01 00:00' "$EXT/sync.txt"
pull_data_from_external > /dev/null 2>&1
check "pull did not replace the newer NAS file" '[ "$(cat "$NAS_ROOT/sync.txt")" = newest-on-nas ]'

stop_nas > /dev/null
echo SCENARIO-DONE
