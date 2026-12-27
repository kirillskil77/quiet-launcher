"""Проверка связи с серверами лаунчера: `quiet-launcher --diagnose`. Печатает понятный отчёт, что именно не работает."""
import socket
import ssl
import sys
import time

from . import util

HOSTS = ("api.modrinth.com", "cdn.modrinth.com", "launchermeta.mojang.com", "resources.download.minecraft.net")


def _line(ok, text):
    print(("  [ok]   " if ok else "  [FAIL] ") + text)


def check_host(host, timeout=8):
    print(host)
    try:
        infos = util._orig_getaddrinfo(host, 443, 0, socket.SOCK_STREAM)
    except OSError as e:
        _line(False, "DNS: %s" % e)
        return False
    v4 = sorted(set(i[4][0] for i in infos if i[0] == socket.AF_INET))
    v6 = sorted(set(i[4][0] for i in infos if i[0] == socket.AF_INET6))
    _line(bool(infos), "DNS: IPv4 %s; IPv6 %s" % (", ".join(v4[:2]) or "нет", ", ".join(v6[:1]) or "нет"))
    good = False
    for fam, name, addrs in ((socket.AF_INET, "IPv4", v4), (socket.AF_INET6, "IPv6", v6)):
        if not addrs:
            continue
        t = time.time()
        try:
            s = socket.socket(fam, socket.SOCK_STREAM)
            s.settimeout(timeout)
            s.connect((addrs[0], 443))
            s.close()
            _line(True, "соединение по %s: %.0f мс" % (name, (time.time() - t) * 1000))
            good = good or fam == socket.AF_INET
        except OSError as e:
            _line(False, "соединение по %s: %s" % (name, e))
    try:
        t = time.time()
        with util._get("https://%s/" % host, timeout) as r:
            r.read(1)
        _line(True, "HTTPS: ответ получен за %.0f мс" % ((time.time() - t) * 1000))
        return True
    except Exception as e:                                # noqa: BLE001 — любая причина нужна в отчёте
        hint = util.explain_network_error(e)
        _line(False, "HTTPS: %s%s" % (e, ("  -> " + hint) if hint else ""))
        return good and False


def run():
    print("Системное время: %s (UTC %s)" % (time.strftime("%Y-%m-%d %H:%M:%S"), time.strftime("%H:%M", time.gmtime())))
    print("OpenSSL: %s; Python %s" % (ssl.OPENSSL_VERSION, sys.version.split()[0]))
    ok = all([check_host(h) for h in HOSTS])
    print("\nИтог: %s" % ("всё в порядке" if ok else "есть проблемы, пришлите этот текст разработчику"))
    return 0 if ok else 1
