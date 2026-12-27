"""Готовые стили оформления: один клик меняет сразу палитру, акцент, форму углов, фон, шрифт и раскладку окна.
Стиль — это просто набор обычных настроек, поэтому после выбора каждую часть можно подправить отдельно."""

FIELDS = ("theme", "accent", "layout", "shape", "background", "font")
RESTART_FIELDS = ("theme", "accent", "shape", "background", "font")      # раскладка применяется сразу, остальное — после перезапуска

PRESETS = {
    "classic":  dict(title="Тихая классика", note="Тёмная, спокойная, мягкие скругления и живой зелёный фон. Как в лаунчере по умолчанию.",
                     theme="black", accent="#4f8f6a", layout="classic", shape="round", background="lava", font="default"),
    "night":    dict(title="Полночь", note="Глубокий синий с голубым акцентом и плавным фоном.",
                     theme="navy", accent="#4f86c6", layout="classic", shape="round", background="lava", font="default"),
    "neon":     dict(title="Неон", note="Фиолетовая ночь с розовым акцентом, список сборок справа.",
                     theme="purple", accent="#d95fc9", layout="right", shape="round", background="lava", font="default"),
    "light":    dict(title="Светлая", note="Светлый интерфейс для дневного света, аккуратные скругления.",
                     theme="light", accent="#3b82c4", layout="classic", shape="soft", background="none", font="default"),
    "blocks":   dict(title="Блочная", note="Тёплая «земляная» палитра и прямые углы, как блоки в игре.",
                     theme="earth", accent="#5f9a3c", layout="classic", shape="square", background="none", font="default"),
    "terminal": dict(title="Терминал", note="Зелёный на чёрном, моноширинный шрифт, плотная компоновка.",
                     theme="terminal", accent="#33d17a", layout="compact", shape="square", background="none", font="mono"),
    "contrast": dict(title="Контраст", note="Максимальная читаемость: чисто чёрный фон, белый текст, жёлтый акцент.",
                     theme="contrast", accent="#f2c94c", layout="classic", shape="square", background="none", font="default"),
    "minimal":  dict(title="Минимализм", note="Графит, один приглушённый акцент, ничего лишнего, компактно.",
                     theme="graphite", accent="#7f8fa6", layout="compact", shape="soft", background="none", font="default"),
}
DEFAULT_PRESET = "classic"


def values(key):
    p = PRESETS.get(key) or PRESETS[DEFAULT_PRESET]
    return dict((f, p[f]) for f in FIELDS)


def apply(settings, key):
    """Записывает набор настроек стиля в словарь настроек (сохранять его должен вызывающий)."""
    settings.update(values(key))


def current(settings):
    """Ключ стиля, которому точно соответствуют настройки, иначе None («свой стиль»)."""
    cur = dict((f, str(settings.get(f, "")).lower()) for f in FIELDS)
    defaults = dict(shape="round", background="lava", font="default", layout="classic", theme="black", accent="#4f8f6a")
    for f in FIELDS:
        if not cur[f]:
            cur[f] = defaults[f]
    for key in PRESETS:
        if all(str(v).lower() == cur[f] for f, v in values(key).items()):
            return key
    return None


def needs_restart(old, new):
    """Нужен ли перезапуск, чтобы применить изменение настроек оформления."""
    d = dict(shape="round", background="lava", font="default", theme="black", accent="#4f8f6a")
    return any(str(old.get(f, d[f])).lower() != str(new.get(f, d[f])).lower() for f in RESTART_FIELDS)
