"""Вкладка «Друзья» и окно с модами друга."""
import logging
import threading
import tkinter as tk
from tkinter import ttk, messagebox

from . import APP_NAME, lanshare, mods, p2p, p2pshare
from .dialogs import Dialog
from .friends import Friends, FriendsError, collect_projects, collect_builds
from .theme import PANEL, MUTED, FONT as FONT_NAME
from .widgets import RoundButton as Button, RoundCombo as Combobox, RoundEntry as Entry, Switch as Checkbutton

REFRESH_MS = 60000
MODES = ("только друзей", "всех, у кого есть адрес")
METHODS = {"auto": "авто (напрямую + запасной)", "p2p": "только напрямую", "relay": "ретранслятор", "upnp": "UPnP"}


class _Status(tk.StringVar):
    """Сообщение вкладки: хранится как обычная строка (для экрана входа) и дублируется в строку состояния окна,
    чтобы на главном экране не занимать место у списка друзей."""

    def __init__(self, app):
        tk.StringVar.__init__(self, value="")
        self.app = app

    def set(self, text):
        tk.StringVar.set(self, text)
        if text and hasattr(self.app, "status"):          # при создании вкладки строки состояния ещё нет
            self.app.set_status(text)


class FriendsTab(object):
    """Строит содержимое вкладки и живёт, пока открыто окно лаунчера."""

    def __init__(self, app, tree_factory):
        self.app = app
        self.api = Friends(app.store)
        self._tree = tree_factory
        self.frame = ttk.Frame(app.nb, style="Panel.TFrame", padding=(14, 8, 14, 12))
        self.data = None
        self.busy = False
        self.joining = False
        self.link = None
        self.share = tk.BooleanVar(value=False)
        self.presence = tk.BooleanVar(value=False)
        self.code_var = tk.StringVar()
        self.nick_var = tk.StringVar()
        self.add_var = tk.StringVar()
        self.note = _Status(app)
        st = app.store.settings
        self.world = tk.BooleanVar(value=bool(st.get("share_world")))
        self.world_text = self.note
        self.mode_var = tk.StringVar(value=MODES[0] if st.get("share_mode", "friends") == "friends" else MODES[1])
        self.extra_var = tk.StringVar(value=st.get("share_extra", ""))
        self.method_var = tk.StringVar(value=METHODS.get(st.get("share_method", "auto"), METHODS["auto"]))
        self.relay_var = tk.StringVar(value=st.get("share_relay", lanshare.DEFAULT_RELAY))
        self._build()
        self.frame.after(REFRESH_MS, self._tick)

    # --- построение
    def _build(self):
        for w in self.frame.winfo_children():
            w.destroy()
        if not self.api.registered:
            self._build_signup()
        else:
            self._build_main()

    def _build_signup(self):
        f = self.frame
        ttk.Label(f, text="Друзья в Quiet Launcher", style="Panel.TLabel", font=(FONT_NAME, 12, "bold")).pack(anchor="w")
        ttk.Label(f, wraplength=560, justify="left", style="PanelNote.TLabel", text=(
            "Добавляйте друзей по коду и смотрите, какие моды стоят у них, чтобы поставить такие же в один клик. "
            "Пароль не нужен: на сервер уходят только ник, код и список друзей. Список ваших модов и статус "
            "«в сети» отправляются, только если вы сами это включите. Файлы никому не передаются, "
            "моды ставятся из каталога Modrinth.")).pack(anchor="w", pady=(6, 12))
        ttk.Label(f, text="Ваш ник для друзей (2–20 символов)", style="Panel.TLabel").pack(anchor="w")
        row = ttk.Frame(f, style="Panel.TFrame")
        row.pack(fill="x", pady=(4, 8))
        acc = self.app.current_account()
        if not self.nick_var.get():
            self.nick_var.set(acc["name"] if acc and 2 <= len(acc["name"]) <= 20 else "")
        Entry(row, textvariable=self.nick_var, width=22).pack(side="left")
        Button(row, text="Создать профиль", style="Accent.TButton", command=self.signup).pack(side="left", padx=10)
        ttk.Label(f, textvariable=self.note, style="PanelNote.TLabel", wraplength=560).pack(anchor="w")

    def _build_main(self):
        f = self.frame
        p = self.api.profile
        head = ttk.Frame(f, style="Panel.TFrame")
        head.pack(fill="x")
        ttk.Label(head, text="Вы: %s" % p["nick"], style="Panel.TLabel", font=(FONT_NAME, 11, "bold")).pack(side="left")
        ttk.Label(head, text="  ваш код:", style="PanelNote.TLabel").pack(side="left")
        ttk.Label(head, text=p["code"], style="Panel.TLabel", font=(FONT_NAME, 11, "bold")).pack(side="left", padx=(4, 8))
        Button(head, text="Копировать", command=self.copy_code).pack(side="left")
        Button(head, text="Добавить по коду", command=self.add_friend).pack(side="right")
        Entry(head, textvariable=self.add_var, width=14).pack(side="right", padx=(0, 6))
        sw = ttk.Frame(f, style="Panel.TFrame")
        sw.pack(fill="x", pady=(6, 4))
        Checkbutton(sw, variable=self.share, bg=PANEL, text="Показывать друзьям мои моды",
                    command=self.privacy_changed).pack(side="left", padx=(0, 18))
        Checkbutton(sw, variable=self.presence, bg=PANEL, text="Показывать, что я в лаунчере",
                    command=self.privacy_changed).pack(side="left")
        self._build_world(f)
        row = ttk.Frame(f, style="Panel.TFrame")
        row.pack(side="bottom", fill="x", pady=(8, 0))
        Button(row, text="Принять", command=lambda: self.answer(True)).pack(side="left")
        Button(row, text="Отклонить", command=lambda: self.answer(False)).pack(side="left", padx=6)
        Button(row, text="Присоединиться", command=self.join).pack(side="left")
        Button(row, text="Моды друга", command=self.show_mods).pack(side="left", padx=6)
        Button(row, text="Удалить", command=self.remove).pack(side="left")
        Button(row, text="Выйти из профиля", command=self.leave).pack(side="right")
        box, self.tree = self._tree(f, [("name", "Ник", 260), ("state", "Состояние", 200)], 6)
        box.pack(fill="both", expand=True)
        self.tree.tag_configure("group", foreground=MUTED)
        self._fill()

    def _build_world(self, f):
        box = ttk.Frame(f, style="Panel.TFrame")
        box.pack(fill="x", pady=(2, 2))
        Checkbutton(box, variable=self.world, bg=PANEL, text="Раздавать мой мир друзьям (бета)",
                    command=self.world_toggled).pack(side="left")
        Button(box, text="Настройки раздачи", command=self.open_world_settings).pack(side="right")
        Button(box, text="Копировать адрес", command=self.copy_address).pack(side="right", padx=6)
        self._world_text()

    def open_world_settings(self):
        WorldDialog(self.app, self)

    # --- раздача мира
    def world_settings_changed(self):
        st = self.app.store.settings
        st["share_mode"] = "friends" if self.mode_var.get() == MODES[0] else "all"
        st["share_extra"] = self.extra_var.get()[:200]
        st["share_method"] = next((k for k, v in METHODS.items() if v == self.method_var.get()), "auto")
        if st["share_mode"] == "all":
            self.world_text.set("Внимание: зайти сможет любой, кто узнает адрес.")
        else:
            self._world_text()
        self.app.store.save_settings()

    def world_toggled(self):
        st = self.app.store.settings
        st["share_world"] = bool(self.world.get())
        self.app.store.save_settings()
        if self.world.get():
            if self.api.registered and not self.presence.get():
                self.presence.set(True)                  # без показа «я в лаунчере» друзья не увидят адрес
                self.privacy_changed()
            if self.app.proc is not None and self.app.current:
                self.app.lan.start(self.app.current.game_dir, scan_existing=True)
        else:
            self.app.lan.stop()
        self._world_text()

    def _world_text(self):
        lan = self.app.lan if hasattr(self.app, "lan") else None
        if lan is not None and lan.text and self.world.get():
            self.world_text.set(lan.text)
        elif self.world.get():
            self.world_text.set("Включено: запустите игру и откройте мир для сети.")
        else:
            self.world_text.set("Выключено.")

    def current_status(self):
        lan = self.app.lan
        if lan.state == "up" and (lan.address or lan.p2p):
            return lanshare.status_for(lan.address, self.app.lan_version, lan.p2p) or "играет"
        return "играет" if self.app.proc is not None else "в лаунчере"

    def share_changed(self):
        """Вызывается из главного потока, когда раздача сменила состояние: обновляем текст и сразу сообщаем друзьям."""
        self._world_text()
        if self.api.registered and self.presence.get():
            st = self.current_status()
            threading.Thread(target=lambda: self._safe(lambda: self.api.heartbeat(st)), daemon=True).start()

    def copy_address(self):
        addr = self.app.lan.address
        if not addr and self.app.lan.p2p:
            self.note.set("Адрес не нужен: друзья заходят кнопкой «Присоединиться» в этой вкладке")
            return
        if not addr:
            self.note.set("Адреса пока нет: откройте мир для сети")
            return
        self.app.clipboard_clear()
        self.app.clipboard_append(addr)
        self.note.set("Адрес скопирован")

    def join(self):
        kind, uid = self._selected()
        if kind != "fr":
            self.note.set("Выберите друга, который раздаёт мир")
            return
        friend = next((u for u in (self.data or {}).get("friends", []) if u["id"] == uid), None)
        w = lanshare.parse_world(friend["status"]) if friend and friend["online"] else None
        if not w:
            self.note.set("Этот друг сейчас не раздаёт мир")
            return
        addr, ver = w["addr"], w["ver"]
        if self.app.proc is not None:
            self.note.set("Игра уже запущена: закройте её и попробуйте снова")
            return
        if self.joining:
            self.note.set("Соединение уже устанавливается")
            return
        inst = self.app.current
        if not inst:
            self.note.set("Сначала создайте сборку")
            return
        text = "Запустить «%s» (Minecraft %s) и зайти в мир друга %s?" % (inst.name, inst.mc_version, friend["nick"])
        if ver and ver != inst.mc_version:
            text += "\n\nУ друга Minecraft %s, у выбранной сборки %s: зайти, скорее всего, не получится." % (ver, inst.mc_version)
        text += "\n\nЕсли у друга есть моды, поставьте такие же («Моды друга»)."
        if not messagebox.askokcancel(APP_NAME, text, parent=self.app):
            return
        if w["p2p"]:
            self._join_direct(friend, addr)
        else:
            self.app.play(join=addr)

    JOIN_LIMIT = 70                                          # секунд: дольше попытка не длится, что бы ни случилось в сети

    def _join_direct(self, friend, fallback_addr):
        """Прямое соединение: до запуска игры устанавливаем канал, игра заходит на 127.0.0.1:порт канала."""
        self.joining = True
        self._join_id = getattr(self, "_join_id", 0) + 1
        jid, stop = self._join_id, threading.Event()
        self._join_stop = stop
        self.note.set("Соединяюсь с %s напрямую… это занимает до минуты, оба лаунчера должны быть открыты" % friend["nick"])
        self.app.set_status("Соединяюсь с другом…")
        self.app.log("Прямое соединение с %s: начало" % friend["nick"])
        self.close_link()

        def alive():
            return self.joining and self._join_id == jid

        def watchdog():                                      # страховка: зависший сетевой вызов не должен блокировать кнопку навсегда
            if alive():
                stop.set()
                self.app.log("Прямое соединение: превышено время ожидания")
                self._join_failed(friend, fallback_addr, "Время ожидания вышло (%d с). Проверьте, что у друга запущена "
                                  "раздача мира, и попробуйте ещё раз." % self.JOIN_LIMIT)
        self.app.after(self.JOIN_LIMIT * 1000, watchdog)

        def work():
            try:
                link = p2pshare.connect(self.api, friend["id"], self.app.log, stop=stop)
            except Exception as e:                           # P2PError и любые сбои сети
                msg = str(e)
                self.app.post(lambda: alive() and self._join_failed(friend, fallback_addr, msg))
                return

            def ready():
                if alive():
                    self._join_ready(link)
                else:                                        # опоздали: попытку уже сочли проваленной
                    link.close()
            self.app.post(ready)
        threading.Thread(target=work, daemon=True).start()

    def _join_failed(self, friend, fallback_addr, reason):
        self.joining = False
        self.app.set_status("Не удалось соединиться")
        if fallback_addr:
            self.note.set("Напрямую не вышло, пробую запасной адрес")
            self.app.log("Прямое соединение не получилось: " + reason)
            self.app.play(join=fallback_addr)
            return
        self.note.set("Не удалось соединиться напрямую")
        messagebox.showerror(APP_NAME, "Не удалось соединиться с %s.\n\n%s" % (friend["nick"], reason), parent=self.app)

    def _join_ready(self, link):
        self.joining = False
        self.link = link
        self.note.set("Соединение есть, запускаю игру")
        self.app.play(join="127.0.0.1:%d" % link.port)

    def close_link(self):
        link, self.link = self.link, None
        if link is not None:
            link.close()

    # --- действия
    def _async(self, work, done, quiet=False):
        if self.busy:
            return
        self.busy = True

        def run():
            try:
                res, err = work(), None
            except FriendsError as e:
                res, err = None, e
            except Exception as e:                       # сеть не должна ронять лаунчер
                res, err = None, FriendsError("Не удалось связаться с сервером: %s" % e)
            self.app.post(lambda: self._finish(done, res, err, quiet))
        threading.Thread(target=run, daemon=True).start()

    def _finish(self, done, res, err, quiet):
        self.busy = False
        if err is not None:
            if not quiet:
                self.note.set(str(err))
            return
        done(res)

    def signup(self):
        nick = self.nick_var.get().strip()
        self.note.set("Создаю профиль…")
        self._async(lambda: self.api.register(nick), lambda r: (self.note.set(""), self._build(), self.refresh()))

    def on_show(self):
        if not self.api.registered:
            acc = self.app.current_account()
            if not self.nick_var.get() and acc and 2 <= len(acc["name"]) <= 20:
                self.nick_var.set(acc["name"])
            return
        self.refresh()

    def refresh(self):
        if not self.api.registered:
            return
        def done(r):
            self.data = r
            self.share.set(r["me"]["share_mods"])
            self.presence.set(r["me"]["presence"])
            self._fill()
            if r["me"]["share_mods"]:
                self._push_projects()
        self._async(self.api.overview, done, quiet=True)

    def _push_projects(self):
        proj, builds = collect_projects(self.app.insts), collect_builds(self.app.insts)
        threading.Thread(target=lambda: self._safe(lambda: self.api.update(projects=proj, builds=builds)), daemon=True).start()

    @staticmethod
    def _safe(fn):
        try:
            fn()
        except Exception:
            pass

    def privacy_changed(self):
        share, pres = bool(self.share.get()), bool(self.presence.get())
        proj = collect_projects(self.app.insts) if share else []
        builds = collect_builds(self.app.insts) if share else []
        self.busy = False
        self._async(lambda: self.api.update(share_mods=share, presence=pres, projects=proj, builds=builds),
                    lambda r: self.note.set("Сохранено"))

    def copy_code(self):
        self.app.clipboard_clear()
        self.app.clipboard_append(self.api.profile["code"])
        self.note.set("Код скопирован")

    def add_friend(self):
        code = self.add_var.get().strip().upper()
        if not code:
            return
        def done(r):
            self.add_var.set("")
            self.note.set("Вы друзья с %s" % r["nick"] if r.get("friends") else "Заявка отправлена: %s" % r.get("nick", ""))
            self.refresh()
        self._async(lambda: self.api.request_friend(code), done)

    def _selected(self):
        sel = self.tree.selection()
        if not sel or ":" not in sel[0]:
            return None, None
        kind, uid = sel[0].split(":", 1)
        return kind, uid

    def answer(self, accept):
        kind, uid = self._selected()
        if kind != "in":
            self.note.set("Выберите входящую заявку в списке")
            return
        block = False
        if not accept:
            block = messagebox.askyesno(APP_NAME, "Заблокировать этого пользователя, чтобы он больше не слал заявки?",
                                        parent=self.app)
        self._async(lambda: self.api.respond(uid, accept, block), lambda r: self.refresh())

    def remove(self):
        kind, uid = self._selected()
        if kind == "out":
            self._async(lambda: self.api.cancel(uid), lambda r: self.refresh())
        elif kind == "fr":
            if messagebox.askyesno(APP_NAME, "Удалить из друзей?", parent=self.app):
                self._async(lambda: self.api.remove(uid), lambda r: self.refresh())
        else:
            self.note.set("Выберите друга или отправленную заявку")

    def show_mods(self):
        kind, uid = self._selected()
        if kind != "fr":
            self.note.set("Выберите друга в списке")
            return
        name = self.tree.item(self.tree.selection()[0], "text").strip()
        FriendModsDialog(self.app, self.api, uid, name)

    def leave(self):
        if messagebox.askyesno(APP_NAME, "Удалить профиль «Друзья»?\n\nДрузья, заявки и ваш код будут удалены "
                                         "с сервера безвозвратно.", parent=self.app):
            def done(_r):
                self.data = None
                self.note.set("")
                self._build()
            self._async(self.api.delete_account, done)

    # --- отображение
    def _fill(self):
        if not self.api.registered or not hasattr(self, "tree"):
            return
        t = self.tree
        t.delete(*t.get_children())
        d = self.data or {"friends": [], "incoming": [], "outgoing": []}
        if d["incoming"]:
            t.insert("", "end", iid="g1", text="  Заявки в друзья", values=("",), tags=("group",), open=True)
            for u in d["incoming"]:
                t.insert("g1", "end", iid="in:" + u["id"], text="  " + u["nick"], values=("хочет дружить",))
        t.insert("", "end", iid="g2", text="  Друзья (%d)" % len(d["friends"]), values=("",), tags=("group",), open=True)
        for u in d["friends"]:
            w = lanshare.parse_world(u["status"]) if u["online"] else None
            if w:
                state = "раздаёт мир" + ("  ·  Minecraft " + w["ver"] if w["ver"] else "") + ("  ·  напрямую" if w["p2p"] else "")
            else:
                state = (u["status"] or "в лаунчере") if u["online"] else "не в сети"
            if u["shares"]:
                state += "  ·  моды открыты"
            t.insert("g2", "end", iid="fr:" + u["id"], text="  " + u["nick"], values=(state,))
        if not d["friends"]:
            t.insert("g2", "end", text="  Пока никого — добавьте друга по его коду", values=("",))
        if d["outgoing"]:
            t.insert("", "end", iid="g3", text="  Отправленные заявки", values=("",), tags=("group",), open=True)
            for u in d["outgoing"]:
                t.insert("g3", "end", iid="out:" + u["id"], text="  " + u["nick"], values=("ждёт ответа",))

    def _tick(self):
        try:
            if self.api.registered:
                if self.app.nb.sel == self.app.friends_index:
                    self.refresh()
                if self.presence.get():
                    st = self.current_status()
                    threading.Thread(target=lambda: self._safe(lambda: self.api.heartbeat(st)), daemon=True).start()
        finally:
            self.frame.after(REFRESH_MS, self._tick)


