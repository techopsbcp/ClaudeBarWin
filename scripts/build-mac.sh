#!/usr/bin/env bash
# Build QuotaBar.app for macOS (run on a Mac). Output: dist/QuotaBar-macOS-<arch>.zip
set -euo pipefail
cd "$(dirname "$0")/.."
ARCH="$(uname -m)"; [ "$ARCH" = "arm64" ] || ARCH="x86_64"
python3 -m pip install -r requirements-mac.txt pyinstaller
rm -rf build dist
python3 -m PyInstaller --noconfirm --windowed --name QuotaBar \
  --icon assets/QuotaBar.icns --osx-bundle-identifier com.blucp.quotabar \
  --add-data "assets:assets" --hidden-import quotabar --hidden-import quotabar_mac_ui --collect-submodules rumps --collect-data certifi quotabar_mac.py
PLIST="dist/QuotaBar.app/Contents/Info.plist"
/usr/libexec/PlistBuddy -c "Add :LSUIElement bool true" "$PLIST" 2>/dev/null || \
  /usr/libexec/PlistBuddy -c "Set :LSUIElement true" "$PLIST"   # menu-bar only, no Dock icon
codesign --force --deep --sign - dist/QuotaBar.app            # ad-hoc: required for arm64 to launch
(cd dist && ditto -c -k --keepParent QuotaBar.app "QuotaBar-macOS-$ARCH.zip")
echo "built dist/QuotaBar-macOS-$ARCH.zip"
