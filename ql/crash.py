"""Разбор вылетов и ошибок Minecraft простым русским языком.

Читает отчёт о вылете (crash-reports), лог игры (logs/latest.log), отчёт Java (hs_err_pid*.log) и код выхода,
находит известные причины и говорит, что произошло и что делать. Правила — обычные регулярные выражения:
никакой нейросети и никаких данных наружу. Если причина неизвестна, честно так и пишется.
"""
import glob
import os
import re
import time

MAX_READ = 400 * 1024

JAVA_BY_CLASS = {52: 8, 53: 9, 54: 10, 55: 11, 56: 12, 57: 13, 58: 14, 59: 15, 60: 16, 61: 17, 62: 18, 63: 19,
                 64: 20, 65: 21, 66: 22, 67: 23, 68: 24, 69: 25}

# пакет библиотеки -> название мода, который надо поставить
KNOWN_LIBS = (
    ("net.fabricmc.fabric", "Fabric API"), ("net/fabricmc/fabric", "Fabric API"),
    ("org.quiltmc.qsl", "Quilted Fabric API"), ("org.quiltmc", "Quilt Standard Libraries"),
    ("dev.architectury", "Architectury API"), ("me.shedaniel.cloth", "Cloth Config API"),
    ("me.shedaniel.autoconfig", "Cloth Config API"), ("software.bernie.geckolib", "GeckoLib"),
    ("mod.azure.azurelib", "AzureLib"), ("com.teamresourceful.resourcefullib", "Resourceful Lib"),
    ("com.teamresourceful.resourcefulconfig", "Resourceful Config"), ("team.reborn.energy", "Energy API (Team Reborn)"),
    ("dev.emi.trinkets", "Trinkets"), ("top.theillusivec4.curios", "Curios API"), ("vazkii.patchouli", "Patchouli"),
    ("mezz.jei", "Just Enough Items"), ("com.terraformersmc.modmenu", "Mod Menu"), ("net.caffeinemc", "Sodium"),
    ("me.jellysquid.mods.sodium", "Sodium"), ("net.irisshaders", "Iris Shaders"), ("blue.endless.jankson", "Jankson (встроен в Fabric API)"),
    ("org.jetbrains.kotlin", "Fabric Language Kotlin / Kotlin for Forge"), ("net.fabricmc.language.kotlin", "Fabric Language Kotlin"),
    ("ladysnake.cardinal", "Cardinal Components API"), ("dev.onyxstudios.cca", "Cardinal Components API"),
)

GPU_DLLS = (
    (re.compile(r"nvoglv|nvd3d|nvwgf|nvlddmkm|nvapi", re.I), "NVIDIA"),
    (re.compile(r"atio6|atioglxx|amdxx|aticfx|amdvlk|atiu9", re.I), "AMD"),
    (re.compile(r"ig\d+icd|igd\d|igdrcl|igxelpicd|iris", re.I), "Intel"),
)

WIN_CODES = {
    0xC0000005: ("Игра упала на уровне системы (нарушение доступа к памяти)",
                 "Чаще всего виноваты драйвер видеокарты, программы с оверлеем (Discord, MSI Afterburner, Steam, запись экрана) или антивирус.",
                 ["Обновите драйвер видеокарты (скачайте с сайта NVIDIA, AMD или Intel).",
                  "Закройте программы, рисующие что-то поверх игр (Discord-оверлей, MSI Afterburner, RTSS, программы записи).",
                  "Если стоят шейдеры или много модов на графику, отключите их и проверьте снова."]),
    0xC0000409: ("Игра упала на уровне системы (сработала защита памяти)",
                 "Так обычно падает игра из-за драйвера видеокарты или программ, вмешивающихся в игру.",
                 ["Обновите драйвер видеокарты.", "Закройте оверлеи и программы записи экрана.",
                  "Временно отключите антивирус или добавьте папку игры в его исключения."]),
    0xC0000135: ("Системе не хватает нужной библиотеки (DLL)",
                 "Для запуска Java нужны компоненты Windows. Без них игра не стартует вообще.",
                 ["Установите «Распространяемый пакет Microsoft Visual C++ 2015–2022» (x64) с сайта Microsoft.",
                  "На Windows 7 дополнительно нужно обновление KB2999226 (универсальная среда выполнения C) и пакет обновлений SP1."]),
    0xC0000142: ("Не удалось запустить библиотеку Java",
                 "Обычно мешает антивирус или повреждена установка Java.",
                 ["Добавьте папку лаунчера в исключения антивируса.", "Перезапустите игру: лаунчер сам перекачает среду Java, если она повреждена."]),
    0xC000001D: ("Процессор не поддерживает нужные инструкции",
                 "Эта версия Java слишком новая для вашего процессора.",
                 ["Для старых версий Minecraft лаунчер подбирает Java сам: уберите свою Java в настройках.",
                  "Попробуйте более старую версию Minecraft (1.16 и ниже работают на Java 8)."]),
}


