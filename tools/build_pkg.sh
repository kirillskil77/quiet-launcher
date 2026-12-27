#!/bin/bash
# Собирает установщик macOS (.pkg) из готового dist/QuietLauncher.app.
# Использование (на Mac, после PyInstaller):  tools/build_pkg.sh [куда_положить_pkg]
set -euo pipefail
cd "$(dirname "$0")/.."
APP="dist/QuietLauncher.app"
OUT="${1:-dist}"
[ -d "$APP" ] || { echo "Нет $APP: сначала соберите приложение (PyInstaller)"; exit 1; }
VERSION="$(python3 -c 'import re;print(re.search(r"APP_VERSION\s*=\s*\"([^\"]+)\"", open("ql/__init__.py", encoding="utf-8").read()).group(1))')"
ARCH="$(uname -m)"; [ "$ARCH" = "arm64" ] || ARCH="x86_64"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

# 1) компонент: что и куда ставить (приложение в /Applications) + скрипт после установки
pkgbuild --component "$APP" --install-location /Applications --scripts tools/macos \
  --identifier io.github.kirillskil77.quietlauncher --version "$VERSION" "$WORK/component.pkg"

# 2) окно установщика: название, приветствие, только macOS 11+
cat > "$WORK/distribution.xml" <<XML
<?xml version="1.0" encoding="utf-8"?>
<installer-gui-script minSpecVersion="2">
  <title>Quiet Launcher $VERSION</title>
  <welcome language="ru" mime-type="text/plain"><![CDATA[Quiet Launcher $VERSION — лаунчер Minecraft. Установщик положит приложение в папку «Программы».]]></welcome>
  <options customize="never" require-scripts="false" hostArchitectures="$ARCH"/>
  <os-version min="11.0"/>
  <domains enable_anywhere="false" enable_currentUserHome="false" enable_localSystem="true"/>
  <choices-outline><line choice="default"><line choice="io.github.kirillskil77.quietlauncher"/></line></choices-outline>
  <choice id="default"/>
  <choice id="io.github.kirillskil77.quietlauncher" visible="false"><pkg-ref id="io.github.kirillskil77.quietlauncher"/></choice>
  <pkg-ref id="io.github.kirillskil77.quietlauncher" version="$VERSION" onConclusion="none">component.pkg</pkg-ref>
</installer-gui-script>
XML
mkdir -p "$OUT"
productbuild --distribution "$WORK/distribution.xml" --package-path "$WORK" "$OUT/QuietLauncher-macOS-$ARCH.pkg"
echo "Готово: $OUT/QuietLauncher-macOS-$ARCH.pkg (версия $VERSION)"