class WorldDialog(Dialog):
    """Кого пускать в раздаваемый мир и каким способом открывать доступ."""

    def __init__(self, app, tab):
        self.tab = tab
        Dialog.__init__(self, app, "Раздача мира")

    def build(self, body):
        t = self.tab
        ttk.Label(body, text="Раздача мира", style="Title.TLabel").pack(anchor="w")
        ttk.Label(body, text="Создано, чтобы просто поиграть с друзьями, а не держать публичный сервер. "
                             "В игре: Esc → «Открыть для сети». Адрес увидят принятые друзья, у которых включён показ «я в лаунчере». "
                             "Если у друга другая версия Minecraft или нет ваших модов, зайти не получится.",
                  style="Muted.TLabel", wraplength=520, justify="left").pack(anchor="w", pady=(2, 10))
        g = ttk.Frame(body)
        g.pack(fill="x")
        ttk.Label(g, text="Пускать").grid(row=0, column=0, sticky="w", pady=4)
        cb = Combobox(g, textvariable=t.mode_var, values=MODES, state="readonly", width=26)
        cb.grid(row=0, column=1, sticky="w", padx=10)
        cb.combo.bind("<<ComboboxSelected>>", lambda _e: t.world_settings_changed())
        ttk.Label(g, text="Ещё ники (через запятую)").grid(row=1, column=0, sticky="w", pady=4)
        Entry(g, textvariable=t.extra_var, width=28).grid(row=1, column=1, sticky="w", padx=10)
        ttk.Label(g, text="Способ").grid(row=2, column=0, sticky="w", pady=4)
        cm = Combobox(g, textvariable=t.method_var, values=list(METHODS.values()), state="readonly", width=26)
        cm.grid(row=2, column=1, sticky="w", padx=10)
        cm.combo.bind("<<ComboboxSelected>>", lambda _e: t.world_settings_changed())
        ttk.Label(g, text="Порт мира вручную").grid(row=3, column=0, sticky="w", pady=4)
        pr = ttk.Frame(g)
        pr.grid(row=3, column=1, sticky="w", padx=10)
        self.port_var = tk.StringVar()
        Entry(pr, textvariable=self.port_var, width=8).pack(side="left")
        Button(pr, text="Использовать", command=self.use_port).pack(side="left", padx=8)
        ttk.Label(body, text="Только друзей: пускаем ники из вашего списка друзей, ваш ник и ники из поля выше. "
                             "«Авто»: друзья заходят напрямую через лаунчер, без посредников (ваш IP друзьям не показывается, нужен профиль во "
                             "вкладке «Друзья»). Запасной вариант: ретранслятор, а если прямая связь недоступна — ещё и UPnP (друзья увидят ваш IP).",
                  style="Muted.TLabel", wraplength=520, justify="left").pack(anchor="w", pady=(8, 0))
        row = ttk.Frame(body)
        row.pack(fill="x", pady=(14, 0))
        Button(row, text="Закрыть", command=self.close).pack(side="right")
        Button(row, text="Проверка прямой связи (бета)", command=lambda: P2PTestDialog(self.tab.app)).pack(side="left")

    def use_port(self):
        try:
            self.tab.app.lan.set_port(int(self.port_var.get().strip()))
            self.tab.note.set("Порт принят, открываю доступ…")
        except ValueError as e:
            self.tab.note.set(str(e) if "порт" in str(e) or "запустите" in str(e) else "Впишите число — порт из сообщения в чате игры")

    def close(self):
        self.tab.world_settings_changed()
        Dialog.close(self)


