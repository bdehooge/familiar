"""Start with Windows: an entry under HKCU Run, which needs no admin rights. Windows only."""
import winreg

from .install import python

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
NAME = "Familiar"


def command():
    return '"%s" -m familiar' % python()


def enabled():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            return winreg.QueryValueEx(k, NAME)[0] == command()
    except OSError:
        return False


def set_enabled(on):
    """Add or remove the entry. Returns whether Familiar now starts with Windows."""
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
        if on:
            winreg.SetValueEx(k, NAME, 0, winreg.REG_SZ, command())
        else:
            try:
                winreg.DeleteValue(k, NAME)
            except FileNotFoundError:
                pass
    return enabled()