class Finding(object):
    def __init__(self, key, title, text, tips=None, mods=None, score=50):
        self.key, self.title, self.text, self.tips = key, title, text, list(tips or [])
        self.mods, self.score = list(mods or []), score

    def as_text(self):
        out = [self.title, self.text]
        if self.tips:
            out.append("Что делать:")
            out += ["  • " + t for t in self.tips]
        return "\n".join(out)


class Ctx(object):
    """Всё, что известно о вылете."""

    def __init__(self, log="", crash="", hs="", code=None, mods=None, loader="", mc="", ram=None):
        self.log, self.crash, self.hs = log or "", crash or "", hs or ""
        self.code = code
        self.mods = list(mods or [])                      # имена файлов модов
        self.loader, self.mc, self.ram = loader or "", mc or "", ram
        self.text = "\n".join([self.crash, self.hs, self.log])


# ------------------------------------------------------------------ чтение файлов

def _read(path, limit=MAX_READ):
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            if size > limit:
                f.seek(size - limit)
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""


def _newest(pattern, since):
    best, best_t = None, 0
    for p in glob.glob(pattern):
        try:
            t = os.path.getmtime(p)
        except OSError:
            continue
        if t >= since and t > best_t:
            best, best_t = p, t
    return best


def collect(game_dir, since=None, code=None, mods=None, loader="", mc="", ram=None):
    """Собирает отчёты после запуска. since — время старта игры (отчёты старее игнорируются)."""
    since = (since or 0) - 5
    crash = _newest(os.path.join(game_dir, "crash-reports", "crash-*.txt"), since)
    hs = _newest(os.path.join(game_dir, "hs_err_pid*.log"), since)
    log_path = os.path.join(game_dir, "logs", "latest.log")
    ctx = Ctx(log=_read(log_path), crash=_read(crash) if crash else "", hs=_read(hs, 120 * 1024) if hs else "",
              code=code, mods=mods, loader=loader, mc=mc, ram=ram)
    ctx.crash_path, ctx.hs_path, ctx.log_path = crash, hs, log_path
    return ctx


# ------------------------------------------------------------------ правила

def _nice_dep(name):
    low = name.lower()
    names = {"minecraft": "нужной версии Minecraft", "fabricloader": "более новой версии Fabric Loader",
             "fabric-api": "Fabric API", "fabric": "Fabric API", "java": "другой версии Java",
             "forge": "другой версии Forge", "neoforge": "другой версии NeoForge", "quilt_loader": "более новой версии Quilt Loader"}
    return names.get(low, "моду «%s»" % name)


def rule_native(c):
    m = re.search(r"Problematic frame:\s*\n?#\s*[A-Z]\s+\[([^\]+]+)\+", c.hs) or re.search(r"Problematic frame:[^\n]*?\[([\w.\-]+\.dll)", c.hs)
    if not (c.hs or c.code is not None and (c.code & 0xFFFFFFFF) in (0xC0000005, 0xC0000409)):
        return None
    dll = m.group(1) if m else ""
    gpu = next((n for rx, n in GPU_DLLS if rx.search(dll)), "")
    if gpu:
        return Finding("gpu_driver", "Игру уронил драйвер видеокарты (%s)" % gpu,
                       "Java сообщила, что падение произошло внутри файла драйвера %s." % dll,
                       ["Обновите драйвер видеокарты: скачайте свежий с сайта %s." % gpu,
                        "Отключите шейдеры и моды, которые меняют графику, и проверьте снова.",
                        "Закройте оверлеи (Discord, MSI Afterburner, запись экрана)."], score=90)
    if c.hs and "EXCEPTION_ACCESS_VIOLATION" in c.hs:
        extra = " (файл: %s)" % dll if dll else ""
        return Finding("native_crash", "Java упала из-за ошибки на уровне системы",
                       "Такое бывает из-за драйверов, программ-оверлеев, антивируса или неудачного мода с «родным» кодом%s." % extra,
                       ["Обновите драйвер видеокарты.", "Закройте оверлеи и программы записи экрана.",
                        "Отключите недавно добавленные моды."], score=60)
    return None