class P2PTestDialog(Dialog):
    """Проверяет, можно ли соединить два компьютера напрямую (без сервера и без установки чего-либо).
    Оба участника открывают это окно, меняются кодами и одновременно нажимают «Проверить»."""

    def __init__(self, app):
        self.probe = None
        self.busy = False
        Dialog.__init__(self, app, "Проверка прямой связи")

    def build(self, body):
        self.mine = tk.StringVar()
        self.theirs = tk.StringVar()
        self.info = tk.StringVar(value="")
        self.result = tk.StringVar(value="")
        ttk.Label(body, text="Проверка прямой связи (бета)", style="Title.TLabel").pack(anchor="w")
        ttk.Label(body, text="Оба участника открывают это окно на своих компьютерах. 1) Каждый нажимает «Получить мой код» "
                             "и отправляет код другому в любом мессенджере. 2) Каждый вставляет код друга. "
                             "3) Оба нажимают «Проверить» примерно в одно время (в течение 25 секунд).",
                  style="Muted.TLabel", wraplength=540, justify="left").pack(anchor="w", pady=(2, 10))
        r1 = ttk.Frame(body)
        r1.pack(fill="x", pady=3)
        Button(r1, text="1. Получить мой код", command=self.get_code).pack(side="left")
        Button(r1, text="Копировать код", command=self.copy_code).pack(side="left", padx=8)
        ttk.Label(body, textvariable=self.info, style="Muted.TLabel", wraplength=540, justify="left").pack(anchor="w", pady=2)
        Entry(body, textvariable=self.mine, width=60).pack(fill="x", pady=3)
        ttk.Label(body, text="2. Код друга").pack(anchor="w", pady=(8, 0))
        Entry(body, textvariable=self.theirs, width=60).pack(fill="x", pady=3)
        r2 = ttk.Frame(body)
        r2.pack(fill="x", pady=(6, 0))
        self.go = Button(r2, text="3. Проверить", command=self.check)
        self.go.pack(side="left")
        Button(r2, text="Закрыть", command=self.close).pack(side="right")
        ttk.Label(body, textvariable=self.result, wraplength=540, justify="left").pack(anchor="w", pady=(10, 0))

    def _ui(self, fn):
        self.app.q.put(fn)

    def get_code(self):
        if self.busy:
            return
        self.busy = True
        self.info.set("Узнаю адрес…")

        def work():
            try:
                if self.probe:
                    self.probe.close()
                self.probe = p2p.Probe(log=lambda m: self._ui(lambda: self.result.set(m)))
                code, pub, nat = self.probe.make_my_code()
                text = {"cone": "хороший: пробивка должна получиться", "symmetric": "«симметричный»: пробивка, скорее всего, не получится",
                        "unknown": "не удалось определить"}.get(nat, nat)
                self._ui(lambda: (self.mine.set(code), self.info.set("Ваш адрес снаружи: %s:%d. Тип NAT: %s." % (pub[0], pub[1], text))))
            except p2p.P2PError as e:
                self._ui(lambda: self.info.set("Ошибка: %s" % e))
            finally:
                self.busy = False
        threading.Thread(target=work, daemon=True).start()

    def copy_code(self):
        if self.mine.get():
            self.app.clipboard_clear()
            self.app.clipboard_append(self.mine.get())
            self.info.set("Код скопирован. Отправьте его другу целиком.")

    def check(self):
        if self.busy:
            return
        if not self.probe or not self.mine.get():
            self.result.set("Сначала нажмите «Получить мой код».")
            return
        friend = self.theirs.get()
        try:
            p2p.parse_code(friend)
        except ValueError as e:
            self.result.set(str(e))
            return
        self.busy = True
        self.result.set("Пробиваю соединение…")

        def work():
            try:
                text = self.probe.run(friend, timeout=25)
            except (p2p.P2PError, ValueError) as e:
                text = "Не получилось: %s" % e
            except Exception as e:                                   # noqa: BLE001
                text = "Ошибка: %s" % e
            logging.info("Проверка прямой связи: %s", text)
            self._ui(lambda: self.result.set(text))
            self.busy = False
        threading.Thread(target=work, daemon=True).start()

    def close(self):
        if self.probe:
            self.probe.close()
        Dialog.close(self)


