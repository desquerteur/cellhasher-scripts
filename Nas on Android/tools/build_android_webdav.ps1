# Rebuilds the webdav-android-v6.0.0 release archives (NAS hub fallback for Termux
# builds that exec through Android's linker). Needs Go 1.27.5 and Android NDK r29.
# Usage: .\build_android_webdav.ps1 -Go <go.exe> -Ndk <ndk dir> -Out <new empty dir>
param(
    [Parameter(Mandatory)][string]$Go,
    [Parameter(Mandatory)][string]$Ndk,
    [Parameter(Mandatory)][string]$Out
)
$ErrorActionPreference = 'Stop'
New-Item -ItemType Directory "$Out\src", "$Out\bin" | Out-Null
Invoke-WebRequest https://github.com/hacdias/webdav/archive/refs/tags/v6.0.0.tar.gz -OutFile "$Out\src.tgz"
tar -xzf "$Out\src.tgz" -C "$Out\src"
$src = "$Out\src\webdav-6.0.0"
$tc = "$Ndk\toolchains\llvm\prebuilt\windows-x86_64\bin"
$env:CGO_ENABLED = '1'; $env:GOOS = 'android'; $env:GOFLAGS = '-trimpath'; $env:GOTOOLCHAIN = 'local'
foreach ($target in @(@('amd64', '', 'x86_64-linux-android24-clang.cmd'),
                      @('arm64', '', 'aarch64-linux-android24-clang.cmd'),
                      @('arm', '7', 'armv7a-linux-androideabi24-clang.cmd'))) {
    $env:GOARCH = $target[0]; $env:GOARM = $target[1]; $env:CC = "$tc\$($target[2])"
    & $Go -C $src build -ldflags '-s -w -buildid= -X github.com/hacdias/webdav/v6/cmd.version=6.0.0' -o "$Out\bin\android-$($target[0])\webdav" .
    if ($LASTEXITCODE) { throw "build failed for $($target[0])" }
}
python -B "$PSScriptRoot\pack_android_webdav.py" "$Out\bin" $src "$Out\release"
# Compare the printed SHA-256 values with ANDROID sha256 values in cellhasher_android_nas_hub.py.