def rule_java_version(c):
    m = re.search(r"class file version (\d+)\.\d+\), this version of the Java Runtime only recognizes class file versions up to (\d+)", c.text)
    if not m:
        m2 = re.search(r"UnsupportedClassVersionError.*?class file version (\d+)", c.text)
        if not m2:
            return None
        need, have = JAVA_BY_CLASS.get(int(m2.group(1))), None
    else:
        need, have = JAVA_BY_CLASS.get(int(m.group(1))), JAVA_BY_CLASS.get(int(m.group(2)))
    return Finding("java_version", "Не подходит версия Java",
                   "Игре или моду нужна Java %s, а запущена %s." % (need or "новее", have or "более старая"),
                   ["Если в настройках лаунчера указана своя Java, уберите её: лаунчер сам подберёт нужную.",
                    "Если мод требует новую Java, выберите версию Minecraft, подходящую к моду (мод мог быть сделан для другой версии игры)."],
                   score=95)


def rule_memory(c):
    t = c.text
    if re.search(r"OutOfMemoryError:\s*(Java heap space|GC overhead limit exceeded)", t):
        ram = " (сейчас выделено %s МБ)" % c.ram if c.ram else ""
        return Finding("oom", "Игре не хватило памяти",
                       "Java сообщила, что оперативная память закончилась%s." % ram,
                       ["Откройте Настройки и увеличьте выделенную память (для сборки с модами обычно 4–6 ГБ).",
                        "Не выделяйте больше 60–70 % от всей оперативной памяти компьютера.",
                        "Закройте браузер и другие тяжёлые программы перед игрой.",
                        "Уменьшите дальность прорисовки в настройках игры."], score=92)
    if re.search(r"OutOfMemoryError:\s*Metaspace", t):
        return Finding("oom_meta", "Игре не хватило памяти под классы модов",
                       "Модов слишком много для текущих настроек памяти.",
                       ["Увеличьте выделенную память в настройках лаунчера.", "Уберите часть модов."], score=88)
    if re.search(r"Could not reserve enough space for (?:object )?heap|Invalid maximum heap size|Error occurred during initialization of VM", t):
        return Finding("heap_reserve", "Java не смогла выделить столько памяти",
                       "В настройках указано больше памяти, чем компьютер может дать сейчас.",
                       ["Откройте Настройки и уменьшите выделенную память.",
                        "Закройте другие программы: им тоже нужна память.",
                        "Если Java 32-битная, больше 1,5 ГБ она не даст. Уберите свою Java в настройках."], score=93)
    if re.search(r"There is insufficient memory for the Java Runtime Environment", t):
        return Finding("os_memory", "В компьютере не осталось свободной памяти",
                       "Система не смогла выдать Java даже минимум.",
                       ["Закройте браузер и тяжёлые программы.", "Уменьшите выделенную память в настройках лаунчера."], score=90)
    return None