LOADER_NAMES = {"vanilla": "без загрузчика", "forge": "Forge", "fabric": "Fabric", "quilt": "Quilt", "neoforge": "NeoForge"}


def install_projects(app, inst, picked, title="Установка модов друга"):
    """Ставит список проектов (моды, ресурс-паки, шейдеры) в сборку inst фоновой задачей."""
    def work(cancel):
        done, failed = 0, []
        for p in picked:
            kind = p.get("kind") or "mod"
            if kind == "mod" and inst.loader == "vanilla":
                failed.append(p.get("title", ""))
                continue
            try:
                done += len(mods.install_mod(inst, p["id"], p.get("title", ""), app.log, cancel, kind=kind))
            except mods.ModError as e:
                app.log("Пропущено «%s»: %s" % (p.get("title", ""), e))
                failed.append(p.get("title", ""))
        return done, failed

    def finished(r):
        app.refresh_installed()
        app.set_status("Установлено: %d, пропущено: %d" % (r[0], len(r[1])))
    app.run_task(work, finished, title)


class FriendModsDialog(Dialog):
    """Сборки друга без названий («Сборка 1», «Сборка 2»): версия, загрузчик и три кнопки «Скачать все…»."""

    def __init__(self, app, api, uid, nick):
        self.api, self.uid, self.nick = api, uid, nick
        self.items, self.builds = [], []
        Dialog.__init__(self, app, "Моды друга")

    def build(self, body):
        self.body = body
        ttk.Label(body, text="Сборки друга: %s" % self.nick, style="Title.TLabel").pack(anchor="w")
        self.info = ttk.Label(body, text="Загружаю…", style="Muted.TLabel", wraplength=520)
        self.info.pack(anchor="w", pady=(2, 8))
        self.area = ttk.Frame(body)
        self.area.pack(fill="both", expand=True)
        row = ttk.Frame(body)
        row.pack(fill="x", pady=(12, 0))
        Button(row, text="Закрыть", command=self.close).pack(side="right")

        def work():
            try:
                r, err = self.api.projects_of(self.uid), None
            except Exception as e:
                r, err = None, e
            self.app.post(lambda: self._loaded(r, err))
        threading.Thread(target=work, daemon=True).start()

    def _loaded(self, r, err):
        if not self.winfo_exists():
            return
        if err is not None:
            self.info.configure(text=str(err))
            return
        if not r.get("shared"):
            self.info.configure(text="Друг не открыл список модов. Он включается в его вкладке «Друзья».")
            return
        self.items, self.builds = r.get("projects", []), r.get("builds", [])
        if self.builds:
            self._show_builds()
        else:
            self._show_flat()

    # --- сборки
    def _show_builds(self):
        self.info.configure(text="Скачивание идёт в вашу текущую сборку (выбрана слева). Ставятся последние версии под её "
                                 "Minecraft и загрузчик, зависимости модов подтянутся сами.")
        canvas = tk.Canvas(self.area, highlightthickness=0, bg=PANEL, height=330, width=540)
        bar = ttk.Scrollbar(self.area, orient="vertical", command=canvas.yview)
        inner = ttk.Frame(canvas)
        inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        win = canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(win, width=e.width))
        canvas.configure(yscrollcommand=bar.set)
        canvas.pack(side="left", fill="both", expand=True)
        bar.pack(side="right", fill="y")
        canvas.bind("<MouseWheel>", lambda e: canvas.yview_scroll(-1 if e.delta > 0 else 1, "units"))
        inner.bind("<MouseWheel>", lambda e: canvas.yview_scroll(-1 if e.delta > 0 else 1, "units"))
        for n, b in enumerate(self.builds, 1):
            self._card(inner, n, b)

    def _card(self, parent, n, b):
        card = ttk.Frame(parent, style="Panel.TFrame", padding=10)
        card.pack(fill="x", pady=(0, 8), padx=(0, 6))
        by = {"mod": [], "resourcepack": [], "shader": []}
        for p in b.get("projects", []):
            by.get(p.get("kind") or "mod", by["mod"]).append(p)
        ttk.Label(card, text="Сборка %d" % n, style="Panel.TLabel", font=(FONT_NAME, 11, "bold")).pack(anchor="w")
        ttk.Label(card, text="Minecraft %s · %s" % (b.get("mc") or "?", LOADER_NAMES.get(b.get("loader"), b.get("loader", ""))),
                  style="Muted.TLabel").pack(anchor="w", pady=(0, 6))
        row = ttk.Frame(card, style="Panel.TFrame")
        row.pack(anchor="w")
        for kind, label in (("mod", "Скачать все моды"), ("resourcepack", "Все ресурс-паки"), ("shader", "Все шейдеры")):
            items = by[kind]
            if not items:
                continue
            Button(row, text="%s (%d)" % (label, len(items)),
                   command=lambda b=b, k=kind, it=items: self._install(b, k, it)).pack(side="left", padx=(0, 6))

    def _install(self, b, kind, items):
        inst = self.app.current
        if not inst:
            messagebox.showinfo(APP_NAME, "Сначала выберите сборку слева, в которую скачать.", parent=self)
            return
        if kind == "mod":
            if inst.loader == "vanilla":
                messagebox.showinfo(APP_NAME, "Выбранная сборка без загрузчика модов. Выберите сборку с Forge, Fabric, "
                                    "Quilt или NeoForge.", parent=self)
                return
            if inst.loader != b.get("loader") or (b.get("mc") and inst.mc_version != b.get("mc")):
                if not messagebox.askyesno(
                        APP_NAME, "У друга Minecraft %s и %s, а у выбранной вами сборки Minecraft %s и %s.\n\n"
                        "Часть модов может не найтись под вашу версию. Всё равно скачать?" % (
                            b.get("mc") or "?", LOADER_NAMES.get(b.get("loader"), "?"), inst.mc_version,
                            LOADER_NAMES.get(inst.loader, inst.loader)), parent=self):
                    return
        self.close()
        install_projects(self.app, inst, items, "Установка у друга: %s" % mods.KINDS[kind][0].lower())

    # --- запасной вариант: друг на старой версии лаунчера прислал только общий список
    def _show_flat(self):
        from .ui import _tree
        self.info.configure(text="У друга старая версия лаунчера, поэтому показан общий список без разбивки по сборкам. "
                                 "Выберите проекты и нажмите кнопку.")
        box, self.tree = _tree(self.area, [("title", "Название", 320), ("kind", "Тип", 120)], 10)
        self.tree.configure(selectmode="extended")
        box.pack(fill="both", expand=True)
        for i, p in enumerate(self.items):
            self.tree.insert("", "end", iid=str(i), text="  " + p.get("title", p["id"]),
                             values=(mods.KINDS.get(p.get("kind"), mods.KINDS["mod"])[2],))
        Button(self.body, text="Установить выбранные в текущую сборку", style="Accent.TButton",
               command=self._install_flat).pack(anchor="e", pady=(8, 0))

    def _install_flat(self):
        inst = self.app.current
        picked = [self.items[int(i)] for i in self.tree.selection()]
        if not picked:
            return
        if not inst:
            messagebox.showinfo(APP_NAME, "Сначала выберите сборку слева.", parent=self)
            return
        rest = [p for p in picked if p.get("kind") != "modpack"]
        if not rest:
            messagebox.showinfo(APP_NAME, "Сборки ставятся из каталога (раздел «Сборки»).", parent=self)
            return
        self.close()
        install_projects(self.app, inst, rest)
