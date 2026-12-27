"""Моды (Modrinth) и импорт сборок .mrpack."""
import hashlib
import json
import os
import re
import shutil
import threading
import time
import urllib.parse
import zipfile
from concurrent.futures import ThreadPoolExecutor

from . import endpoints
from .instances import create_instance, delete_instance
from .util import get_json, post_json, download, download_many, safe_join, sha1_file


class ModError(Exception):
    pass


LOADER_CATEGORIES = {"fabric": ["fabric"], "quilt": ["quilt", "fabric"],
                     "forge": ["forge"], "neoforge": ["neoforge"]}


# Что можно ставить из каталога: тип -> (название, папка внутри сборки, подпись в списке)
KINDS = {
    "mod": ("Моды", "mods", "Мод"),
    "resourcepack": ("Ресурс-паки", "resourcepacks", "Ресурс-пак"),
    "shader": ("Шейдеры", "shaderpacks", "Шейдер"),
    "modpack": ("Сборки", None, "Сборка"),
}

_cache = {}
_cache_lock = threading.Lock()


def _cached(key, fn, ttl=600):
    """Один и тот же запрос в течение нескольких минут не гоняем по сети."""
    now = time.time()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
    value = fn()
    with _cache_lock:
        if len(_cache) > 200:
            _cache.clear()
        _cache[key] = (now, value)
    return value


def entry_kind(entry):
    return entry.get("kind") if entry.get("kind") in KINDS else "mod"


def entry_dir(inst, entry):
    return os.path.join(inst.game_dir, KINDS[entry_kind(entry)][1] or "mods")


def search(query, mc, loader, limit=30, offset=0, kind="mod"):
    facets = [["project_type:%s" % kind]]
    if kind != "modpack":                               # сборка приносит свою версию игры и загрузчик
        facets.append(["versions:%s" % mc])
    cats = LOADER_CATEGORIES.get(loader) if kind == "mod" else None
    if cats:
        facets.append(["categories:%s" % c for c in cats])
    params = {"query": query, "facets": json.dumps(facets), "limit": limit, "offset": offset,
              "index": "relevance" if query else "downloads"}
    url = "%s/search?%s" % (endpoints.MODRINTH_API, urllib.parse.urlencode(params))
    return _cached(("search", url), lambda: get_json(url).get("hits", []))


def project_info(project_id):
    """Страница проекта: описание, скриншоты, ссылки."""
    url = "%s/project/%s" % (endpoints.MODRINTH_API, urllib.parse.quote(project_id))
    return _cached(("project", url), lambda: get_json(url), ttl=1800)


def fetch_image(url, cache_dir, cancel=None):
    """Скачивает картинку в кеш (один раз) и возвращает путь."""
    ext = os.path.splitext(urllib.parse.urlparse(url).path)[1].lower()[:6] or ".img"
    path = os.path.join(cache_dir, "images", hashlib.sha1(url.encode("utf-8")).hexdigest() + ext)
    download(url, path, cancel=cancel, retries=2)
    return path


def latest_version(project_id, mc, loader):
    params = {"game_versions": json.dumps([mc])}
    if loader:
        params["loaders"] = json.dumps(LOADER_CATEGORIES.get(loader, [loader]))
    url = "%s/project/%s/version?%s" % (endpoints.MODRINTH_API, urllib.parse.quote(project_id),
                                        urllib.parse.urlencode(params))
    versions = get_json(url)
    if not versions:
        return None
    for v in versions:
        if v.get("version_type") == "release":
            return v
    return versions[0]


def _primary_file(version):
    files = version.get("files") or []
    for f in files:
        if f.get("primary"):
            return f
    if not files:
        raise ModError("У версии мода нет файлов")
    return files[0]


def _project_title(project_id):
    try:
        return get_json("%s/project/%s" % (endpoints.MODRINTH_API, urllib.parse.quote(project_id))).get("title", project_id)
    except Exception:
        return project_id


