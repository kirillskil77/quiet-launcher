"""UPnP: лаунчер сам просит роутер пробросить порт. Только стандартная библиотека.
Работает не у всех: у провайдеров с общим внешним адресом (CGNAT) пробросить порт нельзя."""
import ipaddress
import re
import socket
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

SSDP = ("239.255.255.250", 1900)
ST = "urn:schemas-upnp-org:device:InternetGatewayDevice:1"
SERVICES = ("urn:schemas-upnp-org:service:WANIPConnection:1", "urn:schemas-upnp-org:service:WANIPConnection:2",
            "urn:schemas-upnp-org:service:WANPPPConnection:1")

_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))      # роутер — в локальной сети, прокси не нужен


class UpnpError(Exception):
    pass


def discover(timeout=2.0, target=None):
    """Адрес описания шлюза (LOCATION) или None. target=(host, port) — для проверки без широковещания."""
    msg = ("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: \"ssdp:discover\"\r\nMX: 1\r\nST: %s\r\n\r\n" % ST)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(timeout)
    try:
        s.sendto(msg.encode("ascii"), target or SSDP)
        while True:
            data, _addr = s.recvfrom(4096)
            m = re.search(r"(?im)^location:\s*(\S+)", data.decode("utf-8", "replace"))
            if m:
                return m.group(1)
    except socket.timeout:
        return None
    except OSError:
        return None
    finally:
        s.close()


class Gateway(object):
    def __init__(self, location):
        self.location = location
        try:
            with _opener.open(location, timeout=4) as r:
                root = ET.fromstring(r.read())
        except Exception as e:
            raise UpnpError("описание роутера не прочиталось: %s" % e)
        self.control = self.service = None
        for svc in root.iter():
            if svc.tag.endswith("}service") or svc.tag == "service":
                kids = {c.tag.split("}")[-1]: (c.text or "").strip() for c in svc}
                if kids.get("serviceType") in SERVICES and kids.get("controlURL"):
                    self.service = kids["serviceType"]
                    self.control = urllib.parse.urljoin(location, kids["controlURL"])
                    break
        if not self.control:
            raise UpnpError("роутер не поддерживает проброс портов (UPnP выключен?)")
        self.host = urllib.parse.urlparse(location).hostname

    def _soap(self, action, args):
        body = ('<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
                's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body><u:%s xmlns:u="%s">%s</u:%s>'
                '</s:Body></s:Envelope>' % (action, self.service, "".join("<%s>%s</%s>" % (k, v, k) for k, v in args), action))
        req = urllib.request.Request(self.control, body.encode("utf-8"), {
            "Content-Type": 'text/xml; charset="utf-8"', "SOAPAction": '"%s#%s"' % (self.service, action)})
        try:
            with _opener.open(req, timeout=5) as r:
                return r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            text = e.read().decode("utf-8", "replace")
            m = re.search(r"<errorDescription>(.*?)</errorDescription>", text)
            raise UpnpError(m.group(1) if m else "роутер ответил ошибкой %s" % e.code)
        except Exception as e:
            raise UpnpError("роутер не ответил: %s" % e)

    def external_ip(self):
        m = re.search(r"<NewExternalIPAddress>(.*?)</NewExternalIPAddress>", self._soap("GetExternalIPAddress", []))
        return m.group(1).strip() if m else ""

    def local_ip(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect((self.host, 9))
            return s.getsockname()[0]
        finally:
            s.close()

    def add(self, ext_port, int_port, desc="Quiet Launcher"):
        ip = self.local_ip()
        for lease in ("0", "7200"):             # часть роутеров не принимает бессрочную аренду
            try:
                self._soap("AddPortMapping", [
                    ("NewRemoteHost", ""), ("NewExternalPort", ext_port), ("NewProtocol", "TCP"),
                    ("NewInternalPort", int_port), ("NewInternalClient", ip), ("NewEnabled", 1),
                    ("NewPortMappingDescription", desc), ("NewLeaseDuration", lease)])
                return ip
            except UpnpError as e:
                err = e
        raise err

    def remove(self, ext_port):
        try:
            self._soap("DeletePortMapping", [("NewRemoteHost", ""), ("NewExternalPort", ext_port), ("NewProtocol", "TCP")])
        except UpnpError:
            pass


def is_public(ip):
    """Реальный внешний адрес, а не серый адрес провайдера (CGNAT, 100.64.0.0/10) или домашний."""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if a in ipaddress.ip_network("100.64.0.0/10"):
        return False
    return not (a.is_private or a.is_loopback or a.is_link_local or a.is_unspecified or a.is_reserved)


def open_port(port, ext_port=None, location=None, desc="Quiet Launcher"):
    """Пробрасывает порт. Возвращает (Gateway, внешний_ip, внешний_порт) или бросает UpnpError с понятным текстом."""
    loc = location or discover()
    if not loc:
        raise UpnpError("роутер не отвечает на UPnP (выключен в настройках роутера или его нет)")
    gw = Gateway(loc)
    ext = ext_port or port
    gw.add(ext, port, desc)
    ip = gw.external_ip()
    if not is_public(ip):
        gw.remove(ext)
        raise UpnpError("у вашего провайдера общий внешний адрес (%s): прямое подключение невозможно" % (ip or "неизвестен"))
    return gw, ip, ext
