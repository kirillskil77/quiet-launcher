#!/bin/bash
# Сборка Quiet Launcher для macOS одной командой, прямо на Mac (без GitHub). Результат: dist/QuietLauncher-macOS-<arch>.pkg
# Нужно один раз: Python 3.12 с python.org (https://www.python.org/downloads/macos/) — в нём правильный Tk.
# Запуск:  cd папка_проекта && bash tools/mac_build.sh
set -euo pipefail
cd "$(dirname "$0")/.."
[ "$(uname)" = "Darwin" ] || { echo "Этот скрипт запускается на Mac."; exit 1; }

PY=""
for c in /Library/Frameworks/Python.framework/Versions/3.12/bin/python3 /Library/Frameworks/Python.framework/Versions/3.13/bin/python3 python3.12 python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys,tkinter; sys.exit(0 if tkinter.TkVersion>=8.6 and sys.version_info>=(3,9) else 1)' 2>/dev/null; then PY="$c"; break; fi
done
[ -n "$PY" ] || { echo "Нужен Python 3.12 с python.org (системный python3 не подходит: в нём старый Tk)."; echo "Скачайте: https://www.python.org/downloads/macos/"; exit 1; }
echo "Python: $($PY --version) ($PY)"

[ -d .venv-build-mac ] || "$PY" -m venv .venv-build-mac
. .venv-build-mac/bin/activate
python -m pip install --quiet --upgrade pip
python -m pip install --quiet -r requirements-build.txt

rm -rf QL.iconset build dist
mkdir QL.iconset
for s in 16 32 64 128 256 512; do sips -z $s $s assets/icon.png --out QL.iconset/icon_${s}x${s}.png >/dev/null; done
iconutil -c icns QL.iconset -o assets/icon.icns
rm -rf QL.iconset

python -m PyInstaller --noconfirm --clean --windowed --name QuietLauncher --collect-data certifi \
  --icon assets/icon.icns --osx-bundle-identifier io.github.kirillskil77.quietlauncher --add-data "assets:assets" main.py
codesign --force --deep --sign - dist/QuietLauncher.app          # ad-hoc подпись: без неё на M1 приложение не запустится
ditto -c -k --keepParent dist/QuietLauncher.app "dist/QuietLauncher-macOS-$(uname -m).zip"
bash tools/build_pkg.sh dist
echo
echo "Готово. Файлы в папке dist:"
ls -1 dist | grep -E "\.(pkg|zip)$"
