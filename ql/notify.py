"""Всплывающее уведомление операционной системы (Windows, Linux, macOS). Возвращает True, если удалось отправить."""
import base64
import logging
import os
import shutil
import subprocess
import sys

_PS = r"""
$ErrorActionPreference = 'Stop'
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
$t = [System.Security.SecurityElement]::Escape($env:QL_TITLE)
$m = [System.Security.SecurityElement]::Escape($env:QL_TEXT)
$x = New-Object Windows.Data.Xml.Dom.XmlDocument
$x.LoadXml("<toast><visual><binding template='ToastGeneric'><text>$t</text><text>$m</text></binding></visual></toast>")
$n = New-Object Windows.UI.Notifications.ToastNotification $x
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe').Show($n)
"""


def windows_command():
    enc = base64.b64encode(_PS.encode("utf-16-le")).decode("ascii")
    return ["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-ExecutionPolicy", "Bypass",
            "-EncodedCommand", enc]


def send(title, text, timeout=20):
    """Текст передаётся через переменные окружения, а не вставляется в команду: ничего не нужно экранировать."""
    env = dict(os.environ, QL_TITLE=title, QL_TEXT=text)
    try:
        if os.name == "nt":
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            cmd = windows_command()
        elif sys.platform == "darwin":
            flags = 0
            cmd = ["osascript", "-e", 'display notification (system attribute "QL_TEXT") with title (system attribute "QL_TITLE")']
        elif shutil.which("notify-send"):
            flags = 0
            cmd = ["notify-send", "-a", "Quiet Launcher", title, text]
        else:
            return False
        r = subprocess.run(cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=timeout,
                           creationflags=flags) if os.name == "nt" else \
            subprocess.run(cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=timeout)
        if r.returncode != 0:
            logging.info("Уведомление не показано: %s", r.stderr.decode("utf-8", "replace")[:200])
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError) as e:
        logging.info("Уведомление не показано: %s", e)
        return False