def install_mod(inst, project_id, title="", log=None, cancel=None, _seen=None, kind="mod"):
    """Ставит мод, ресурс-пак или шейдер (и обязательные зависимости модов).
    Возвращает список записей о новых файлах."""
    if kind == "mod" and inst.loader == "vanilla":
        raise ModError("Для сборки без загрузчика моды недоступны")
    seen = _seen if _seen is not None else set()
    if project_id in seen or any(m.get("project_id") == project_id for m in inst.mods):
        return []
    seen.add(project_id)
    what = KINDS[kind][2].lower()
    v = latest_version(project_id, inst.mc_version, inst.loader if kind == "mod" else None)
    if not v:
        raise ModError("Нет подходящей версии (%s) для Minecraft %s%s" % (
            what, inst.mc_version, " / " + inst.loader if kind == "mod" else ""))
    f = _primary_file(v)
    filename = os.path.basename(f["filename"])
    dest = safe_join(os.path.join(inst.game_dir, KINDS[kind][1]), filename)
    download(f["url"], dest, (f.get("hashes") or {}).get("sha1"), f.get("size"), cancel=cancel)
    entry = {"project_id": project_id, "version_id": v["id"], "filename": filename,
             "title": title or _project_title(project_id)}
    if kind != "mod":
        entry["kind"] = kind
    inst.mods.append(entry)
    inst.save()
    if log:
        log("Установлено (%s): %s" % (what, entry["title"]))
    done = [entry]
    for dep in (v.get("dependencies") or []) if kind == "mod" else []:
        if dep.get("dependency_type") == "required" and dep.get("project_id"):
            try:
                done += install_mod(inst, dep["project_id"], "", log, cancel, seen)
            except ModError as e:
                if log:
                    log("Зависимость пропущена: %s" % e)
    return done


def remove_mod(inst, entry):
    try:
        os.remove(safe_join(entry_dir(inst, entry), entry["filename"]))
    except OSError:
        pass
    inst.mods = [m for m in inst.mods if m is not entry and m.get("filename") != entry["filename"]]
    inst.save()


SYNC_KINDS = ("mod", "resourcepack", "shader")


def _disk_files(folder, kind):
    """Имена файлов (и папок для паков), которые игра увидит. None — папки нет."""
    try:
        names = os.listdir(folder)
    except OSError:
        return None
    out = []
    for n in names:
        p = os.path.join(folder, n)
        low = n.lower()
        if kind == "mod":
            ok = low.endswith(".jar") and os.path.isfile(p)
        else:
            ok = (low.endswith(".zip") and os.path.isfile(p)) or os.path.isdir(p)
        if ok:
            out.append(n)
    return sorted(out)


def disk_signature(inst):
    """Дешёвый «отпечаток» папок с модами: имена, размеры и время изменения. Меняется, если файлы тронули руками."""
    sig = []
    for k in SYNC_KINDS:
        folder = os.path.join(inst.game_dir, KINDS[k][1])
        try:
            for n in sorted(os.listdir(folder)):
                st = os.stat(os.path.join(folder, n))
                sig.append((k, n, st.st_size, int(st.st_mtime)))
        except OSError:
            continue
    return tuple(sig)


def local_title(path, name=None):
    """Название мода из самого файла (fabric.mod.json, quilt.mod.json, mods.toml), иначе имя файла."""
    name = name or os.path.basename(path)
    stem = re.sub(r"\.(jar|zip)$", "", name, flags=re.I)
    if not (os.path.isfile(path) and name.lower().endswith(".jar")):
        return stem
    try:
        with zipfile.ZipFile(path) as zf:
            names = set(zf.namelist())
            for meta in ("fabric.mod.json", "quilt.mod.json"):
                if meta in names and zf.getinfo(meta).file_size < (1 << 20):
                    data = json.loads(zf.read(meta).decode("utf-8", "replace"), strict=False)
                    title = data.get("name") or (data.get("quilt_loader") or {}).get("metadata", {}).get("name")
                    if isinstance(title, str) and title.strip():
                        return title.strip()[:80]
            for meta in ("META-INF/mods.toml", "META-INF/neoforge.mods.toml"):
                if meta in names and zf.getinfo(meta).file_size < (1 << 20):
                    m = re.search(r'displayName\s*=\s*"([^"]+)"', zf.read(meta).decode("utf-8", "replace"))
                    if m and not m.group(1).startswith("${"):
                        return m.group(1).strip()[:80]
    except (OSError, ValueError, zipfile.BadZipFile, KeyError):
        pass
    return stem


