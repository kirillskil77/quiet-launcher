#!/bin/sh
# Собирает quiet-launcher_<версия>_all.deb (Debian, Ubuntu, Linux Mint). Нужен только dpkg-deb.
# Пакет не содержит бинарников: ставит исходники и использует системные python3 и python3-tk.
set -e
cd "$(dirname "$0")/.."
VER=$(python3 -c "import re;print(re.search(r'APP_VERSION = \"([^\"]+)\"', open('ql/__init__.py').read()).group(1))")
OUT=${1:-.}
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
P=$T/pkg
mkdir -p "$P/DEBIAN" "$P/usr/lib/quiet-launcher" "$P/usr/bin" "$P/usr/share/applications" \
         "$P/usr/share/icons/hicolor/256x256/apps" "$P/usr/share/doc/quiet-launcher"
cp -r ql assets main.py "$P/usr/lib/quiet-launcher/"
find "$P" -name __pycache__ -type d -prune -exec rm -rf {} +
cp assets/icon.png "$P/usr/share/icons/hicolor/256x256/apps/quiet-launcher.png"
cp README.md "$P/usr/share/doc/quiet-launcher/README.md"
cat > "$P/usr/bin/quiet-launcher" <<'SH'
#!/bin/sh
exec python3 /usr/lib/quiet-launcher/main.py "$@"
SH
cat > "$P/usr/share/applications/quiet-launcher.desktop" <<'DESK'
[Desktop Entry]
Type=Application
Name=Quiet Launcher
Comment=Лаунчер Minecraft: сборки, моды, друзья
Exec=quiet-launcher
Icon=quiet-launcher
Terminal=false
Categories=Game;
Keywords=minecraft;launcher;майнкрафт;
DESK
cat > "$P/usr/share/doc/quiet-launcher/copyright" <<'C'
Quiet Launcher. Личный проект, исходники распространяются как есть.
C
cat > "$P/DEBIAN/control" <<CTL
Package: quiet-launcher
Version: $VER
Section: games
Priority: optional
Architecture: all
Depends: python3 (>= 3.8), python3-tk, ca-certificates
Recommends: python3-pil, python3-pil.imagetk, xdg-utils
Maintainer: Quiet Launcher <kirillbilous8@gmail.com>
Homepage: https://github.com/kirillskil77/quiet-launcher
Description: Лаунчер Minecraft Quiet Launcher
 Сборки, моды (Modrinth), загрузчики Forge, Fabric, Quilt и NeoForge,
 входы Microsoft, Ely.by и офлайн, друзья и раздача мира.
 Java игра скачивает сама. Данные хранятся в ~/.local/share/QuietLauncher.
CTL
cat > "$P/DEBIAN/postinst" <<'SH'
#!/bin/sh
set -e
python3 -m compileall -q /usr/lib/quiet-launcher >/dev/null 2>&1 || true
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database -q /usr/share/applications || true
command -v gtk-update-icon-cache >/dev/null 2>&1 && gtk-update-icon-cache -q -t /usr/share/icons/hicolor || true
exit 0
SH
cat > "$P/DEBIAN/postrm" <<'SH'
#!/bin/sh
set -e
[ "$1" = remove ] || [ "$1" = purge ] && rm -rf /usr/lib/quiet-launcher
exit 0
SH
chmod 755 "$P/DEBIAN/postinst" "$P/DEBIAN/postrm" "$P/usr/bin/quiet-launcher"
find "$P" -type d -exec chmod 755 {} +
find "$P/usr" -type f ! -name quiet-launcher -exec chmod 644 {} +
chmod 755 "$P/usr/bin/quiet-launcher"
dpkg-deb --root-owner-group --build "$P" "$OUT/quiet-launcher_${VER}_all.deb" >/dev/null
echo "$OUT/quiet-launcher_${VER}_all.deb"