def rule_fabric_deps(c):
    out, fixes = [], []
    for m in re.finditer(r"Mod '([^']+)' \(([^)]+)\)[^\n]*? requires (any version|version [^\n]+?) of (?:mod )?'?([\w\-.]+)'?(?: \([^)]*\))?, which is missing", c.text):
        out.append((m.group(1), m.group(2), m.group(3), m.group(4)))
    for m in re.finditer(r"- Install ([\w\-.]+), (any version|version [^\n]+?)\.", c.text):
        fixes.append(m.group(1))
    if not out and not fixes:
        return None
    lines, mods, seen = [], [], set()
    for title, mid, ver, dep in out:
        if (mid, dep) in seen:
            continue
        seen.add((mid, dep))
        mods.append(mid)
        if dep == "minecraft":
            lines.append("«%s» сделан для другой версии Minecraft (нужно: %s)." % (title, ver.replace("version ", "")))
        else:
            lines.append("«%s» требует %s%s." % (title, _nice_dep(dep), "" if ver == "any version" else " (%s)" % ver.replace("version ", "версии ")))
        if len(lines) >= 6:
            break
    text = "Моды несовместимы с игрой или друг с другом:\n" + "\n".join("  – " + x for x in lines) if lines else \
        "Fabric подсказывает, чего не хватает для запуска модов."
    tips = []
    for f in fixes[:4]:
        tips.append("Установите %s." % ("Fabric API" if f in ("fabric-api", "fabric") else "мод «%s»" % f))
    tips += ["Кнопка «Обновить моды» подтянет подходящие версии.",
             "Если мод сделан для другой версии Minecraft, замените мод на подходящий или смените версию игры."]
    return Finding("fabric_deps", "Не хватает модов или они не подходят друг другу", text, tips, mods=mods, score=85)


def rule_forge_deps(c):
    rows = []
    for m in re.finditer(r"Mod ID: '([^']+)', Requested by: '([^']+)', Expected range: '([^']*)', Actual version: '([^']*)'", c.text):
        rows.append(m.groups())
    new = re.findall(r"Mod ([\w\-. ]+?) requires ([\w\-.]+) ([^\n]*?)\. Currently, [\w\-.]+ is (not installed|[^\n]+)", c.text)
    if not rows and not new:
        return None
    lines, mods = [], []
    for dep, by, rng, actual in rows[:6]:
        mods.append(by)
        if actual in ("[MISSING]", ""):
            lines.append("Моду «%s» нужен мод «%s», но он не установлен." % (by, dep))
        else:
            lines.append("Моду «%s» нужен «%s» версии %s, а стоит %s." % (by, dep, rng, actual))
    for by, dep, rng, state in new[:6]:
        mods.append(by.strip())
        lines.append("Моду «%s» нужен «%s», но %s." % (by.strip(), dep, "он не установлен" if "not installed" in state else "стоит другая версия"))
    return Finding("forge_deps", "Не хватает модов или версии не подходят",
                   "\n".join("  – " + x for x in lines),
                   ["Установите недостающие моды (их можно найти поиском в лаунчере по названию).",
                    "Кнопка «Обновить моды» подтянет подходящие версии.",
                    "Убедитесь, что все моды сделаны для вашей версии Minecraft и именно для Forge."], mods=mods, score=85)


def rule_duplicates(c):
    m = re.search(r"Duplicate mods? found|Found duplicate mods?|duplicate mod id|Duplicate mod ID", c.text, re.I)
    if not m:
        return None
    ids = re.findall(r"(?:Duplicate (?:mod )?(?:ID|id)|duplicate mod)[:\s'\"]+([\w\-.]+)", c.text)[:4]
    return Finding("duplicates", "Один и тот же мод лежит в папке дважды",
                   "Игра нашла две копии мода%s." % (" («%s»)" % "», «".join(dict.fromkeys(ids)) if ids else ""),
                   ["Откройте папку модов и оставьте только одну копию (новее).", "После ручных правок нажмите на окно лаунчера: список обновится сам."],
                   score=88)


def rule_module_clash(c):
    if not re.search(r"ResolutionException: Modules? \S+ and \S+ export package", c.text):
        return None
    return Finding("modules", "Загрузчик не смог собрать модули игры",
                   "Forge или NeoForge нашёл в запуске две копии Minecraft (так бывает из-за ошибки лаунчера или лишнего файла в папке версий).",
                   ["Обновите лаунчер до последней версии: там это исправлено.",
                    "Если не помогло, удалите сборку с Forge/NeoForge и создайте заново, а в папке data\\shared\\libraries не кладите чужих файлов."],
                   score=92)