def sync_with_disk(inst):
    """Приводит список установленного в соответствие с папками mods / resourcepacks / shaderpacks:
    убирает записи о файлах, которых больше нет, и добавляет файлы, положенные вручную.
    Возвращает (добавлено, убрано). Если папки нет (диск отключён и т. п.), записи этого типа не трогаем."""
    folders = {k: _disk_files(os.path.join(inst.game_dir, KINDS[k][1]), k) for k in SYNC_KINDS}
    keep, removed = [], []
    for m in inst.mods:
        k = entry_kind(m)
        files = folders.get(k)
        if files is None or m.get("filename") in files:
            keep.append(m)
        else:
            removed.append(m)
    known = set((entry_kind(m), m.get("filename")) for m in keep)
    added = []
    for k in SYNC_KINDS:
        for n in folders[k] or []:
            if (k, n) in known:
                continue
            e = {"project_id": "", "version_id": "", "filename": n,
                 "title": local_title(os.path.join(inst.game_dir, KINDS[k][1], n), n)}
            if k != "mod":
                e["kind"] = k
            keep.append(e)
            added.append(e)
    if added or removed:
        inst.mods = keep
        inst.save()
    return added, removed


def identify_local(inst, log=None):
    """Узнаёт у Modrinth по хэшу файла, что за моды лежат в папке без привязки к проекту: после этого их
    можно обновлять кнопкой «Обновить моды». Возвращает число опознанных. Сетевые ошибки пробрасываются."""
    todo = {}
    for m in inst.mods:
        if m.get("project_id") or not m.get("filename"):
            continue
        path = os.path.join(entry_dir(inst, m), m["filename"])
        if os.path.isfile(path):
            try:
                todo.setdefault(sha1_file(path), []).append(m)             # одинаковые файлы под разными именами
            except OSError:
                pass
    if not todo:
        return 0
    found = post_json("%s/version_files" % endpoints.MODRINTH_API, {"hashes": list(todo), "algorithm": "sha1"}) or {}
    ids = sorted(set(v.get("project_id") for v in found.values() if v.get("project_id")))
    titles = {}
    if ids:
        try:
            for p in get_json("%s/projects?ids=%s" % (endpoints.MODRINTH_API, urllib.parse.quote(json.dumps(ids)))):
                titles[p["id"]] = p.get("title")
        except Exception:
            pass
    n = 0
    for h, v in found.items():
        if h not in todo or not v.get("project_id"):
            continue
        for m in todo[h]:
            m["project_id"], m["version_id"] = v["project_id"], v.get("id", "")
            if titles.get(v["project_id"]):
                m["title"] = titles[v["project_id"]]
            n += 1
    if n:
        inst.save()
        if log:
            log("Опознано модов в папке: %d" % n)
    return n


def add_local_file(inst, path):
    name = os.path.basename(path)
    os.makedirs(inst.mods_dir, exist_ok=True)
    shutil.copyfile(path, safe_join(inst.mods_dir, name))
    if not any(m.get("filename") == name for m in inst.mods):
        inst.mods.append({"project_id": "", "version_id": "", "filename": name, "title": name})
    inst.save()


def _update_mods_slow(inst, log=None, cancel=None):
    """Обновляет моды из Modrinth до последних версий. Возвращает число обновлённых."""
    changed = 0
    for entry in list(inst.mods):
        if not entry.get("project_id"):
            continue
        kind = entry_kind(entry)
        v = latest_version(entry["project_id"], inst.mc_version, inst.loader if kind == "mod" else None)
        if not v or v["id"] == entry.get("version_id"):
            continue
        f = _primary_file(v)
        filename = os.path.basename(f["filename"])
        folder = entry_dir(inst, entry)
        download(f["url"], safe_join(folder, filename),
                 (f.get("hashes") or {}).get("sha1"), f.get("size"), cancel=cancel)
        if filename != entry["filename"]:
            try:
                os.remove(safe_join(folder, entry["filename"]))
            except OSError:
                pass
        entry["filename"], entry["version_id"] = filename, v["id"]
        changed += 1
        if log:
            log("Обновлён: %s" % entry["title"])
    inst.save()
    return changed


