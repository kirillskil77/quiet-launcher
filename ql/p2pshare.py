"""Прямое подключение друзей к вашему миру без ретранслятора: сервер «Друзья» только передаёт друзьям короткие записки
с кодами соединения, а дальше лаунчеры пробивают NAT и гоняют трафик Minecraft напрямую.

Как это идёт:
  гость → записка «хочу зайти» (его код) → хозяин видит её при опросе → отвечает запиской со своим кодом →
  оба одновременно шлют пробивочные пакеты → канал готов → игра гостя подключается к 127.0.0.1:порт его лаунчера,
  а лаунчер хозяина соединяет канал с фильтром ников (lanshare.Gate), как и при обычной раздаче.
"""
import threading
import time

from . import p2p

POLL_SECONDS = 4.0           # как часто хозяин заглядывает в «почту» (пока раздаёт мир)
ANSWER_WAIT = 25.0           # сколько гость ждёт ответа хозяина
PUNCH_TIMEOUT = 25.0
MAX_GUESTS = 6


def explain_failure(my_nat, peer_nat=""):
    if "symmetric" in (my_nat, peer_nat):
        who = "у вас" if my_nat == "symmetric" else "у друга"
        return ("%s роутер не пропускает прямые соединения (симметричный NAT). Попросите друга раздать мир другим способом "
                "или сыграйте через общий адрес." % who.capitalize())
    return ("Прямое соединение не получилось. Частые причины: у друга закрыт лаунчер или мир, строгий роутер или файрвол, "
            "VPN включён только у одного из вас.")


class Link(object):
    """Готовый канал гостя: порт на этом компьютере, к которому подключается игра."""

    def __init__(self, probe, session, listener):
        self.probe, self.session, self.listener = probe, session, listener
        self.port = listener.port

    @property
    def alive(self):
        return self.session.alive

    def close(self):
        try:
            self.listener.close()
        finally:
            self.session.close()


def connect(api, friend_id, log=None, stop=None, answer_wait=ANSWER_WAIT, punch_timeout=PUNCH_TIMEOUT):
    """Гость: соединяется с раздающим другом. Возвращает Link; бросает p2p.P2PError с причиной по-русски."""
    log = log or (lambda *_: None)
    stop = stop or threading.Event()
    pr = p2p.Probe(log)
    try:
        code, pub, nat = pr.make_my_code()
        log("Прямое соединение: мой адрес снаружи %s:%d, NAT: %s" % (pub[0], pub[1], nat))
        try:
            api.p2p_signal(friend_id, "offer", code)
        except Exception as e:                              # FriendsError и сетевые сбои
            if "Не найдено" in str(e):                      # так отвечает старый код сервера «Друзья»: маршрута /p2p там нет
                raise p2p.P2PError("Сервер «Друзья» ещё не обновлён для прямого соединения. Хозяин сервера должен вставить "
                                   "новый worker.js в Cloudflare и нажать Deploy (описано в server/README.md).")
            raise p2p.P2PError("Не удалось передать запрос другу: %s" % e)
        answer, deadline, last_offer = None, time.time() + answer_wait, time.time()
        while time.time() < deadline and not stop.is_set():
            try:
                answer = api.p2p_answer(friend_id).get("code")
            except Exception as e:
                log("Опрос ответа: %s" % e)
            if answer:
                break
            if time.time() - last_offer > 10:               # записку могли не увидеть: повторяем
                last_offer = time.time()
                try:
                    api.p2p_signal(friend_id, "offer", code)
                except Exception:
                    pass
            stop.wait(1.0)
        if stop.is_set():
            raise p2p.P2PError("Отменено")
        if not answer:
            raise p2p.P2PError("Друг не ответил за %d с. Проверьте, что у него запущена игра, мир открыт для сети и "
                               "включена раздача." % answer_wait)
        try:
            peer = p2p.parse_code(answer)
        except ValueError as e:
            raise p2p.P2PError("Друг прислал испорченный код: %s" % e)
        key = p2p.derive_key(pr.nonce, peer["nonce"])
        addr = p2p.punch(pr.sock, peer["candidates"], key, timeout=punch_timeout, log=log, stop=stop)
        if not addr:
            raise p2p.P2PError(explain_failure(nat, peer["nat"]))
        sess = p2p.Session(pr.sock, addr, key, False, log=log)
        try:
            listener = p2p.GuestListener(sess, 0, log)
        except OSError as e:
            sess.close()
            raise p2p.P2PError("Не удалось открыть локальный порт: %s" % e)
        log("Прямое соединение с другом установлено")
        return Link(pr, sess, listener)
    except BaseException:
        if not getattr(pr, "session", None):
            pr.close()
        raise


