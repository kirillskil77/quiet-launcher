"""Новогоднее оформление: когда оно включено, что и когда показывать. Без tkinter, чтобы логику можно было проверить тестами."""
import datetime

SEASON_START = (12, 1)        # с 1 декабря
SEASON_END = (1, 14)          # по 14 января; потом оформление само возвращается к обычному
MIDNIGHT_WINDOW = 30 * 60     # уведомление «в 00:00» показываем, если полночь наступила не раньше 30 минут назад


def in_season(day):
    md = (day.month, day.day)
    return md >= SEASON_START or md <= SEASON_END


def enabled(settings, today=None):
    today = today or datetime.date.today()
    return bool(settings.get("festive", True)) and in_season(today)


def coming_year(day):
    """Год, который наступает (или только что наступил)."""
    return day.year + 1 if day.month == 12 else day.year


def greeting(day):
    """(заголовок, текст) на 31 декабря и 1 января, иначе None."""
    year = coming_year(day)
    if (day.month, day.day) == (12, 31):
        return ("С наступающим %d годом!" % year,
                "Спасибо, что играете с Quiet Launcher. Пусть в новом году не будет вылетов, моды будут обновляться "
                "сами, а друзья всегда окажутся онлайн.")
    if (day.month, day.day) == (1, 1):
        return ("С Новым %d годом!" % year,
                "Счастья, здоровья и хороших сборок! Quiet Launcher поздравляет вас с Новым годом.")
    return None


def dialog_due(settings, today=None):
    """Показать ли окно с поздравлением при запуске: раз в день, 31 декабря и 1 января."""
    today = today or datetime.date.today()
    return enabled(settings, today) and greeting(today) is not None and settings.get("ny_greeted") != today.isoformat()


def midnight_due(settings, prev, now):
    """Наступил ли Новый год между двумя проверками (prev, now — datetime) и стоит ли послать уведомление."""
    if not enabled(settings, now.date()) or prev is None:
        return False
    new_year = datetime.datetime(now.year, 1, 1)
    if not (prev < new_year <= now) or settings.get("ny_toast") == str(now.year):
        return False
    return (now - new_year).total_seconds() <= MIDNIGHT_WINDOW