def update_mods(inst, log=None, cancel=None, progress=None):
    """Обновляет моды, ресурс-паки и шейдеры из Modrinth. Возвращает число обновлённых.
    Сначала сверяет список с папкой и опознаёт файлы, положенные вручную; затем одним запросом спрашивает
    у Modrinth последние версии для всех файлов сразу (раньше — по запросу на каждый мод)."""
    sync_with_disk(inst)
    try:
        identify_local(inst, log)
    except Exception as e:                                   # нет связи — обновим то, что уже опознано
        if log:
            log("Не удалось опознать файлы в папке: %s" % e)
    by_hash = {}
    for m in inst.mods:
        if m.get("project_id"):
            path = os.path.join(entry_dir(inst, m), m["filename"])
            if os.path.isfile(path):
                try:
                    by_hash.setdefault(sha1_file(path), []).append(m)       # один и тот же файл мог лежать под двумя именами
                except OSError:
                    pass
    if not by_hash:
        return 0
    latest = {}
    try:
        for kind_is_mod in (True, False):
            hs = [h for h, ms in by_hash.items() if (entry_kind(ms[0]) == "mod") == kind_is_mod]
            if not hs:
                continue
            body = {"hashes": hs, "algorithm": "sha1", "game_versions": [inst.mc_version]}
            if kind_is_mod:
                body["loaders"] = LOADER_CATEGORIES.get(inst.loader, [inst.loader])
            latest.update(post_json("%s/version_files/update" % endpoints.MODRINTH_API, body) or {})
    except Exception as e:
        if log:
            log("Массовая проверка не удалась (%s), проверяю по одному" % e)
        return _update_mods_slow(inst, log, cancel)
    tasks, plan = [], []
    for h, v in latest.items():
        ms = by_hash.get(h)
        if not ms or v.get("id") == ms[0].get("version_id") or v.get("version_type") != "release":
            continue
        try:
            f = _primary_file(v)
        except ModError:
            continue
        if any((x.get("hashes") or {}).get("sha1") == h for x in v.get("files") or []):
            for m in ms:
                m["version_id"] = v["id"]                      # уже последняя версия, просто запись была старой
            continue
        filename = os.path.basename(f["filename"])
        folder = entry_dir(inst, ms[0])
        tasks.append((f["url"], safe_join(folder, filename), (f.get("hashes") or {}).get("sha1"), f.get("size")))
        for m in ms:
            plan.append((m, v, filename, folder))
    if tasks:
        download_many(tasks, (lambda d, t: progress("Обновление", d, t)) if progress else None, cancel, workers=6)
        assigned, dupes = set(), []
        for m, v, filename, folder in plan:
            if filename != m["filename"]:
                try:
                    os.remove(safe_join(folder, m["filename"]))
                except OSError:
                    pass
            if (folder, filename) in assigned:
                dupes.append(m)                                # вторая копия того же мода: файл уже удалён, запись лишняя
                continue
            assigned.add((folder, filename))
            m["filename"], m["version_id"] = filename, v["id"]
            if log:
                log("Обновлён: %s" % m["title"])
        if dupes:
            inst.mods = [m for m in inst.mods if not any(m is d for d in dupes)]
    inst.save()
    return len(plan)


def install_many(inst, wants, log=None, cancel=None, progress=None):
    """Ставит сразу много проектов: [(project_id, название, тип)]. Версии и обязательные зависимости ищутся
    параллельно, файлы качаются параллельно. Возвращает (новые записи, список пропущенного с причинами)."""
    installed_ids = set(m.get("project_id") for m in inst.mods if m.get("project_id"))
    seen, skipped, planned = set(installed_ids), [], []
    lock = threading.Lock()

    def plan_one(w):
        pid, title, kind = w
        what = KINDS[kind][2].lower()
        try:
            if kind == "mod" and inst.loader == "vanilla":
                raise ModError("для сборки без загрузчика моды недоступны")
            v = latest_version(pid, inst.mc_version, inst.loader if kind == "mod" else None)
            if not v:
                raise ModError("нет версии для Minecraft %s%s" % (inst.mc_version, " / " + inst.loader if kind == "mod" else ""))
            f = _primary_file(v)
        except (ModError, Exception) as e:                    # noqa: BLE001 — одна неудача не должна останавливать остальные
            with lock:
                skipped.append("%s: %s" % (title or pid, e))
            return []
        nm = title or _project_title(pid)
        filename = os.path.basename(f["filename"])
        entry = {"project_id": pid, "version_id": v["id"], "filename": filename, "title": nm}
        if kind != "mod":
            entry["kind"] = kind
        nxt = []
        if kind == "mod":
            for dep in v.get("dependencies") or []:
                if dep.get("dependency_type") == "required" and dep.get("project_id"):
                    nxt.append((dep["project_id"], "", "mod"))
        with lock:
            planned.append((entry, f, kind, what))
        return nxt

    queue = []
    for w in wants:
        if w[0] not in seen:
            seen.add(w[0])
            queue.append(w)
    with ThreadPoolExecutor(max_workers=6) as ex:
        while queue:
            if cancel is not None and cancel.is_set():
                break
            nxt = []
            for deps in ex.map(plan_one, queue):
                for d in deps:
                    if d[0] not in seen:
                        seen.add(d[0])
                        nxt.append(d)
            queue = nxt
    tasks = [(f["url"], safe_join(os.path.join(inst.game_dir, KINDS[kind][1]), e["filename"]),
              (f.get("hashes") or {}).get("sha1"), f.get("size")) for e, f, kind, _w in planned]
    download_many(tasks, (lambda d, t: progress("Установка", d, t)) if progress else None, cancel, workers=6)
    entries = []
    for e, _f, _k, what in planned:
        if not any(m.get("filename") == e["filename"] and entry_kind(m) == entry_kind(e) for m in inst.mods):
            inst.mods.append(e)
            entries.append(e)
            if log:
                log("Установлено (%s): %s" % (what, e["title"]))
    inst.save()
    return entries, skipped


