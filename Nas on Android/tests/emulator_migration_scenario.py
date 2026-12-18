"""Emulator scenarios: webdav 5 migration, killed update, real rsync. Dedicated emulator only.

Usage: python emulator_migration_scenario.py <adb> <emulator-N> <output dir>
Termux must already be installed and bootstrapped (run emulator_acceptance.py first).
"""
import importlib.util
import shlex
import subprocess
import sys
from pathlib import Path

ADB, SERIAL, OUT = sys.argv[1], sys.argv[2], Path(sys.argv[3])
if not SERIAL.startswith("emulator-"):
    sys.exit("Refusing: the scenarios replace the NAS on the device; use a dedicated emulator.")
REPO = Path(__file__).resolve().parents[2]
HOME, PREFIX = "/data/data/com.termux/files/home", "/data/data/com.termux/files/usr"


def lib_from(source: str) -> str:
    path = OUT / "hub_module.py"
    path.write_text(source, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("hub_mod", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    body = module.TERMUX_HUB_SCRIPT.rstrip()
    assert body.endswith("\nmain_menu")
    return body[: -len("main_menu")] + "\nclear() { :; }\npause() { :; }\n"


def adb(*args, data=None, timeout=120):
    return subprocess.run([ADB, "-s", SERIAL, *args], input=data, capture_output=True, timeout=timeout)


def put(name, text):
    adb("shell", "run-as", "com.termux", "sh", "-c", shlex.quote(f"umask 077; cat > {HOME}/{name}"),
        data=text.replace("\r\n", "\n").encode("utf-8"))


old = subprocess.run(["git", "show", "77082b6^:Nas on Android/cellhasher_android_nas_hub.py"], cwd=REPO,
                     capture_output=True, text=True, encoding="utf-8", check=True).stdout
put("oldlib.sh", lib_from(old))
put("newlib.sh", lib_from((REPO / "Nas on Android" / "cellhasher_android_nas_hub.py").read_text(encoding="utf-8")))
put("scenario.sh", (Path(__file__).parent / "emulator_migration_scenario.sh").read_text(encoding="utf-8"))
env = (f"HOME={HOME} PREFIX={PREFIX} PATH={PREFIX}/bin:/system/bin LD_PRELOAD={PREFIX}/lib/libtermux-exec-ld-preload.so "
       f"TERMUX_EXEC__SYSTEM_LINKER_EXEC__MODE=disable TMPDIR={PREFIX}/tmp LANG=en_US.UTF-8")
command = f"cd {HOME} && env {env} {PREFIX}/bin/bash scenario.sh"
result = adb("shell", "run-as", "com.termux", "sh", "-c", shlex.quote(command), timeout=1500)
text = (result.stdout + result.stderr).decode("utf-8", "replace")
(OUT / "scenario.log").write_text(text, encoding="utf-8")
print(text)
