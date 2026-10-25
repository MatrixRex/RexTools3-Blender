"""Desktop notifications outside Blender, for long jobs the user may have tabbed away from.

Windows: a toast through Windows PowerShell's WinRT bridge (shown as from "Windows
PowerShell", since Blender has no registered app id), plus a taskbar flash that stops
once Blender is brought to the front. macOS: osascript. Linux: notify-send when installed.
Text goes in through environment variables or argv, never spliced into a script, so
model names can't break or inject into the command. Everything runs detached and
failures are ignored: a missing notification must never break the job that finished.
"""
import os
import shutil
import subprocess
import sys

_WIN_TOAST = r"""
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] > $null
$xml = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$text = $xml.GetElementsByTagName('text')
$text.Item(0).AppendChild($xml.CreateTextNode($env:RT3_NOTIFY_TITLE)) > $null
$text.Item(1).AppendChild($xml.CreateTextNode($env:RT3_NOTIFY_BODY)) > $null
$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($xml))
"""


def send(title: str, body: str) -> None:
    try:
        if sys.platform == "win32":
            _windows(title, body)
        elif sys.platform == "darwin":
            subprocess.Popen(
                ["osascript", "-e", "on run argv", "-e",
                 "display notification (item 2 of argv) with title (item 1 of argv) sound name \"Glass\"",
                 "-e", "end run", title, body],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif shutil.which("notify-send"):
            subprocess.Popen(["notify-send", "--app-name=Blender", title, body],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass


def _windows(title, body):
    env = dict(os.environ, RT3_NOTIFY_TITLE=title, RT3_NOTIFY_BODY=body)
    # Windows PowerShell 5.1 (not pwsh 7) has the WinRT bridge the toast needs
    subprocess.Popen(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", _WIN_TOAST],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    _flash_taskbar()


def _flash_taskbar():
    """Flash this process's top-level windows on the taskbar until Blender comes to the front."""
    import ctypes
    from ctypes import wintypes

    class FLASHWINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("hwnd", wintypes.HWND), ("dwFlags", wintypes.DWORD),
                    ("uCount", wintypes.UINT), ("dwTimeout", wintypes.DWORD)]

    FLASHW_ALL, FLASHW_TIMERNOFG = 0x3, 0xC
    user32 = ctypes.windll.user32
    pid = os.getpid()
    windows = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def collect(hwnd, _lparam):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and user32.IsWindowVisible(hwnd):
            windows.append(hwnd)
        return True

    user32.EnumWindows(collect, 0)
    for hwnd in windows:
        info = FLASHWINFO(ctypes.sizeof(FLASHWINFO), hwnd, FLASHW_ALL | FLASHW_TIMERNOFG, 0, 0)
        user32.FlashWindowEx(ctypes.byref(info))
