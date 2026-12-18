"""Packs the GOOS=android webdav builds into deterministic tar.gz archives and prints their SHA-256."""
import gzip
import hashlib
import io
import sys
import tarfile
from pathlib import Path

build, src, dest = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
dest.mkdir(parents=True, exist_ok=True)
NOTE = """webdav 6.0.0 built for Android (GOOS=android) by desquerteur/cellhasher-scripts.

Source: https://github.com/hacdias/webdav tag v6.0.0, unmodified (MIT, see LICENSE).
Built with go1.27.5 and Android NDK r29 (API 24), CGO_ENABLED=1, -trimpath,
-ldflags "-s -w -buildid= -X github.com/hacdias/webdav/v6/cmd.version=6.0.0".

Why: Termux builds that start programs through Android's linker (Play Store
Termux) cannot run the upstream static linux binary ("unexpected e_type: 2").
The Cellhasher NAS hub uses this build only in that case, after a SHA-256 check.
"""


def add(tar, name, data, mode):
    info = tarfile.TarInfo(name)
    info.size, info.mode, info.mtime, info.uid, info.gid = len(data), mode, 0, 0, 0
    info.uname = info.gname = ""
    tar.addfile(info, io.BytesIO(data))


for goarch, label in (("amd64", "amd64"), ("arm64", "arm64"), ("arm", "armv7")):
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        add(tar, "webdav", (build / f"android-{goarch}" / "webdav").read_bytes(), 0o755)
        add(tar, "LICENSE", (src / "LICENSE").read_bytes(), 0o644)
        add(tar, "BUILD.txt", NOTE.encode(), 0o644)
    out = io.BytesIO()
    with gzip.GzipFile(fileobj=out, mode="wb", mtime=0, filename="") as gz:
        gz.write(raw.getvalue())
    path = dest / f"android-{label}-webdav.tar.gz"
    path.write_bytes(out.getvalue())
    print(label, hashlib.sha256(out.getvalue()).hexdigest(), path.name)
