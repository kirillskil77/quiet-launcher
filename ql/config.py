"""Папки лаунчера, настройки и список аккаунтов."""
import os
import sys
import threading

from .util import os_name, read_json, write_json

DEFAULT_SETTINGS = {
    "ms_client_id": "",       # Azure client id для входа через Microsoft (см. README)
    "ram_mb": 2048,
    "java_path": "",          # пусто = подобрать автоматически
    "use_zulu": True,         # для Minecraft 1.17+ на Windows ставить Java Zulu 21 (работает и на Windows 7)
    "animations": True,       # анимированный фон и плавные эффекты (в игре и при сворачивании не работают)
    "check_updates": True,    # раз в несколько часов смотреть, нет ли новой версии лаунчера
    "update_checked": 0,
    "share_world": False,     # раздавать открытый для сети мир друзьям (бета)
    "share_mode": "friends",  # friends — только друзья и ники из списка; all — все, у кого есть адрес
    "share_extra": "",        # дополнительные ники через запятую
    "share_method": "auto",   # auto (напрямую + запасной) / p2p / relay / upnp
    "share_relay": "bore.pub",
    "update_offered": "",     # версия, о которой уже показывали окно
    "welcome_seen": "",       # версия, для которой уже показывали приветствие
    "jvm_tuning": True,       # параметры JVM для ровного FPS (G1, куча сразу нужного размера)
    "jvm_args": "",
    "theme": "black",         # см. theme.THEMES (применяется после перезапуска)
    "accent": "#4f8f6a",
    "layout": "classic",      # classic / right / compact (применяется сразу)
    "shape": "round",         # round / soft / square — скругление углов (после перезапуска)
    "background": "lava",     # lava — живой фон, none — ровный (после перезапуска)
    "font": "default",        # default / mono (после перезапуска)
    "perf_preset": "default", # default / balanced / fps / lowend
    "backup_worlds": True,
    "backup_keep": 3,
    "show_snapshots": False,
    "last_instance": "",
    "last_account": "",
}


def user_data_dir():
    """Папка данных пользователя: %APPDATA%, ~/Library/Application Support или ~/.local/share."""
    n = os_name()
    if n == "windows":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
    elif n == "osx":
        base = os.path.join(os.path.expanduser("~"), "Library", "Application Support")
    else:
        base = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "QuietLauncher")


LOCATION_FILE = "location.json"


def custom_home():
    """Папка данных, выбранная пользователем (указатель лежит в стандартной папке пользователя), или None."""
    data = read_json(os.path.join(user_data_dir(), LOCATION_FILE), {}) or {}
    path = data.get("path") if isinstance(data, dict) else None
    if not path or not isinstance(path, str) or not os.path.isabs(path):
        return None
    try:
        os.makedirs(path, exist_ok=True)
        probe = os.path.join(path, ".w")
        with open(probe, "w") as f:
            f.write("1")
        os.remove(probe)
    except OSError:
        return None                                  # диск отключён или нет прав: работаем из обычной папки
    return path


def set_custom_home(path):
    """Запоминает папку данных на следующие запуски; None — вернуть стандартную."""
    anchor = os.path.join(user_data_dir(), LOCATION_FILE)
    if not path:
        try:
            os.remove(anchor)
        except OSError:
            pass
        return
    os.makedirs(user_data_dir(), exist_ok=True)
    write_json(anchor, {"path": path})


def default_home(use_custom=True):
    env = os.environ.get("QL_HOME")
    if env:
        return env
    chosen = custom_home() if use_custom else None
    if chosen:
        return chosen
    if getattr(sys, "frozen", False) and os_name() != "windows":
        return user_data_dir()                       # внутри .app / AppImage писать нельзя и не нужно
    if os_name() == "osx" and not getattr(sys, "frozen", False):
        # запуск из исходников на Mac: данные в ~/Library, чтобы замена папки проекта (новая версия) их не стирала;
        # если рядом уже есть старая папка data с данными, продолжаем работать с ней
        old = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
        try:
            if os.path.isdir(old) and [n for n in os.listdir(old) if n != ".w"]:
                return old
        except OSError:
            pass
        return user_data_dir()
    if getattr(sys, "frozen", False):
        base = os.path.dirname(sys.executable)
    else:
        base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    home = os.path.join(base, "data")
    try:  # портативная папка, если в неё можно писать
        os.makedirs(home, exist_ok=True)
        probe = os.path.join(home, ".w")
        with open(probe, "w") as f:
            f.write("1")
        os.remove(probe)
        return home
    except OSError:
        return user_data_dir()


class Store:
    def __init__(self, home=None):
        self.home = home or default_home()
        self.shared = os.path.join(self.home, "shared")
        self.versions = os.path.join(self.shared, "versions")
        self.libraries = os.path.join(self.shared, "libraries")
        self.assets = os.path.join(self.shared, "assets")
        self.runtime = os.path.join(self.shared, "runtime")
        self.instances = os.path.join(self.home, "instances")
        self.cache = os.path.join(self.home, "cache")
        for d in (self.versions, self.libraries, self.assets, self.runtime, self.instances, self.cache):
            os.makedirs(d, exist_ok=True)
        self._lock = threading.Lock()
        self._settings_file = os.path.join(self.home, "settings.json")
        self._accounts_file = os.path.join(self.home, "accounts.json")
        self.settings = dict(DEFAULT_SETTINGS)
        self.settings.update(read_json(self._settings_file, {}) or {})
        self.accounts = read_json(self._accounts_file, []) or []

    def save_settings(self):
        with self._lock:
            write_json(self._settings_file, self.settings)

    def save_accounts(self):
        with self._lock:
            write_json(self._accounts_file, self.accounts)

    def find_account(self, acc_id):
        for a in self.accounts:
            if a.get("id") == acc_id:
                return a
        return None