def rule_mixin(c):
    m = re.search(r"Mixin apply (?:for mod (\S+) )?failed (\S+)", c.text) or re.search(r"InvalidInjectionException|MixinApplyError|Mixin transformation of \S+ failed", c.text)
    if not m:
        return None
    mod = ""
    if m.lastindex and m.group(1):
        mod = m.group(1)
    else:
        mm = re.search(r"from mod ([\w\-]+)", c.text) or re.search(r"mixin config ([\w\-]+)\.mixins?\.json", c.text, re.I)
        mod = mm.group(1) if mm else ""
    return Finding("mixin", "Моды конфликтуют между собой",
                   "Мод%s не смог внести свои изменения в игру: чаще всего его ломает другой мод, который меняет то же самое, "
                   "или мод сделан для другой версии Minecraft." % (" «%s»" % mod if mod else ""),
                   ["Отключите (уберите из папки mods) мод%s и недавно добавленные моды, затем добавляйте по одному." % (" «%s»" % mod if mod else ""),
                    "Нажмите «Обновить моды»: часто конфликт исправлен в новой версии.",
                    "Проверьте, что все моды сделаны для одной версии Minecraft."], mods=[mod] if mod else [], score=80)


def rule_entrypoint(c):
    m = re.search(r"Could not execute entrypoint stage '(\w+)' due to errors, provided by '([^']+)'", c.text)
    if m:
        return Finding("entrypoint", "Мод «%s» упал при запуске" % m.group(2),
                       "Игра запускала мод, и он выдал ошибку.",
                       ["Обновите этот мод или уберите его из папки mods.",
                        "Проверьте, что для него стоят нужные дополнительные моды (Fabric API и другие)."], mods=[m.group(2)], score=75)
    m = re.search(r"Caught exception from ([^\n(]+?) \(([\w\-]+)\)", c.text)
    if m:
        return Finding("mod_exception", "Мод «%s» вызвал ошибку" % m.group(1).strip(),
                       "Игра запускала мод, и он упал.", ["Обновите мод или уберите его из папки mods."], mods=[m.group(2)], score=75)
    return None


def rule_object_from_mod(c):
    t = c.crash
    if not t:
        return None
    m = re.search(r"Entity Type: ([\w\-.]+):([\w\-./]+)", t) or re.search(r"Block: Block\{([\w\-.]+):([\w\-./]+)\}", t) \
        or re.search(r"Block entity type: ([\w\-.]+):([\w\-./]+)", t)
    if m and m.group(1) != "minecraft":
        return Finding("mod_object", "Игра упала из-за предмета или существа из мода «%s»" % m.group(1),
                       "В отчёте о вылете указан объект «%s:%s»." % (m.group(1), m.group(2)),
                       ["Обновите мод «%s» или уберите его из папки mods." % m.group(1),
                        "Если вылет повторяется в одном и том же месте мира, уберите мод и откройте мир ещё раз."], mods=[m.group(1)], score=70)
    return None


def rule_shaders(c):
    if re.search(r"Failed to compile shader|ShaderCompileException|Could not compile shader|ShaderLoadError|Failed to link program|GLSL", c.text):
        return Finding("shader", "Шейдер не подошёл вашей видеокарте или версии игры",
                       "Видеокарта не смогла собрать программу шейдера.",
                       ["Отключите шейдеры (Настройки видео → Шейдеры → «Выкл.») или выберите другой шейдер.",
                        "Обновите драйвер видеокарты.",
                        "Берите шейдеры, сделанные для вашей версии Minecraft и именно для Iris/OptiFine."], score=82)
    return None


def rule_opengl(c):
    if re.search(r"GLFW error 65542|GLFW error 65543|WGL: The driver does not appear to support OpenGL|Pixel format not accelerated|"
                 r"OpenGL 3\.2 .*not supported|GL_VERSION|requires OpenGL|Couldn't set pixel format|Failed to create window", c.text):
        return Finding("opengl", "Видеокарта или драйвер не поддерживает нужную графику (OpenGL)",
                       "Игра не смогла создать окно с нужными возможностями.",
                       ["Установите драйвер видеокарты с сайта производителя (NVIDIA, AMD или Intel), а не «стандартный» от Windows.",
                        "Если игра запускается через удалённый рабочий стол или в виртуальной машине, графики там нет: запускайте на самом компьютере.",
                        "На ноутбуках с двумя видеокартами задайте для Java мощную видеокарту в настройках графики Windows."], score=84)
    return None


