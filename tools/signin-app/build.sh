#!/bin/sh
# Builds the Printport Sign-in app for Windows, macOS and Linux into $1 (default ./dist).
# Static binaries (CGO off), no runtime needed. Unsigned: see docs/printport/CHATGPT-SIGNIN.md.
set -eu
OUT=${1:-dist}; VERSION=${2:-dev}
mkdir -p "$OUT"; OUT=$(cd "$OUT" && pwd)
build() { CGO_ENABLED=0 GOOS=$1 GOARCH=$2 go build -trimpath -ldflags "-s -w -X main.version=$VERSION" -o "$3" . ; }
work=$(mktemp -d)
build windows amd64 "$OUT/Printport-Signin-Windows.exe"
for arch in arm64 amd64; do
  name=$([ $arch = arm64 ] && echo AppleSilicon || echo Intel)
  app="$work/$name/Printport Sign-in.app"
  mkdir -p "$app/Contents/MacOS"
  build darwin $arch "$app/Contents/MacOS/printport-signin"
  cat > "$app/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleName</key><string>Printport Sign-in</string>
<key>CFBundleDisplayName</key><string>Printport Sign-in</string>
<key>CFBundleIdentifier</key><string>io.github.tinzia-labs.printport.signin</string>
<key>CFBundleExecutable</key><string>printport-signin</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>CFBundleShortVersionString</key><string>$VERSION</string>
<key>LSMinimumSystemVersion</key><string>11.0</string>
<key>LSUIElement</key><true/>
</dict></plist>
PLIST
  (cd "$work/$name" && zip -qr -X "$OUT/Printport-Signin-macOS-$name.zip" "Printport Sign-in.app")
done
for arch in amd64 arm64; do
  mkdir -p "$work/linux-$arch"
  build linux $arch "$work/linux-$arch/printport-signin"
  tar -C "$work/linux-$arch" -czf "$OUT/Printport-Signin-Linux-$arch.tar.gz" printport-signin
done
rm -rf "$work"
(cd "$OUT" && sha256sum Printport-Signin-* > SHA256SUMS)
ls -l "$OUT"