def install_modpack(store, project_id, title="", log=None, progress=None, cancel=None):
    """Скачивает последнюю версию сборки с Modrinth и превращает её в новую сборку лаунчера."""
    url = "%s/project/%s/version" % (endpoints.MODRINTH_API, urllib.parse.quote(project_id))
    versions = get_json(url)
    if not versions:
        raise ModError("У этой сборки нет доступных версий")
    v = next((x for x in versions if x.get("version_type") == "release"), versions[0])
    files = [f for f in v.get("files", []) if f.get("filename", "").endswith(".mrpack")]
    if not files:
        raise ModError("В версии нет файла .mrpack")
    f = files[0]
    dest = safe_join(os.path.join(store.cache, "modpacks"), os.path.basename(f["filename"]))
    if progress:
        progress("Скачиваю сборку", 0, 0)
    download(f["url"], dest, (f.get("hashes") or {}).get("sha1"), f.get("size"), cancel=cancel)
    return import_mrpack(store, dest, log, progress, cancel)


def import_mrpack(store, path, log=None, progress=None, cancel=None):
    """Создаёт сборку из файла .mrpack (формат Modrinth)."""
    with zipfile.ZipFile(path) as zf:
        try:
            idx = json.loads(zf.read("modrinth.index.json").decode("utf-8"))
        except KeyError:
            raise ModError("В архиве нет modrinth.index.json — это не .mrpack")
        deps = idx.get("dependencies") or {}
        mc = deps.get("minecraft")
        if not mc:
            raise ModError("В сборке не указана версия Minecraft")
        loader, lv = "vanilla", ""
        for key, name in (("fabric-loader", "fabric"), ("quilt-loader", "quilt"),
                          ("neoforge", "neoforge"), ("forge", "forge")):
            if key in deps:
                loader, lv = name, deps[key]
                break
        inst = create_instance(store, idx.get("name") or os.path.splitext(os.path.basename(path))[0],
                               mc, loader, lv)
        try:
            tasks, mod_entries = [], []
            for f in idx.get("files", []):
                if (f.get("env") or {}).get("client") == "unsupported":
                    continue
                dest = safe_join(inst.game_dir, f["path"])
                tasks.append((f["downloads"][0], dest, (f.get("hashes") or {}).get("sha1"), f.get("fileSize")))
                if f["path"].replace("\\", "/").startswith("mods/"):
                    name = os.path.basename(f["path"])
                    mod_entries.append({"project_id": "", "version_id": "", "filename": name, "title": name})
            if log:
                log("Скачиваю файлы сборки: %d" % len(tasks))
            download_many(tasks, (lambda d, t: progress("Файлы сборки", d, t)) if progress else None, cancel)
            for prefix in ("overrides/", "client-overrides/"):
                for name in zf.namelist():
                    if name.startswith(prefix) and not name.endswith("/"):
                        dest = safe_join(inst.game_dir, name[len(prefix):])
                        os.makedirs(os.path.dirname(dest), exist_ok=True)
                        with zf.open(name) as src, open(dest, "wb") as out:
                            shutil.copyfileobj(src, out)
            inst.mods = mod_entries
            inst.save()
        except BaseException:
            delete_instance(inst)
            raise
    return inst