def rule_natives(c):
    if re.search(r"Failed to locate library: lwjgl|UnsatisfiedLinkError.*lwjgl|lwjgl(?:64)?\.dll|Failed to load .*natives|no lwjgl in java\.library\.path", c.text, re.I):
        return Finding("natives", "Не нашлись файлы графической библиотеки игры",
                       "Файлы lwjgl повреждены или их удалил антивирус.",
                       ["Добавьте папку лаунчера в исключения антивируса и запустите игру снова.",
                        "Закройте игру и запустите ещё раз: лаунчер распакует библиотеки заново.",
                        "Если не помогло, удалите папку «natives» внутри папки версии и запустите снова."], score=80)
    return None


def rule_missing_class(c):
    m = re.search(r"(?:NoClassDefFoundError|ClassNotFoundException)[:\s]+([\w./$]+)", c.text)
    if not m:
        return None
    cls = m.group(1)
    for prefix, name in KNOWN_LIBS:
        if cls.startswith(prefix) or prefix in cls:
            return Finding("missing_lib", "Не хватает мода «%s»" % name,
                           "Какому-то моду нужна библиотека «%s», а её нет." % name,
                           ["Найдите «%s» поиском в лаунчере и установите." % name, "Кнопка «Обновить моды» подтянет подходящие версии."],
                           mods=[name], score=78)
    return Finding("missing_class", "Какому-то моду не хватает другого мода или библиотеки",
                   "Не найден программный класс «%s» — обычно это значит, что не установлен мод-зависимость или версии не сходятся." % cls,
                   ["Откройте страницу мода в лаунчере и проверьте, какие моды ему нужны.",
                    "Отключите недавно добавленные моды и добавляйте по одному."], score=55)


def rule_optifine(c):
    if c.loader in ("fabric", "quilt") and any("optifine" in m.lower() for m in c.mods):
        return Finding("optifine", "OptiFine не работает с Fabric и Quilt",
                       "OptiFine не подходит к этому загрузчику, поэтому игра падает.",
                       ["Уберите OptiFine из папки mods.", "Вместо него поставьте Sodium (быстрее) и Iris Shaders (шейдеры)."],
                       mods=["optifine"], score=86)
    return None


def rule_disk(c):
    if re.search(r"No space left on device|Недостаточно места на диске|There is not enough space on the disk", c.text):
        return Finding("disk", "На диске закончилось место", "Игре или лаунчеру некуда записывать файлы.",
                       ["Освободите место на диске, где лежат данные лаунчера.", "Удалите ненужные сборки и старые копии миров («Миры» → «Копии»)."], score=90)
    if re.search(r"Access is denied|Отказано в доступе|AccessDeniedException|Permission denied", c.text):
        return Finding("access", "Нет доступа к файлам", "Файл занят другой программой или защищён антивирусом.",
                       ["Закройте другие запущенные копии игры.", "Добавьте папку лаунчера в исключения антивируса."], score=60)
    return None


def rule_network(c):
    t = c.log
    if re.search(r"You are not white-?listed on this server", t):
        return Finding("whitelist", "Вас нет в списке разрешённых на этом сервере",
                       "Сервер пускает только игроков из белого списка.", ["Попросите хозяина добавить ваш ник в белый список (или в список друзей в лаунчере)."], score=70)
    if re.search(r"Failed to verify username|Invalid session|Authentication servers are down|Bad login|Not authenticated", t):
        return Finding("auth", "Не получилось войти на сервер с этим аккаунтом",
                       "Сервер проверяет аккаунты, а у вас офлайн-аккаунт или устарел вход.",
                       ["Если сервер лицензионный, войдите через Microsoft в разделе «Аккаунты».", "Если вход через Microsoft был давно, выйдите и войдите заново."], score=70)
    m = re.search(r"Outdated (client|server)! Please use ([\d.\w\-]+)", t) or re.search(r"Outdated (client|server)[^\n]*?(\d+\.\d+(?:\.\d+)?)", t)
    if m:
        return Finding("version_mismatch", "Версия игры не совпадает с версией сервера",
                       ("Ваша игра старее сервера" if m.group(1) == "client" else "Сервер старее вашей игры") + " (нужна %s)." % m.group(2),
                       ["Создайте сборку Minecraft %s и зайдите с неё." % m.group(2)], score=72)
    if re.search(r"Mismatched mod channel list|Incompatible FML modded server|Mod rejections|Missing mods on the server|Remote server missing", t, re.I):
        return Finding("mods_mismatch", "Моды не совпадают с модами сервера",
                       "Список ваших модов отличается от сервера.",
                       ["Установите те же моды, что у хозяина (во вкладке «Друзья» → «Моды друга»).", "Версии модов тоже должны совпадать."], score=72)
    if re.search(r"Connection refused|Connection timed out|Connection reset|Can't connect to server|UnknownHostException|No route to host", t):
        return Finding("no_connection", "Не получилось соединиться с сервером",
                       "Сервер не отвечает или адрес указан неверно.",
                       ["Проверьте адрес и порт сервера.", "Убедитесь, что хозяин ещё играет и мир открыт для сети.",
                        "Адрес раздачи мира меняется при каждом запуске: возьмите новый."], score=55)
    return None


