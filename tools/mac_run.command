#!/bin/bash
# Запуск Quiet Launcher на Mac БЕЗ сборки установщика: двойной щелчок по этому файлу.
# Нужно один раз поставить Python 3.12 с https://www.python.org/downloads/macos/ (в нём правильный Tk).
cd "$(dirname "$0")/.." || exit 1
PY=""
for c in /Library/Frameworks/Python.framework/Versions/3.12/bin/python3 /Library/Frameworks/Python.framework/Versions/3.13/bin/python3 python3.12 python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys,tkinter; sys.exit(0 if tkinter.TkVersion>=8.6 and sys.version_info>=(3,9) else 1)' 2>/dev/null; then PY="$c"; break; fi
done
if [ -z "$PY" ]; then
  echo "Не найден подходящий Python. Скачайте и поставьте Python 3.12 с python.org:"
  echo "https://www.python.org/downloads/macos/   (системный python3 не подходит: в нём старый Tk)"
  open "https://www.python.org/downloads/macos/"
  read -n 1 -s -r -p "Нажмите любую клавишу..."; exit 1
fi
if [ ! -d .venv-run ]; then
  echo "Первый запуск: готовлю окружение (1–2 минуты, нужен интернет)..."
  "$PY" -m venv .venv-run && . .venv-run/bin/activate && python -m pip install --quiet --upgrade pip && python -m pip install --quiet certifi Pillow \
    || { echo "Не удалось подготовить окружение"; rm -rf .venv-run; read -n 1 -s -r -p "Нажмите любую клавишу..."; exit 1; }
else
  . .venv-run/bin/activate
fi
exec python main.py
