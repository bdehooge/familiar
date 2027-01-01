"""Notification-area (tray) icon: a way back to the pet when it's hidden, and keyboard-free Quit. Windows only."""
import ctypes, ctypes.wintypes as W

from .win32 import BITMAPINFO, gdi32, sig, user32

shell32 = ctypes.WinDLL("shell32", use_last_error=True)
WM_TRAY = 0x8000 + 1      # WM_APP + 1: the icon's mouse events arrive as this message, the event in lParam
NIF_MESSAGE, NIF_ICON, NIF_TIP = 0x1, 0x2, 0x4
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [("cbSize", W.DWORD), ("hWnd", W.HWND), ("uID", W.UINT), ("uFlags", W.UINT), ("uCallbackMessage", W.UINT),
                ("hIcon", W.HICON), ("szTip", W.WCHAR * 128), ("dwState", W.DWORD), ("dwStateMask", W.DWORD),
                ("szInfo", W.WCHAR * 256), ("uVersion", W.UINT), ("szInfoTitle", W.WCHAR * 64), ("dwInfoFlags", W.DWORD),
                ("guidItem", ctypes.c_ubyte * 16), ("hBalloonIcon", W.HICON)]


class ICONINFO(ctypes.Structure):
    _fields_ = [("fIcon", W.BOOL), ("xHotspot", W.DWORD), ("yHotspot", W.DWORD), ("hbmMask", W.HBITMAP), ("hbmColor", W.HBITMAP)]


sig(shell32.Shell_NotifyIconW, [W.DWORD, ctypes.POINTER(NOTIFYICONDATAW)], W.BOOL)
sig(user32.CreateIconIndirect, [ctypes.POINTER(ICONINFO)], W.HICON)
sig(user32.DestroyIcon, [W.HICON], W.BOOL)
sig(user32.LoadIconW, [W.HINSTANCE, ctypes.c_void_p], W.HICON)
sig(user32.RegisterWindowMessageW, [W.LPCWSTR], W.UINT)
sig(gdi32.CreateBitmap, [ctypes.c_int, ctypes.c_int, W.UINT, W.UINT, ctypes.c_void_p], W.HBITMAP)

TASKBAR_CREATED = user32.RegisterWindowMessageW("TaskbarCreated")      # Explorer restarted: add the icon again


def square(img, size=32):
    """The image fitted into a transparent size x size square, as BGRA rows from the top."""
    from PIL import Image
    img = img.convert("RGBA")
    img.thumbnail((size, size))
    out = Image.new("RGBA", (size, size))
    out.paste(img, ((size - img.width) // 2, (size - img.height) // 2), img)
    return out.tobytes("raw", "BGRA")


def make_icon(img, size=32):
    """An HICON from a PIL image, or Windows' plain application icon if that fails."""
    try:
        bmi = BITMAPINFO()
        h = bmi.bmiHeader
        h.biSize, h.biWidth, h.biHeight, h.biPlanes, h.biBitCount = ctypes.sizeof(h), size, -size, 1, 32
        bits, dc = ctypes.c_void_p(), user32.GetDC(None)
        color = gdi32.CreateDIBSection(dc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
        user32.ReleaseDC(None, dc)
        mask = gdi32.CreateBitmap(size, size, 1, 1, None)
        try:
            if not (color and mask and bits.value):
                raise OSError("no bitmap")
            data = square(img, size)
            ctypes.memmove(bits, data, len(data))
            icon = user32.CreateIconIndirect(ctypes.byref(ICONINFO(True, 0, 0, mask, color)))
        finally:
            for b in (color, mask):
                if b:
                    gdi32.DeleteObject(b)
        if icon:
            return icon
    except Exception:
        pass
    return user32.LoadIconW(None, ctypes.c_void_p(32512))      # IDI_APPLICATION


class Tray:
    def __init__(self, hwnd, icon, tip):
        self.hwnd, self.icon, self.tip, self.added = hwnd, icon, tip, False

    def _data(self):
        d = NOTIFYICONDATAW()
        d.cbSize, d.hWnd, d.uID = ctypes.sizeof(d), self.hwnd, 1
        d.uFlags, d.uCallbackMessage, d.hIcon = NIF_MESSAGE | NIF_ICON | NIF_TIP, WM_TRAY, self.icon
        d.szTip = self.tip[:127]
        return d

    def add(self):
        self.added = bool(shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(self._data())))
        return self.added

    def update(self, icon, tip):
        old, self.icon, self.tip = self.icon, icon, tip
        if self.added:
            shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(self._data()))
        if old and old != icon:
            user32.DestroyIcon(old)

    def remove(self):
        if self.added:
            shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._data()))
            self.added = False
        if self.icon:
            user32.DestroyIcon(self.icon)
            self.icon = None
