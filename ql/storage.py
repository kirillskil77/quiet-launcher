"""Где лежат данные лаунчера (сборки, версии, Java): выбор папки/диска и перенос уже скачанного."""
import os
import shutil
import string
import sys

from .util import Cancelled


def free_bytes(path):
    """Свободно на диске, где лежит path (или ближайший существующий родитель); None, если узнать нельзя."""
    p = os.path.abspath(path)
    while p and not os.path.exists(p):
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    try:
        return shutil.disk_usage(p).free
    except OSError:
        return None


def drives():
    """[(путь, свободно)] — диски Windows. На других системах пусто (там выбирают папку)."""
    out = []
    if os.name == "nt":
        for ch in string.ascii_uppercase:
            root = ch + ":\\"
            if os.path.isdir(root):
                out.append((root, free_bytes(root)))
    return out


def fmt_size(n):
    if n is None:
        return "?"
    for unit, k in (("ТБ", 1 << 40), ("ГБ", 1 << 30), ("МБ", 1 << 20)):
        if n >= k:
            return "%.1f %s" % (n / float(k), unit)
    return "%d КБ" % max(1, n // 1024)


def looks_like_home(path):
    return any(os.path.exists(os.path.join(path, x)) for x in ("settings.json", "instances", "shared"))


def resolve_target(chosen):
    """Папка, где реально будут лежать данные. Если выбрана чужая непустая папка, создаём в ней подпапку QuietLauncher."""
    chosen = os.path.abspath(chosen)
    if os.path.isdir(chosen) and os.listdir(chosen) and not looks_like_home(chosen):
        return os.path.join(chosen, "QuietLauncher")
    return chosen


def dir_size(path):
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return total


def check_target(src, dst):
    """Текст ошибки или "" — можно ли переносить данные из src в dst."""
    src, dst = os.path.abspath(src), os.path.abspath(dst)
    if os.path.normcase(src) == os.path.normcase(dst):
        return "Это уже текущая папка данных."
    sep = os.sep
    if os.path.normcase(dst).startswith(os.path.normcase(src) + sep):
        return "Новая папка не может лежать внутри текущей."
    if os.path.normcase(src).startswith(os.path.normcase(dst) + sep):
        return "Новая папка не может содержать текущую."
    try:
        os.makedirs(dst, exist_ok=True)
        probe = os.path.join(dst, ".w")
        with open(probe, "w") as f:
            f.write("1")
        os.remove(probe)
    except OSError as e:
        return "В эту папку нельзя писать: %s" % e
    return ""


def _same_device(a, b):
    try:
        return os.stat(a).st_dev == os.stat(b).st_dev
    except OSError:
        return False


def migrate(src, dst, progress=None, cancel=None):
    """Переносит всё содержимое src в dst. Внутри одного диска — переименованием (мгновенно), между дисками —
    копированием с прогрессом, исходные файлы удаляются только после полного успеха.
    Исключение при ошибке: скопированное в dst убирается, src остаётся нетронутым."""
    os.makedirs(dst, exist_ok=True)
    names = [n for n in os.listdir(src)]
    if _same_device(src, dst):
        moved = []
        try:
            for n in names:
                target = os.path.join(dst, n)
                if os.path.exists(target):
                    raise OSError("в новой папке уже есть «%s»" % n)
                os.rename(os.path.join(src, n), target)
                moved.append(n)
        except OSError:
            for n in moved:                           # откат
                try:
                    os.rename(os.path.join(dst, n), os.path.join(src, n))
                except OSError:
                    pass
            raise
        return
    total = dir_size(src)
    free = free_bytes(dst)
    if free is not None and total > free:
        raise OSError("Не хватает места: нужно %s, свободно %s" % (fmt_size(total), fmt_size(free)))
    done = [0]
    created = []
    try:
        for n in names:
            _copy_tree(os.path.join(src, n), os.path.join(dst, n), done, total, progress, cancel, created)
    except BaseException:
        for p in reversed(created):                   # убираем недокопированное
            try:
                if os.path.isdir(p) and not os.path.islink(p):
                    os.rmdir(p)
                else:
                    os.remove(p)
            except OSError:
                pass
        raise
    for n in names:
        p = os.path.join(src, n)
        try:
            if os.path.isdir(p) and not os.path.islink(p):
                shutil.rmtree(p)
            else:
                os.remove(p)
        except OSError:
            pass                                       # занятый файл не должен ломать уже выполненный перенос


def _copy_tree(s, d, done, total, progress, cancel, created):
    if os.path.islink(s):
        os.symlink(os.readlink(s), d)
        created.append(d)
        return
    if os.path.isdir(s):
        os.makedirs(d, exist_ok=True)
        created.append(d)
        for n in os.listdir(s):
            _copy_tree(os.path.join(s, n), os.path.join(d, n), done, total, progress, cancel, created)
        try:
            shutil.copystat(s, d)
        except OSError:
            pass
        return
    created.append(d)
    with open(s, "rb") as fi, open(d, "wb") as fo:
        while True:
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            buf = fi.read(1 << 20)
            if not buf:
                break
            fo.write(buf)
            done[0] += len(buf)
            if progress:
                progress(done[0], total)
    try:
        shutil.copystat(s, d)                          # права (исполняемые файлы Java) и время
    except OSError:
        pass