def rule_exit_code(c):
    if c.code is None:
        return None
    code = c.code & 0xFFFFFFFF
    if code in WIN_CODES:
        title, text, tips = WIN_CODES[code]
        return Finding("exit_%x" % code, title, text, tips, score=40)
    return None


RULES = (rule_java_version, rule_memory, rule_native, rule_fabric_deps, rule_forge_deps, rule_duplicates, rule_optifine,
         rule_module_clash, rule_mixin, rule_entrypoint, rule_shaders, rule_opengl, rule_natives, rule_missing_class, rule_object_from_mod,
         rule_disk, rule_network, rule_exit_code)


def analyze(ctx, limit=3):
    """Находки по убыванию уверенности (не больше limit). Пусто — причина не распознана."""
    found = []
    for rule in RULES:
        try:
            f = rule(ctx)
        except re.error:
            f = None
        if f:
            found.append(f)
    found.sort(key=lambda f: -f.score)
    return found[:limit]


def unknown_finding(ctx):
    tips = ["Уберите последние добавленные моды и запустите снова: так проще всего найти виновника.",
            "Нажмите «Обновить моды»: частые вылеты исправляют новые версии.",
            "Нажмите «Скопировать отчёт» и отправьте его разработчику или в чат помощи."]
    if ctx.code not in (None, 0, 1):
        tips.insert(0, "Код завершения игры: %d." % ctx.code)
    return Finding("unknown", "Причину вылета определить не удалось",
                   "Известных ошибок в отчётах не найдено.", tips, score=0)


def headline(ctx):
    """Главная строка из отчёта о вылете: описание и первая строка исключения (для раздела «Подробности»)."""
    out = []
    m = re.search(r"^Description:\s*(.+)$", ctx.crash, re.M)
    if m:
        out.append("Описание: " + m.group(1).strip())
    m = re.search(r"^((?:[\w.$]+\.)?[\w$]*(?:Exception|Error)[^\n]*)$", ctx.crash, re.M)
    if m:
        out.append(m.group(1).strip()[:300])
    return "\n".join(out)


# ------------------------------------------------------------------ отчёт для разработчика

def scrub(text):
    """Убирает из текста имя пользователя Windows и домашние пути, чтобы отчёт можно было отправлять."""
    text = re.sub(r"(?i)([A-Z]:\\Users\\)[^\\/\s\"']+", r"\1<user>", text)
    text = re.sub(r"(/(?:home|Users)/)[^/\s\"']+", r"\1<user>", text)
    return text


def tail_lines(text, n=60):
    lines = [x for x in text.splitlines() if x.strip()]
    return "\n".join(lines[-n:])


def build_report(ctx, findings, app_version="", extra=""):
    parts = ["Quiet Launcher %s" % app_version, "Minecraft %s, загрузчик %s" % (ctx.mc or "?", ctx.loader or "?")]
    if ctx.code is not None:
        parts.append("Код завершения: %d" % ctx.code)
    if findings:
        parts.append("\nНайдено: " + "; ".join(f.title for f in findings))
    if ctx.mods:
        parts.append("\nМоды (%d): %s" % (len(ctx.mods), ", ".join(ctx.mods[:80])))
    head = headline(ctx)
    if head:
        parts.append("\n" + head)
    if extra:
        parts.append("\n" + extra)
    parts.append("\n--- конец лога ---\n" + tail_lines(ctx.log, 60))
    return scrub("\n".join(parts))


def should_explain(code, started_at, now=None):
    """Показывать ли разбор: игра закрылась с ошибкой, а не пользователь нормально вышел."""
    if code is None or code == 0:
        return False
    return True