class Hub(object):
    """Хозяин: принимает записки от друзей и поднимает для каждого гостя свой канал к фильтру ников."""

    def __init__(self, api, gate_port_fn, log=None, on_change=None, poll=POLL_SECONDS):
        self.api, self.gate_port_fn = api, gate_port_fn
        self.log = log or (lambda *_: None)
        self.on_change = on_change or (lambda: None)
        self.poll = poll
        self.stop_ev = threading.Event()
        self.sessions = []
        self.pending = 0
        self.errors = 0
        self._seen = {}
        self._lock = threading.Lock()
        self._thread = None

    @staticmethod
    def check(log=None):
        """Проверка перед запуском: (можно ли надеяться на прямое соединение, тип NAT, пояснение)."""
        pr = p2p.Probe(log)
        try:
            pr.make_my_code()
        except p2p.P2PError as e:
            return False, "unknown", str(e)
        finally:
            pr.close()
        if pr.nat == "symmetric":
            return False, "symmetric", "ваш роутер не пропускает прямые соединения (симметричный NAT)"
        return True, pr.nat, ""

    def start(self):
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self):
        self.stop_ev.set()
        with self._lock:
            sessions, self.sessions = self.sessions, []
        for s in sessions:
            s.close()

    @property
    def guests(self):
        with self._lock:
            return len([s for s in self.sessions if s.alive])

    def _loop(self):
        while not self.stop_ev.wait(self.poll):
            try:
                offers = self.api.p2p_inbox().get("offers", [])
                self.errors = 0
            except Exception as e:                           # сервер недоступен: тихо повторяем
                self.errors += 1
                if self.errors in (1, 10):
                    self.log("Раздача мира: не удалось проверить запросы друзей: %s" % e)
                continue
            for o in offers:
                self._take(o)

    def _take(self, offer):
        key = offer.get("code", "")[:80]
        now = time.time()
        with self._lock:
            self._seen = dict((k, t) for k, t in self._seen.items() if now - t < 120)
            if key in self._seen or self.pending + len([s for s in self.sessions if s.alive]) >= MAX_GUESTS:
                return
            self._seen[key] = now
            self.pending += 1
        threading.Thread(target=self._serve, args=(offer,), daemon=True).start()

    def _serve(self, offer):
        nick = offer.get("nick", "друг")
        pr = None
        try:
            self.log("Друг %s хочет зайти: пробую прямое соединение" % nick)
            peer = p2p.parse_code(offer.get("code", ""))
            pr = p2p.Probe(self.log)
            code, _pub, _nat = pr.make_my_code()
            self.api.p2p_signal(offer["from"], "answer", code)
            key = p2p.derive_key(pr.nonce, peer["nonce"])
            addr = p2p.punch(pr.sock, peer["candidates"], key, timeout=PUNCH_TIMEOUT, log=self.log, stop=self.stop_ev)
            if not addr:
                self.log("Прямое соединение с %s не получилось (%s)" % (nick, explain_failure(pr.nat, peer["nat"])))
                pr.close()
                return
            sess = p2p.Session(pr.sock, addr, key, True, on_open=self._on_open, log=self.log)
            with self._lock:
                self.sessions = [s for s in self.sessions if s.alive] + [sess]
            self.log("Прямое соединение с %s установлено" % nick)
            self.on_change()
        except Exception as e:                              # любая ошибка одного гостя не должна ронять раздачу
            self.log("Прямое соединение с %s: %s" % (nick, e))
            if pr is not None:
                pr.close()
        finally:
            with self._lock:
                self.pending -= 1

    def _on_open(self, stream):
        port = self.gate_port_fn()
        if not port:
            stream.abort()
            return
        p2p.host_side(None, port, self.log)(stream)
