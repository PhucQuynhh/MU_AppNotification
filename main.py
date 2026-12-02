import ctypes
import hashlib
import io
import json
import os
import sys
import threading
import tkinter as tk
import winreg
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes as wt
from datetime import datetime, timedelta, timezone

import customtkinter as ctk
import requests
from PIL import Image, ImageDraw, ImageFont, ImageOps

API_KEY = "8e71e84dc23c45598cfbe5774f360a0c"
HEADERS = {"X-Auth-Token": API_KEY}
MU_TEAM_ID = 66  # Manchester United
VN_TZ = timezone(timedelta(hours=7))

APP_NAME = "MU_Tracker"
RUN_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"

POLL_LIVE_MS = 20_000      # 20 giây khi đang đá hoặc sát giờ bóng lăn
POLL_IDLE_MS = 180_000     # 3 phút khi chưa có trận
STANDINGS_REFRESH_S = 60   # Làm mới BXH tối đa mỗi 60s khi live

# Bảng màu Dark Mode hiện đại (Obsidian + Man Utd Crimson)
BG_APP = "#0D0F14"
BG_SURFACE = "#151922"
BG_SURFACE_ALT = "#1B202C"
BG_HERO = "#1E1217"
BG_MU_ROW = "#29141A"
BG_PILL = "#222836"
BG_TASKBAR_WIDGET = "#1C1F26"
BG_TASKBAR_LIVE = "#2B1218"

BORDER_SUBTLE = "#232938"
BORDER_TASKBAR = "#2F3646"
BORDER_MU = "#991B1B"
BORDER_LIVE = "#EF4444"

ACCENT_RED = "#DA291C"
ACCENT_RED_HOVER = "#B01E13"
ACCENT_GOLD = "#FBBF24"
ACCENT_SKY = "#38BDF8"
ACCENT_GREEN = "#22C55E"
ACCENT_AMBER = "#F59E0B"

TEXT_PRIMARY = "#F3F4F6"
TEXT_SECONDARY = "#9CA3AF"
TEXT_MUTED = "#6B7280"

FONT_FAMILY = "Segoe UI"
FONT_MONO = "Consolas"

WEEKDAY_VN = ["T2", "T3", "T4", "T5", "T6", "T7", "CN"]

STATUS_MAP = {
    "IN_PLAY": ("● ĐANG ĐÁ", "#EF4444", "#2F1418"),
    "PAUSED": ("● NGHỈ GIỮA HIỆP", "#F59E0B", "#2D2211"),
    "FINISHED": ("KẾT THÚC", "#9CA3AF", "#1F2430"),
    "SCHEDULED": ("SẮP ĐÁ", "#38BDF8", "#122636"),
    "TIMED": ("SẮP ĐÁ", "#38BDF8", "#122636"),
    "POSTPONED": ("HOÃN", "#F97316", "#2E1C12"),
    "CANCELLED": ("HỦY", "#EF4444", "#2F1418"),
}

ctk.set_appearance_mode("dark")


def get_app_data_dir() -> str:
    base_dir = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    path = os.path.join(base_dir, APP_NAME)
    os.makedirs(path, exist_ok=True)
    return path


# ----------------------------------------------------------------------
# Settings & Windows Startup Helpers
# ----------------------------------------------------------------------
class SettingsStore:
    def __init__(self):
        self.path = os.path.join(get_app_data_dir(), "settings.json")
        self.data = {
            "startup_initialized": False,
            "notifications": True,
            "widget_x": None,
            "widget_y": None,
        }
        self.load()

    def load(self):
        try:
            if os.path.exists(self.path):
                with open(self.path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    self.data.update(loaded)
        except Exception:
            pass

    def save(self):
        try:
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump(self.data, f, indent=2, ensure_ascii=False)
        except Exception:
            pass


def get_startup_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --minimized'
    py_dir = os.path.dirname(sys.executable)
    pythonw = os.path.join(py_dir, "pythonw.exe")
    runner = pythonw if os.path.exists(pythonw) else sys.executable
    script = os.path.abspath(__file__)
    return f'"{runner}" "{script}" --minimized'


def is_startup_enabled() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, APP_NAME)
            return bool(val)
    except OSError:
        return False


def set_startup_enabled(enabled: bool) -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, get_startup_command())
            else:
                try:
                    winreg.DeleteValue(key, APP_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False


# ----------------------------------------------------------------------
# Win32 Native Helpers (Taskbar Geometry, Rounded Corners, Tray & Toast)
# ----------------------------------------------------------------------
class _RECT(ctypes.Structure):
    _fields_ = [("left", wt.LONG), ("top", wt.LONG), ("right", wt.LONG), ("bottom", wt.LONG)]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("rcMonitor", _RECT),
        ("rcWork", _RECT),
        ("dwFlags", wt.DWORD),
    ]


class _NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("hWnd", wt.HWND),
        ("uID", wt.UINT),
        ("uFlags", wt.UINT),
        ("uCallbackMessage", wt.UINT),
        ("hIcon", wt.HICON),
        ("szTip", wt.WCHAR * 128),
        ("dwState", wt.DWORD),
        ("dwStateMask", wt.DWORD),
        ("szInfo", wt.WCHAR * 256),
        ("uTimeoutOrVersion", wt.UINT),
        ("szInfoTitle", wt.WCHAR * 64),
        ("dwInfoFlags", wt.DWORD),
        ("guidItem", ctypes.c_byte * 16),
        ("hBalloonIcon", wt.HICON),
    ]


_WNDPROC_TYPE = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


class _WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wt.UINT),
        ("lpfnWndProc", _WNDPROC_TYPE),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wt.HINSTANCE),
        ("hIcon", wt.HICON),
        ("hCursor", wt.HANDLE),
        ("hbrBackground", wt.HANDLE),
        ("lpszMenuName", wt.LPCWSTR),
        ("lpszClassName", wt.LPCWSTR),
    ]


def apply_win11_rounded_corners(tk_win):
    try:
        tk_win.update_idletasks()
        hwnd = tk_win.winfo_id()
        dwm = ctypes.windll.dwmapi
        # DWMWA_WINDOW_CORNER_PREFERENCE = 33, DWMWCP_ROUND = 2
        val = ctypes.c_int(2)
        dwm.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(val), ctypes.sizeof(val))
    except Exception:
        pass


def make_toolwindow_noactivate(tk_win):
    try:
        tk_win.update_idletasks()
        hwnd = tk_win.winfo_id()
        user32 = ctypes.windll.user32
        GWL_EXSTYLE = -20
        WS_EX_TOOLWINDOW = 0x00000080
        WS_EX_NOACTIVATE = 0x08000000
        WS_EX_APPWINDOW = 0x00040000
        ex = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        ex = (ex | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE) & ~WS_EX_APPWINDOW
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex)
    except Exception:
        pass


def get_primary_monitor_rects() -> tuple[tuple[int, int, int, int], tuple[int, int, int, int]]:
    user32 = ctypes.windll.user32
    try:
        pt = wt.POINT(0, 0)
        hmon = user32.MonitorFromPoint(pt, 1)
        mi = _MONITORINFO()
        mi.cbSize = ctypes.sizeof(_MONITORINFO)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            m = mi.rcMonitor
            w = mi.rcWork
            return (m.left, m.top, m.right, m.bottom), (w.left, w.top, w.right, w.bottom)
    except Exception:
        pass
    sw = user32.GetSystemMetrics(0)
    sh = user32.GetSystemMetrics(1)
    return (0, 0, sw, sh), (0, 0, sw, max(100, sh - 48))


def is_fullscreen_app_active() -> bool:
    """Ẩn widget khi người dùng đang xem video/chơi game toàn màn hình."""
    try:
        user32 = ctypes.windll.user32
        fg = user32.GetForegroundWindow()
        if not fg:
            return False
        cls_buf = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(fg, cls_buf, 64)
        if cls_buf.value in ("Shell_TrayWnd", "Shell_SecondaryTrayWnd", "Progman", "WorkerW"):
            return False
        r = _RECT()
        if not user32.GetWindowRect(fg, ctypes.byref(r)):
            return False
        mon, _ = get_primary_monitor_rects()
        return (
            r.left <= mon[0]
            and r.top <= mon[1]
            and r.right >= mon[2]
            and r.bottom >= mon[3]
        )
    except Exception:
        return False


def compute_default_taskbar_pos(widget_w: int, widget_h: int) -> tuple[int, int]:
    """Tính tọa độ mặc định ngay trên thanh Taskbar (bên trái khay hệ thống)."""
    user32 = ctypes.windll.user32
    mon, work = get_primary_monitor_rects()
    try:
        tb = user32.FindWindowW("Shell_TrayWnd", None)
        if tb:
            r_tb = _RECT()
            user32.GetWindowRect(tb, ctypes.byref(r_tb))
            tb_w = r_tb.right - r_tb.left
            tb_h = r_tb.bottom - r_tb.top
            if tb_w > 200 and 24 <= tb_h <= 120:
                tn = user32.FindWindowExW(tb, 0, "TrayNotifyWnd", None)
                if tn:
                    r_tn = _RECT()
                    user32.GetWindowRect(tn, ctypes.byref(r_tn))
                    if r_tn.left > r_tb.left + widget_w + 20:
                        x = r_tn.left - widget_w - 10
                        y = r_tb.top + max(2, (tb_h - widget_h) // 2)
                        return x, y
                x = r_tb.right - widget_w - 280
                y = r_tb.top + max(2, (tb_h - widget_h) // 2)
                return max(8, x), y
    except Exception:
        pass

    # Fallback dựa theo WorkArea
    if work[3] < mon[3]:
        tb_h = mon[3] - work[3]
        return max(8, mon[2] - widget_w - 260), work[3] + max(2, (tb_h - widget_h) // 2)
    if work[1] > mon[1]:
        tb_h = work[1] - mon[1]
        return max(8, mon[2] - widget_w - 260), mon[1] + max(2, (tb_h - widget_h) // 2)
    return max(8, mon[2] - widget_w - 260), max(8, mon[3] - widget_h - 6)


class WindowsTray:
    """System Tray Icon & Thông báo Windows gốc qua Shell_NotifyIconW."""

    WM_TRAYICON = 0x0400 + 20
    WM_LBUTTONUP = 0x0202
    WM_RBUTTONUP = 0x0205
    WM_DESTROY = 0x0002

    NIM_ADD = 0x00000000
    NIM_MODIFY = 0x00000001
    NIM_DELETE = 0x00000002

    NIF_MESSAGE = 0x00000001
    NIF_ICON = 0x00000002
    NIF_TIP = 0x00000004
    NIF_INFO = 0x00000010
    NIIF_INFO = 0x00000001

    def __init__(self, on_left_click, on_right_click):
        self.on_left_click = on_left_click
        self.on_right_click = on_right_click
        self.hwnd = None
        self.hicon = None
        self._ready = threading.Event()
        self._stopped = False
        self._wndproc_ref = None
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()
        self._ready.wait(timeout=2.0)

    def _run_loop(self):
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
        user32.DefWindowProcW.restype = ctypes.c_ssize_t
        hinst = kernel32.GetModuleHandleW(None)
        cls_name = f"MUTrackerTray_{os.getpid()}"

        def wnd_proc(hwnd, msg, wparam, lparam):
            if msg == self.WM_TRAYICON:
                if lparam == self.WM_LBUTTONUP:
                    self.on_left_click()
                elif lparam == self.WM_RBUTTONUP:
                    pt = wt.POINT()
                    user32.GetCursorPos(ctypes.byref(pt))
                    self.on_right_click(pt.x, pt.y)
                return 0
            if msg == self.WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        self._wndproc_ref = _WNDPROC_TYPE(wnd_proc)
        wc = _WNDCLASSW()
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinst
        wc.lpszClassName = cls_name
        user32.RegisterClassW(ctypes.byref(wc))

        self.hwnd = user32.CreateWindowExW(
            0, cls_name, "MU_Tracker_Tray", 0, 0, 0, 0, 0, 0, 0, hinst, None
        )
        self.hicon = user32.LoadIconW(0, 32512)  # IDI_APPLICATION fallback

        nid = self._make_nid(self.NIF_MESSAGE | self.NIF_ICON | self.NIF_TIP, tip="Manchester United Tracker")
        ctypes.windll.shell32.Shell_NotifyIconW(self.NIM_ADD, ctypes.byref(nid))
        self._ready.set()

        msg = wt.MSG()
        while not self._stopped and user32.GetMessageW(ctypes.byref(msg), 0, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def _make_nid(self, flags: int, tip: str = "", title: str = "", info: str = "") -> _NOTIFYICONDATAW:
        nid = _NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
        nid.hWnd = self.hwnd
        nid.uID = 1
        nid.uFlags = flags
        nid.uCallbackMessage = self.WM_TRAYICON
        nid.hIcon = self.hicon
        if tip:
            nid.szTip = tip[:127]
        if title:
            nid.szInfoTitle = title[:63]
        if info:
            nid.szInfo = info[:255]
        nid.dwInfoFlags = self.NIIF_INFO
        return nid

    def set_icon_from_file(self, ico_path: str):
        if not self.hwnd or not os.path.exists(ico_path):
            return
        try:
            IMAGE_ICON = 1
            LR_LOADFROMFILE = 0x0010
            hicon = ctypes.windll.user32.LoadImageW(0, ico_path, IMAGE_ICON, 32, 32, LR_LOADFROMFILE)
            if hicon:
                self.hicon = hicon
                nid = self._make_nid(self.NIF_ICON)
                ctypes.windll.shell32.Shell_NotifyIconW(self.NIM_MODIFY, ctypes.byref(nid))
        except Exception:
            pass

    def update_tooltip(self, tip: str):
        if not self.hwnd:
            return
        try:
            nid = self._make_nid(self.NIF_TIP, tip=tip)
            ctypes.windll.shell32.Shell_NotifyIconW(self.NIM_MODIFY, ctypes.byref(nid))
        except Exception:
            pass

    def notify(self, title: str, message: str):
        if not self.hwnd:
            return
        try:
            nid = self._make_nid(self.NIF_INFO, title=title, info=message)
            ctypes.windll.shell32.Shell_NotifyIconW(self.NIM_MODIFY, ctypes.byref(nid))
        except Exception:
            pass

    def stop(self):
        self._stopped = True
        if self.hwnd:
            try:
                nid = self._make_nid(0)
                ctypes.windll.shell32.Shell_NotifyIconW(self.NIM_DELETE, ctypes.byref(nid))
                ctypes.windll.user32.PostMessageW(self.hwnd, 0x0010, 0, 0)
            except Exception:
                pass


# ----------------------------------------------------------------------
# Team Crest Manager
# ----------------------------------------------------------------------
class CrestManager:
    """Quản lý tải bất đồng bộ, resize và cache icon (crest) các đội bóng."""

    def __init__(self, root: ctk.CTk, on_mu_ico_ready=None):
        self.root = root
        self.on_mu_ico_ready = on_mu_ico_ready
        self.session = requests.Session()
        self.executor = ThreadPoolExecutor(max_workers=6)
        self.lock = threading.Lock()
        self.pil_cache: dict[str, Image.Image] = {}
        self.ctk_cache: dict[tuple[str, int], ctk.CTkImage] = {}
        self.pending: dict[str, list[tuple[ctk.CTkLabel, int, str]]] = {}

        self.cache_dir = os.path.join(get_app_data_dir(), "crest_cache")
        os.makedirs(self.cache_dir, exist_ok=True)
        self.mu_ico_path = os.path.join(self.cache_dir, "mu_crest.ico")

    def _cache_path(self, url: str) -> str:
        digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]
        return os.path.join(self.cache_dir, f"{digest}.png")

    def _make_fallback_pil(self, tla: str, size: int = 64) -> Image.Image:
        img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.ellipse((2, 2, size - 3, size - 3), fill=(42, 49, 66, 255), outline=(75, 85, 110, 255), width=2)
        label = (tla or "?")[:3].upper()
        try:
            font = ImageFont.truetype("segoeui.ttf", max(10, size // 3))
        except Exception:
            font = ImageFont.load_default()
        bbox = draw.textbbox((0, 0), label, font=font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        draw.text(
            ((size - tw) / 2 - bbox[0], (size - th) / 2 - bbox[1]),
            label,
            fill=(229, 231, 235, 255),
            font=font,
        )
        return img

    def _get_ctk_image(self, key: str, pil_img: Image.Image, size: int) -> ctk.CTkImage:
        cache_key = (key, size)
        if cache_key not in self.ctk_cache:
            fitted = ImageOps.contain(pil_img.convert("RGBA"), (size, size), Image.Resampling.LANCZOS)
            canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
            offset = ((size - fitted.width) // 2, (size - fitted.height) // 2)
            canvas.paste(fitted, offset, fitted)
            self.ctk_cache[cache_key] = ctk.CTkImage(light_image=canvas, dark_image=canvas, size=(size, size))
        return self.ctk_cache[cache_key]

    def bind(self, label: ctk.CTkLabel, url: str | None, tla: str, size: int):
        fallback_key = f"fallback:{tla or '?'}"
        if not url or url.lower().endswith(".svg"):
            pil_img = self.pil_cache.setdefault(fallback_key, self._make_fallback_pil(tla))
            label.configure(image=self._get_ctk_image(fallback_key, pil_img, size), text="")
            return

        if url in self.pil_cache:
            label.configure(image=self._get_ctk_image(url, self.pil_cache[url], size), text="")
            return

        placeholder = self.pil_cache.setdefault(fallback_key, self._make_fallback_pil(tla))
        label.configure(image=self._get_ctk_image(fallback_key, placeholder, size), text="")

        with self.lock:
            if url in self.pending:
                self.pending[url].append((label, size, tla))
                return
            self.pending[url] = [(label, size, tla)]

        self.executor.submit(self._load_worker, url)

    def _load_worker(self, url: str):
        pil_img = None
        disk_file = self._cache_path(url)
        try:
            if os.path.exists(disk_file):
                with Image.open(disk_file) as im:
                    pil_img = im.convert("RGBA")
            else:
                resp = self.session.get(url, timeout=10)
                if resp.status_code == 200 and resp.content:
                    with Image.open(io.BytesIO(resp.content)) as im:
                        pil_img = im.convert("RGBA")
                    try:
                        pil_img.save(disk_file, format="PNG")
                    except Exception:
                        pass
        except Exception:
            pil_img = None

        if pil_img is not None and url.endswith("/66.png") and not os.path.exists(self.mu_ico_path):
            try:
                pil_img.save(self.mu_ico_path, format="ICO", sizes=[(16, 16), (32, 32), (48, 48)])
            except Exception:
                pass

        self.root.after(0, lambda: self._apply_loaded(url, pil_img))

    def _apply_loaded(self, url: str, pil_img: Image.Image | None):
        with self.lock:
            waiters = self.pending.pop(url, [])

        if pil_img is None:
            return

        self.pil_cache[url] = pil_img
        if url.endswith("/66.png") and self.on_mu_ico_ready and os.path.exists(self.mu_ico_path):
            self.on_mu_ico_ready(self.mu_ico_path)

        for label, size, _ in waiters:
            try:
                if label.winfo_exists():
                    label.configure(image=self._get_ctk_image(url, pil_img, size), text="")
            except Exception:
                pass


# ----------------------------------------------------------------------
# Windows Taskbar Pill Widget
# ----------------------------------------------------------------------
class TaskbarWidget(ctk.CTkToplevel):
    """Widget mini gắn trên thanh Taskbar Windows (kiểu thời tiết Win 11)."""

    WIDTH = 260
    HEIGHT = 38

    def __init__(self, app: "MUApp"):
        super().__init__(app)
        self.app = app
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.configure(fg_color=BG_TASKBAR_WIDGET)

        self._drag_start = None
        self._dragging = False
        self._hidden_for_fullscreen = False

        self.card = ctk.CTkFrame(
            self,
            fg_color=BG_TASKBAR_WIDGET,
            border_width=1,
            border_color=BORDER_TASKBAR,
            corner_radius=8,
        )
        self.card.pack(fill="both", expand=True)

        inner = ctk.CTkFrame(self.card, fg_color="transparent")
        inner.pack(fill="both", expand=True, padx=8, pady=3)
        self._inner_frame = inner

        # Cụm 2 icon đội bóng bên trái
        icons = ctk.CTkFrame(inner, fg_color="transparent")
        icons.pack(side="left", padx=(0, 7))
        self._icons_frame = icons

        self.lbl_home_icon = ctk.CTkLabel(icons, text="", width=20, height=20)
        self.lbl_home_icon.pack(side="left")

        self.lbl_away_icon = ctk.CTkLabel(icons, text="", width=20, height=20)
        self.lbl_away_icon.pack(side="left", padx=(2, 0))

        # 2 dòng thông tin gọn bên phải
        txt_box = ctk.CTkFrame(inner, fg_color="transparent")
        txt_box.pack(side="left", fill="both", expand=True)
        self._txt_frame = txt_box

        self.lbl_line1 = ctk.CTkLabel(
            txt_box,
            text="MAN UNITED",
            font=(FONT_FAMILY, 11, "bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        )
        self.lbl_line1.pack(fill="x", pady=(1, 0))

        self.lbl_line2 = ctk.CTkLabel(
            txt_box,
            text="Đang tải dữ liệu...",
            font=(FONT_FAMILY, 9),
            text_color=TEXT_SECONDARY,
            anchor="w",
        )
        self.lbl_line2.pack(fill="x", pady=(0, 1))

        self._bind_mouse_events()
        self.place_initial()
        self.after(150, self._init_win32_style)
        self.after(1500, self._keep_above_taskbar_loop)

    def _init_win32_style(self):
        make_toolwindow_noactivate(self)
        apply_win11_rounded_corners(self)

    def _bind_mouse_events(self):
        targets = [
            self, self.card, self._inner_frame, self._icons_frame, self._txt_frame,
            self.lbl_home_icon, self.lbl_away_icon, self.lbl_line1, self.lbl_line2,
        ]
        for w in targets:
            w.bind("<ButtonPress-1>", self._on_lbutton_down)
            w.bind("<B1-Motion>", self._on_lbutton_drag)
            w.bind("<ButtonRelease-1>", self._on_lbutton_up)
            w.bind("<Button-3>", self._on_rclick)
            w.bind("<Enter>", self._on_hover_enter)
            w.bind("<Leave>", self._on_hover_leave)

    def _on_hover_enter(self, _event):
        if self.card.cget("fg_color") == BG_TASKBAR_WIDGET:
            self.card.configure(fg_color="#252A34")

    def _on_hover_leave(self, event):
        if self.card.cget("fg_color") == "#252A34":
            under = self.winfo_containing(event.x_root, event.y_root)
            if under is not None and str(under).startswith(str(self)):
                return
            self.card.configure(fg_color=BG_TASKBAR_WIDGET)

    def _on_lbutton_down(self, event):
        self._drag_start = (event.x_root, event.y_root, self.winfo_x(), self.winfo_y())
        self._dragging = False

    def _on_lbutton_drag(self, event):
        if not self._drag_start:
            return
        sx, sy, wx, wy = self._drag_start
        dx, dy = event.x_root - sx, event.y_root - sy
        if abs(dx) > 5 or abs(dy) > 5:
            self._dragging = True
        if self._dragging:
            self.geometry(f"{self.WIDTH}x{self.HEIGHT}+{wx + dx}+{wy + dy}")

    def _on_lbutton_up(self, _event):
        if self._dragging:
            self.app.settings.data["widget_x"] = self.winfo_x()
            self.app.settings.data["widget_y"] = self.winfo_y()
            self.app.settings.save()
        else:
            self.app.toggle_main_window()
        self._drag_start = None
        self._dragging = False

    def _on_rclick(self, event):
        self.app.show_context_menu(event.x_root, event.y_root)

    def place_initial(self):
        sx = self.app.settings.data.get("widget_x")
        sy = self.app.settings.data.get("widget_y")
        mon, _ = get_primary_monitor_rects()
        if isinstance(sx, int) and isinstance(sy, int):
            # Đảm bảo nằm trong màn hình hợp lệ
            x = max(mon[0], min(sx, mon[2] - self.WIDTH))
            y = max(mon[1], min(sy, mon[3] - self.HEIGHT))
        else:
            x, y = self._scaled_default_pos()
        self.geometry(f"{self.WIDTH}x{self.HEIGHT}+{x}+{y}")

    def _scaled_default_pos(self) -> tuple[int, int]:
        try:
            scale = ctk.ScalingTracker.get_window_dpi_scaling(self)
        except Exception:
            scale = 1.0
        return compute_default_taskbar_pos(int(self.WIDTH * scale), int(self.HEIGHT * scale))

    def reset_to_taskbar(self):
        self.app.settings.data["widget_x"] = None
        self.app.settings.data["widget_y"] = None
        self.app.settings.save()
        x, y = self._scaled_default_pos()
        self.geometry(f"{self.WIDTH}x{self.HEIGHT}+{x}+{y}")

    def _keep_above_taskbar_loop(self):
        try:
            if is_fullscreen_app_active():
                if not self._hidden_for_fullscreen:
                    self._hidden_for_fullscreen = True
                    self.withdraw()
            else:
                if self._hidden_for_fullscreen:
                    self._hidden_for_fullscreen = False
                    self.deiconify()
                hwnd = self.winfo_id()
                # HWND_TOPMOST = -1, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE
                ctypes.windll.user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0002 | 0x0001 | 0x0010)
        except Exception:
            pass
        self.after(1500, self._keep_above_taskbar_loop)

    def update_view(self, featured_match: dict | None, rank_text: str, err_text: str | None = None):
        if err_text and not featured_match:
            self.card.configure(fg_color=BG_TASKBAR_WIDGET, border_color=BORDER_TASKBAR)
            self.app.crests.bind(self.lbl_home_icon, "https://crests.football-data.org/66.png", "MUN", 20)
            self.lbl_away_icon.configure(image=None, text="")
            self.lbl_line1.configure(text="MAN UNITED", text_color=TEXT_PRIMARY)
            self.lbl_line2.configure(text=err_text[:28], text_color="#F87171")
            return

        if not featured_match:
            self.card.configure(fg_color=BG_TASKBAR_WIDGET, border_color=BORDER_TASKBAR)
            self.app.crests.bind(self.lbl_home_icon, "https://crests.football-data.org/66.png", "MUN", 20)
            self.lbl_away_icon.configure(image=None, text="")
            self.lbl_line1.configure(text="MAN UNITED", text_color=TEXT_PRIMARY)
            self.lbl_line2.configure(text=rank_text or "Không có lịch sắp tới", text_color=TEXT_SECONDARY)
            return

        status = featured_match.get("status", "SCHEDULED")
        is_live = status in ("IN_PLAY", "PAUSED")

        home = featured_match.get("homeTeam") or {}
        away = featured_match.get("awayTeam") or {}
        h_tla = (home.get("tla") or (home.get("shortName") or "H")[:3]).upper()
        a_tla = (away.get("tla") or (away.get("shortName") or "A")[:3]).upper()

        self.app.crests.bind(self.lbl_home_icon, home.get("crest"), h_tla, 20)
        self.app.crests.bind(self.lbl_away_icon, away.get("crest"), a_tla, 20)

        score = featured_match.get("score") or {}
        ft = score.get("fullTime") or {}
        ht = score.get("halfTime") or {}
        hg, ag = ft.get("home"), ft.get("away")

        dt_vn = MUApp.parse_vn_dt(featured_match.get("utcDate"))
        hour_str, date_str, rel_str = MUApp.format_vn_time(dt_vn)
        rank_part = rank_text or "PL --"

        if is_live:
            self.card.configure(fg_color=BG_TASKBAR_LIVE, border_color=BORDER_LIVE)
            tag = "HT" if status == "PAUSED" else "● LIVE"
            score_str = f"{hg}-{ag}" if hg is not None and ag is not None else "0-0"
            self.lbl_line1.configure(text=f"{tag}  {h_tla} {score_str} {a_tla}", text_color=ACCENT_GOLD)
            ht_h, ht_a = ht.get("home"), ht.get("away")
            sub = f"H1 {ht_h}-{ht_a} • {rank_part}" if ht_h is not None and ht_a is not None else f"Đang đá • {rank_part}"
            self.lbl_line2.configure(text=sub, text_color=TEXT_PRIMARY)
        else:
            self.card.configure(fg_color=BG_TASKBAR_WIDGET, border_color=BORDER_TASKBAR)
            opp_tla = a_tla if home.get("id") == MU_TEAM_ID else h_tla
            is_home = home.get("id") == MU_TEAM_ID
            venue = "(H)" if is_home else "(A)"
            self.lbl_line1.configure(text=f"MU vs {opp_tla} {venue} • {hour_str}", text_color=TEXT_PRIMARY)
            when = rel_str if rel_str in ("Hôm nay", "Ngày mai") or rel_str.startswith("Còn") else date_str
            self.lbl_line2.configure(text=f"{rank_part} • {when}", text_color=ACCENT_SKY if when == "Hôm nay" else TEXT_SECONDARY)


# ----------------------------------------------------------------------
# Main Application Window
# ----------------------------------------------------------------------
class MUApp(ctk.CTk):
    def __init__(self, start_minimized: bool = False):
        super().__init__()
        self.title("Manchester United • Lịch đấu & BXH")
        self.geometry("640x760")
        self.minsize(560, 620)
        self.configure(fg_color=BG_APP)
        self.protocol("WM_DELETE_WINDOW", self.hide_main_window)

        self.settings = SettingsStore()
        if not self.settings.data.get("startup_initialized"):
            # Tự động bật khởi động cùng Windows lần đầu (người dùng có thể tắt lại bằng công tắc)
            set_startup_enabled(True)
            self.settings.data["startup_initialized"] = True
            self.settings.save()

        self.tray = WindowsTray(
            on_left_click=lambda: self.after(0, self.toggle_main_window),
            on_right_click=lambda x, y: self.after(0, lambda: self.show_context_menu(x, y)),
        )
        self.crests = CrestManager(self, on_mu_ico_ready=self._on_mu_ico_ready)

        self.all_matches: list[dict] = []
        self.standings_data: dict | None = None
        self.standings_err: str | None = None
        self._last_standings_fetch = 0.0
        self._is_fetching = False
        self._poll_job = None

        self._last_match_snapshot: dict[int, tuple[str, int | None, int | None]] = {}
        self._notified_live: set[int] = set()
        self._notified_upcoming: set[int] = set()

        self.active_tab = "matches"
        self.match_mode = "Sắp đá"

        self._build_header()
        self._build_nav()
        self._build_body()
        self._build_context_menu()

        self.taskbar_widget = TaskbarWidget(self)
        if start_minimized:
            self.withdraw()

        self.refresh_async(force_standings=True)

    # ------------------------------------------------------------------
    # Window / Tray / Menu Lifecycle
    # ------------------------------------------------------------------
    def _on_mu_ico_ready(self, ico_path: str):
        self.tray.set_icon_from_file(ico_path)
        try:
            self.iconbitmap(ico_path)
        except Exception:
            pass

    def _build_context_menu(self):
        self.ctx_menu = tk.Menu(
            self,
            tearoff=0,
            bg=BG_SURFACE_ALT,
            fg=TEXT_PRIMARY,
            activebackground=ACCENT_RED,
            activeforeground="#FFFFFF",
            bd=1,
            font=(FONT_FAMILY, 10),
        )
        self.startup_var = tk.BooleanVar(value=is_startup_enabled())
        self.notif_var = tk.BooleanVar(value=bool(self.settings.data.get("notifications", True)))

        self.ctx_menu.add_command(label="Mở / Ẩn bảng chi tiết", command=self.toggle_main_window)
        self.ctx_menu.add_command(label="Cập nhật ngay", command=lambda: self.refresh_async(force_standings=True))
        self.ctx_menu.add_separator()
        self.ctx_menu.add_checkbutton(
            label="Khởi động cùng Windows",
            variable=self.startup_var,
            command=self._on_toggle_startup_from_menu,
        )
        self.ctx_menu.add_checkbutton(
            label="Thông báo bàn thắng & trận đấu",
            variable=self.notif_var,
            command=self._on_toggle_notifications,
        )
        self.ctx_menu.add_command(label="Đưa widget về góc Taskbar", command=lambda: self.taskbar_widget.reset_to_taskbar())
        self.ctx_menu.add_separator()
        self.ctx_menu.add_command(label="Thoát hoàn toàn", command=self.exit_app)

    def show_context_menu(self, x_root: int, y_root: int):
        self.startup_var.set(is_startup_enabled())
        self.notif_var.set(bool(self.settings.data.get("notifications", True)))
        try:
            self.ctx_menu.tk_popup(x_root, y_root)
        finally:
            self.ctx_menu.grab_release()

    def _on_toggle_startup_from_menu(self):
        target = self.startup_var.get()
        ok = set_startup_enabled(target)
        actual = is_startup_enabled() if ok else not target
        self.startup_var.set(actual)
        self.sw_startup.select() if actual else self.sw_startup.deselect()

    def _on_toggle_startup_from_switch(self):
        target = bool(self.sw_startup.get())
        set_startup_enabled(target)
        actual = is_startup_enabled()
        self.startup_var.set(actual)
        if actual != target:
            self.sw_startup.select() if actual else self.sw_startup.deselect()

    def _on_toggle_notifications(self):
        self.settings.data["notifications"] = bool(self.notif_var.get())
        self.settings.save()

    def hide_main_window(self):
        self.withdraw()

    def show_main_window(self):
        self.deiconify()
        self.lift()
        self.focus_force()

    def toggle_main_window(self):
        if self.state() == "withdrawn":
            self.show_main_window()
        else:
            self.hide_main_window()

    def exit_app(self):
        if self._poll_job:
            try:
                self.after_cancel(self._poll_job)
            except Exception:
                pass
        self.tray.stop()
        try:
            self.taskbar_widget.destroy()
        except Exception:
            pass
        self.destroy()

    # ------------------------------------------------------------------
    # UI Structure
    # ------------------------------------------------------------------
    def _build_header(self):
        header_card = ctk.CTkFrame(
            self,
            fg_color=BG_SURFACE,
            border_width=1,
            border_color=BORDER_SUBTLE,
            corner_radius=14,
        )
        header_card.pack(fill="x", padx=16, pady=(14, 10))

        inner = ctk.CTkFrame(header_card, fg_color="transparent")
        inner.pack(fill="x", padx=14, pady=12)

        self.lbl_mu_logo = ctk.CTkLabel(inner, text="", width=42, height=42)
        self.lbl_mu_logo.pack(side="left", padx=(0, 12))
        self.crests.bind(self.lbl_mu_logo, "https://crests.football-data.org/66.png", "MUN", 40)

        title_box = ctk.CTkFrame(inner, fg_color="transparent")
        title_box.pack(side="left", fill="x", expand=True)

        ctk.CTkLabel(
            title_box,
            text="MANCHESTER UNITED",
            font=(FONT_FAMILY, 18, "bold"),
            text_color=TEXT_PRIMARY,
        ).pack(anchor="w")

        self.lbl_status = ctk.CTkLabel(
            title_box,
            text="Đang khởi tạo dữ liệu...",
            font=(FONT_FAMILY, 11),
            text_color=TEXT_SECONDARY,
        )
        self.lbl_status.pack(anchor="w", pady=(1, 0))

        right_box = ctk.CTkFrame(inner, fg_color="transparent")
        right_box.pack(side="right")

        self.btn_refresh = ctk.CTkButton(
            right_box,
            text="↻ Làm mới",
            width=96,
            height=32,
            corner_radius=8,
            font=(FONT_FAMILY, 12, "bold"),
            fg_color=ACCENT_RED,
            hover_color=ACCENT_RED_HOVER,
            command=lambda: self.refresh_async(force_standings=True),
        )
        self.btn_refresh.pack(anchor="e")

        self.sw_startup = ctk.CTkSwitch(
            right_box,
            text="Chạy cùng Windows",
            font=(FONT_FAMILY, 10),
            text_color=TEXT_SECONDARY,
            switch_width=34,
            switch_height=18,
            progress_color=ACCENT_RED,
            button_color=TEXT_PRIMARY,
            command=self._on_toggle_startup_from_switch,
        )
        self.sw_startup.pack(anchor="e", pady=(6, 0))
        if is_startup_enabled():
            self.sw_startup.select()

    def _build_nav(self):
        nav_wrap = ctk.CTkFrame(self, fg_color="transparent")
        nav_wrap.pack(fill="x", padx=16, pady=(0, 8))

        self.main_nav = ctk.CTkSegmentedButton(
            nav_wrap,
            values=["Lịch & Tỉ số", "BXH Ngoại hạng Anh"],
            height=36,
            corner_radius=10,
            font=(FONT_FAMILY, 13, "bold"),
            fg_color=BG_SURFACE,
            unselected_color=BG_SURFACE,
            unselected_hover_color=BG_SURFACE_ALT,
            selected_color=ACCENT_RED,
            selected_hover_color=ACCENT_RED_HOVER,
            text_color=TEXT_PRIMARY,
            command=self._on_nav_change,
        )
        self.main_nav.set("Lịch & Tỉ số")
        self.main_nav.pack(fill="x")

    def _build_body(self):
        self.body = ctk.CTkFrame(self, fg_color="transparent")
        self.body.pack(fill="both", expand=True, padx=16, pady=(0, 14))

        self.view_matches = ctk.CTkFrame(self.body, fg_color="transparent")
        self.view_matches.pack(fill="both", expand=True)

        sub_bar = ctk.CTkFrame(self.view_matches, fg_color="transparent")
        sub_bar.pack(fill="x", pady=(2, 8))

        self.match_filter = ctk.CTkSegmentedButton(
            sub_bar,
            values=["Sắp đá", "Kết quả"],
            width=210,
            height=30,
            corner_radius=8,
            font=(FONT_FAMILY, 12, "bold"),
            fg_color=BG_SURFACE,
            unselected_color=BG_SURFACE,
            unselected_hover_color=BG_SURFACE_ALT,
            selected_color=BG_PILL,
            selected_hover_color=BG_SURFACE_ALT,
            text_color=TEXT_PRIMARY,
            command=self._on_match_mode_change,
        )
        self.match_filter.set("Sắp đá")
        self.match_filter.pack(side="left")

        self.lbl_match_summary = ctk.CTkLabel(
            sub_bar,
            text="",
            font=(FONT_FAMILY, 11),
            text_color=TEXT_SECONDARY,
        )
        self.lbl_match_summary.pack(side="right")

        self.match_scroll = ctk.CTkScrollableFrame(
            self.view_matches,
            fg_color="transparent",
            scrollbar_button_color="#2A3142",
            scrollbar_button_hover_color="#3B455E",
        )
        self.match_scroll.pack(fill="both", expand=True)

        self.view_standings = ctk.CTkFrame(self.body, fg_color="transparent")

        self.standing_scroll = ctk.CTkScrollableFrame(
            self.view_standings,
            fg_color="transparent",
            scrollbar_button_color="#2A3142",
            scrollbar_button_hover_color="#3B455E",
        )
        self.standing_scroll.pack(fill="both", expand=True)

    # ------------------------------------------------------------------
    # Navigation & Helpers
    # ------------------------------------------------------------------
    def _on_nav_change(self, value: str):
        if value == "Lịch & Tỉ số":
            self.active_tab = "matches"
            self.view_standings.pack_forget()
            self.view_matches.pack(fill="both", expand=True)
        else:
            self.active_tab = "standings"
            self.view_matches.pack_forget()
            self.view_standings.pack(fill="both", expand=True)

    def _on_match_mode_change(self, value: str):
        self.match_mode = value
        self.render_matches()
        try:
            self.match_scroll._parent_canvas.yview_moveto(0)
        except Exception:
            pass

    @staticmethod
    def clear_frame(frame: ctk.CTkFrame):
        for w in frame.winfo_children():
            w.destroy()

    @staticmethod
    def parse_vn_dt(utc_str: str | None) -> datetime | None:
        if not utc_str:
            return None
        try:
            dt_utc = datetime.fromisoformat(utc_str.replace("Z", "+00:00"))
            return dt_utc.astimezone(VN_TZ)
        except Exception:
            return None

    @staticmethod
    def format_vn_time(dt_vn: datetime | None) -> tuple[str, str, str]:
        if not dt_vn:
            return "--:--", "--/--", ""
        hour_str = dt_vn.strftime("%H:%M")
        date_str = dt_vn.strftime("%d/%m")
        weekday = WEEKDAY_VN[dt_vn.weekday()]
        now_vn = datetime.now(VN_TZ)
        delta_days = (dt_vn.date() - now_vn.date()).days
        if delta_days == 0:
            rel = "Hôm nay"
        elif delta_days == 1:
            rel = "Ngày mai"
        elif 1 < delta_days <= 7:
            rel = f"Còn {delta_days} ngày"
        else:
            rel = f"{weekday}, {dt_vn.strftime('%d/%m/%Y')}"
        return hour_str, date_str, rel

    @staticmethod
    def mu_outcome(match: dict) -> tuple[str, str, str] | None:
        if match.get("status") != "FINISHED":
            return None
        score_ft = ((match.get("score") or {}).get("fullTime")) or {}
        hg, ag = score_ft.get("home"), score_ft.get("away")
        if hg is None or ag is None:
            return None
        is_home_mu = (match.get("homeTeam") or {}).get("id") == MU_TEAM_ID
        mu_g, opp_g = (hg, ag) if is_home_mu else (ag, hg)
        if mu_g > opp_g:
            return ("THẮNG", ACCENT_GREEN, "#122B1D")
        if mu_g < opp_g:
            return ("THUA", "#EF4444", "#2F1418")
        return ("HÒA", ACCENT_AMBER, "#2D2211")

    # ------------------------------------------------------------------
    # Data Fetching & Adaptive Live Polling
    # ------------------------------------------------------------------
    def refresh_async(self, force_standings: bool = False):
        if self._is_fetching:
            return
        self._is_fetching = True
        self.btn_refresh.configure(state="disabled", text="Đang tải...")
        if not self.all_matches:
            self.lbl_status.configure(text="Đang đồng bộ dữ liệu...")
        threading.Thread(
            target=self._fetch_data_worker,
            args=(force_standings,),
            daemon=True,
        ).start()

    def _fetch_data_worker(self, force_standings: bool):
        matches_data, matches_err = None, None
        standings_data, standings_err = self.standings_data, self.standings_err

        try:
            r_m = requests.get(
                f"https://api.football-data.org/v4/teams/{MU_TEAM_ID}/matches",
                headers=HEADERS,
                timeout=12,
            )
            matches_data = r_m.json()
        except Exception as e:
            matches_err = str(e)

        now_ts = datetime.now().timestamp()
        need_standings = (
            force_standings
            or self.standings_data is None
            or (now_ts - self._last_standings_fetch) >= STANDINGS_REFRESH_S
        )
        if need_standings:
            try:
                r_s = requests.get(
                    "https://api.football-data.org/v4/competitions/PL/standings",
                    headers=HEADERS,
                    timeout=12,
                )
                standings_data = r_s.json()
                standings_err = None
                self._last_standings_fetch = now_ts
            except Exception as e:
                standings_err = str(e)

        self.after(
            0,
            lambda: self._apply_fetched_data(
                matches_data, matches_err, standings_data, standings_err
            ),
        )

    def _extract_mu_rank_summary(self, standings_data: dict | None) -> tuple[str, str]:
        if not standings_data or "standings" not in standings_data:
            return "", ""
        tables = standings_data.get("standings") or []
        total = next((s for s in tables if s.get("type") == "TOTAL"), tables[0] if tables else None)
        if not total:
            return "", ""
        for row in total.get("table", []):
            if (row.get("team") or {}).get("id") == MU_TEAM_ID:
                return (
                    f"PL #{row['position']} • {row['points']} điểm",
                    f"PL #{row['position']} ({row['points']}đ)",
                )
        return "", ""

    def _check_match_notifications(self, matches: list[dict]):
        notify_on = bool(self.settings.data.get("notifications", True))
        now_vn = datetime.now(VN_TZ)
        first_run = len(self._last_match_snapshot) == 0

        for m in matches:
            mid = m.get("id")
            if not mid:
                continue
            status = m.get("status", "SCHEDULED")
            ft = ((m.get("score") or {}).get("fullTime")) or {}
            hg, ag = ft.get("home"), ft.get("away")

            home_name = (m.get("homeTeam") or {}).get("shortName") or "Home"
            away_name = (m.get("awayTeam") or {}).get("shortName") or "Away"
            prev = self._last_match_snapshot.get(mid)

            if notify_on:
                if status in ("IN_PLAY", "PAUSED"):
                    if mid not in self._notified_live and (prev is None or prev[0] in ("SCHEDULED", "TIMED")):
                        self._notified_live.add(mid)
                        score_txt = f"{hg}-{ag}" if hg is not None and ag is not None else "0-0"
                        self.tray.notify("MU đang thi đấu!", f"{home_name} {score_txt} {away_name}")
                    elif prev is not None and (prev[1], prev[2]) != (hg, ag) and hg is not None and ag is not None:
                        self.tray.notify("CẬP NHẬT TỈ SỐ!", f"{home_name} {hg} - {ag} {away_name}")
                elif not first_run and prev is not None and prev[0] in ("IN_PLAY", "PAUSED") and status == "FINISHED":
                    score_txt = f"{hg} - {ag}" if hg is not None and ag is not None else ""
                    self.tray.notify("HẾT GIỜ!", f"{home_name} {score_txt} {away_name}")
                elif status in ("SCHEDULED", "TIMED") and mid not in self._notified_upcoming:
                    dt_vn = self.parse_vn_dt(m.get("utcDate"))
                    if dt_vn:
                        mins = (dt_vn - now_vn).total_seconds() / 60.0
                        if 0 < mins <= 15:
                            self._notified_upcoming.add(mid)
                            self.tray.notify(
                                f"Sắp đá sau {int(mins)} phút!",
                                f"{home_name} vs {away_name} • {dt_vn.strftime('%H:%M')}",
                            )

            self._last_match_snapshot[mid] = (status, hg, ag)

    def _schedule_next_poll(self, matches: list[dict]):
        if self._poll_job:
            try:
                self.after_cancel(self._poll_job)
            except Exception:
                pass
            self._poll_job = None

        has_live = any(m.get("status") in ("IN_PLAY", "PAUSED") for m in matches)
        imminent = False
        now_vn = datetime.now(VN_TZ)
        for m in matches:
            if m.get("status") in ("SCHEDULED", "TIMED"):
                dt_vn = self.parse_vn_dt(m.get("utcDate"))
                if dt_vn and -7200 <= (dt_vn - now_vn).total_seconds() <= 600:
                    imminent = True
                    break

        is_fast = has_live or imminent
        delay_ms = POLL_LIVE_MS if is_fast else POLL_IDLE_MS
        self._poll_job = self.after(delay_ms, lambda: self.refresh_async(force_standings=False))
        return has_live

    def _apply_fetched_data(self, matches_data, matches_err, standings_data, standings_err):
        self._is_fetching = False
        self.btn_refresh.configure(state="normal", text="↻ Làm mới")
        now_vn = datetime.now(VN_TZ).strftime("%H:%M:%S • %d/%m")

        self.standings_data = standings_data
        self.standings_err = standings_err
        rank_long, rank_short = self._extract_mu_rank_summary(standings_data)

        err_for_widget = None
        if matches_err:
            self.lbl_status.configure(text=f"Lỗi mạng: {matches_err}")
            err_for_widget = "Mất kết nối mạng"
        elif not matches_data or "matches" not in matches_data:
            msg = (matches_data or {}).get("message", "Kiểm tra lại API_KEY")
            self.lbl_status.configure(text=f"Lỗi API: {msg}")
            err_for_widget = "Lỗi đồng bộ API"
        else:
            self.all_matches = sorted(
                matches_data["matches"],
                key=lambda m: (
                    0 if m.get("status") in ("IN_PLAY", "PAUSED") else 1,
                    m.get("utcDate", ""),
                ),
            )
            self._check_match_notifications(self.all_matches)

        has_live = self._schedule_next_poll(self.all_matches)
        if not matches_err and matches_data and "matches" in matches_data:
            prefix = f"{rank_long}  •  " if rank_long else ""
            live_txt = "● LIVE (20s)  •  " if has_live else ""
            self.lbl_status.configure(
                text=f"{live_txt}{prefix}Cập nhật {now_vn}",
                text_color=ACCENT_GOLD if has_live else TEXT_SECONDARY,
            )

        featured = self._get_featured_match()
        self.taskbar_widget.update_view(featured, rank_short, err_for_widget)
        self._update_tray_tooltip(featured, rank_long)

        self.render_matches()
        self.render_standings()

    def _get_featured_match(self) -> dict | None:
        live = [m for m in self.all_matches if m.get("status") in ("IN_PLAY", "PAUSED")]
        if live:
            return live[0]
        upcoming = [
            m for m in self.all_matches
            if m.get("status") in ("SCHEDULED", "TIMED", "POSTPONED")
        ]
        return upcoming[0] if upcoming else None

    def _update_tray_tooltip(self, featured: dict | None, rank_long: str):
        if not featured:
            self.tray.update_tooltip(f"Manchester United • {rank_long}".strip(" •"))
            return
        home = (featured.get("homeTeam") or {}).get("shortName") or "Home"
        away = (featured.get("awayTeam") or {}).get("shortName") or "Away"
        status = featured.get("status")
        ft = ((featured.get("score") or {}).get("fullTime")) or {}
        if status in ("IN_PLAY", "PAUSED"):
            tip = f"LIVE: {home} {ft.get('home', 0)}-{ft.get('away', 0)} {away} • {rank_long}"
        else:
            dt_vn = self.parse_vn_dt(featured.get("utcDate"))
            h, d, _ = self.format_vn_time(dt_vn)
            tip = f"Tiếp theo: {home} vs {away} ({h} {d}) • {rank_long}"
        self.tray.update_tooltip(tip)

    # ------------------------------------------------------------------
    # Rendering: Matches
    # ------------------------------------------------------------------
    def _select_matches(self) -> list[dict]:
        if self.match_mode == "Kết quả":
            finished = [m for m in self.all_matches if m.get("status") == "FINISHED"]
            return finished[::-1][:15]

        live = [m for m in self.all_matches if m.get("status") in ("IN_PLAY", "PAUSED")]
        upcoming = [
            m for m in self.all_matches
            if m.get("status") in ("SCHEDULED", "TIMED", "POSTPONED")
        ]
        return (live + upcoming)[:12]

    def render_matches(self):
        self.clear_frame(self.match_scroll)
        matches = self._select_matches()

        if self.match_mode == "Kết quả":
            self._render_recent_form_summary(matches)
        else:
            live_cnt = sum(1 for m in matches if m.get("status") in ("IN_PLAY", "PAUSED"))
            if live_cnt:
                self.lbl_match_summary.configure(text=f"● {live_cnt} trận đang diễn ra", text_color=ACCENT_RED)
            elif matches:
                self.lbl_match_summary.configure(text=f"{len(matches)} trận sắp tới", text_color=TEXT_SECONDARY)
            else:
                self.lbl_match_summary.configure(text="")

        if not matches:
            empty = ctk.CTkFrame(self.match_scroll, fg_color=BG_SURFACE, corner_radius=12)
            empty.pack(fill="x", pady=16, padx=2)
            ctk.CTkLabel(
                empty,
                text="Chưa có dữ liệu trận đấu.",
                font=(FONT_FAMILY, 13),
                text_color=TEXT_SECONDARY,
            ).pack(pady=28)
            return

        for idx, match in enumerate(matches):
            if idx == 0 and self.match_mode == "Sắp đá":
                self._render_hero_match(match)
            else:
                self._render_match_card(match)

    def _render_recent_form_summary(self, finished_matches: list[dict]):
        recent5 = finished_matches[:5]
        if not recent5:
            self.lbl_match_summary.configure(text="")
            return
        self.lbl_match_summary.configure(text=f"{len(finished_matches)} trận gần nhất", text_color=TEXT_SECONDARY)

        form_bar = ctk.CTkFrame(
            self.match_scroll,
            fg_color=BG_SURFACE,
            border_width=1,
            border_color=BORDER_SUBTLE,
            corner_radius=10,
        )
        form_bar.pack(fill="x", padx=2, pady=(2, 8))

        inner = ctk.CTkFrame(form_bar, fg_color="transparent")
        inner.pack(fill="x", padx=12, pady=8)

        ctk.CTkLabel(
            inner,
            text="PHONG ĐỘ 5 TRẬN GẦN NHẤT",
            font=(FONT_FAMILY, 11, "bold"),
            text_color=TEXT_SECONDARY,
        ).pack(side="left")

        pills = ctk.CTkFrame(inner, fg_color="transparent")
        pills.pack(side="right")

        code_map = {
            "THẮNG": ("T", ACCENT_GREEN, "#122B1D"),
            "HÒA": ("H", ACCENT_AMBER, "#2D2211"),
            "THUA": ("B", "#EF4444", "#2F1418"),
        }
        for m in reversed(recent5):
            outcome = self.mu_outcome(m)
            if not outcome:
                continue
            short, fg, bg = code_map[outcome[0]]
            ctk.CTkLabel(
                pills,
                text=short,
                width=24,
                height=24,
                corner_radius=6,
                font=(FONT_FAMILY, 11, "bold"),
                text_color=fg,
                fg_color=bg,
            ).pack(side="left", padx=2)

    def _render_hero_match(self, m: dict):
        status = m.get("status", "SCHEDULED")
        is_live = status in ("IN_PLAY", "PAUSED")
        badge_text, badge_fg, badge_bg = STATUS_MAP.get(status, (status, TEXT_SECONDARY, BG_PILL))
        if not is_live:
            badge_text = "TRẬN TIẾP THEO"

        home_obj = m.get("homeTeam") or {}
        away_obj = m.get("awayTeam") or {}
        home_name = home_obj.get("shortName") or home_obj.get("name") or "TBD"
        away_name = away_obj.get("shortName") or away_obj.get("name") or "TBD"
        home_tla = home_obj.get("tla") or home_name[:3]
        away_tla = away_obj.get("tla") or away_name[:3]

        is_home_mu = home_obj.get("id") == MU_TEAM_ID
        is_away_mu = away_obj.get("id") == MU_TEAM_ID

        comp = m.get("competition") or {}
        comp_name = comp.get("name") or "Giải đấu"
        matchday = m.get("matchday")
        comp_label = f"{comp_name} • Vòng {matchday}" if matchday else comp_name

        dt_vn = self.parse_vn_dt(m.get("utcDate"))
        hour_str, date_str, rel_str = self.format_vn_time(dt_vn)

        score = m.get("score") or {}
        score_ft = score.get("fullTime") or {}
        score_ht = score.get("halfTime") or {}
        hg, ag = score_ft.get("home"), score_ft.get("away")

        card = ctk.CTkFrame(
            self.match_scroll,
            fg_color=BG_HERO,
            border_width=1,
            border_color=BORDER_LIVE if is_live else BORDER_MU,
            corner_radius=14,
        )
        card.pack(fill="x", padx=2, pady=(2, 10))

        top = ctk.CTkFrame(card, fg_color="transparent")
        top.pack(fill="x", padx=14, pady=(12, 8))

        ctk.CTkLabel(
            top,
            text=comp_label.upper(),
            font=(FONT_FAMILY, 11, "bold"),
            text_color=TEXT_SECONDARY,
        ).pack(side="left")

        ctk.CTkLabel(
            top,
            text=f" {badge_text} ",
            font=(FONT_FAMILY, 10, "bold"),
            text_color=badge_fg,
            fg_color=badge_bg,
            corner_radius=6,
            padx=8,
            pady=2,
        ).pack(side="right")

        grid = ctk.CTkFrame(card, fg_color="transparent")
        grid.pack(fill="x", padx=14, pady=(2, 14))
        grid.grid_columnconfigure(0, weight=1, uniform="hero_team")
        grid.grid_columnconfigure(1, minsize=130)
        grid.grid_columnconfigure(2, weight=1, uniform="hero_team")

        home_box = ctk.CTkFrame(grid, fg_color="transparent")
        home_box.grid(row=0, column=0, sticky="nsew")
        lbl_h_icon = ctk.CTkLabel(home_box, text="", width=48, height=48)
        lbl_h_icon.pack(pady=(2, 6))
        self.crests.bind(lbl_h_icon, home_obj.get("crest"), home_tla, 46)

        ctk.CTkLabel(
            home_box,
            text=home_name,
            font=(FONT_FAMILY, 13, "bold"),
            text_color=ACCENT_GOLD if is_home_mu else TEXT_PRIMARY,
        ).pack()
        ctk.CTkLabel(home_box, text="Sân nhà", font=(FONT_FAMILY, 10), text_color=TEXT_MUTED).pack()

        mid_box = ctk.CTkFrame(grid, fg_color="transparent")
        mid_box.grid(row=0, column=1, sticky="nsew")

        if hg is not None and ag is not None:
            ctk.CTkLabel(
                mid_box,
                text=f"{hg}  -  {ag}",
                font=(FONT_MONO, 26, "bold"),
                text_color=ACCENT_GOLD if is_live else TEXT_PRIMARY,
            ).pack(pady=(12, 2))
            ht_h, ht_a = score_ht.get("home"), score_ht.get("away")
            sub_info = f"Hiệp 1: {ht_h}-{ht_a}" if ht_h is not None and ht_a is not None else f"{hour_str} • {date_str}"
            ctk.CTkLabel(mid_box, text=sub_info, font=(FONT_FAMILY, 11), text_color=TEXT_SECONDARY).pack()
        else:
            ctk.CTkLabel(
                mid_box,
                text=hour_str,
                font=(FONT_MONO, 22, "bold"),
                text_color=ACCENT_SKY,
            ).pack(pady=(10, 2))
            ctk.CTkLabel(mid_box, text=rel_str, font=(FONT_FAMILY, 11, "bold"), text_color=TEXT_PRIMARY).pack()
            ctk.CTkLabel(mid_box, text=f"{date_str} • Giờ VN", font=(FONT_FAMILY, 10), text_color=TEXT_MUTED).pack()

        away_box = ctk.CTkFrame(grid, fg_color="transparent")
        away_box.grid(row=0, column=2, sticky="nsew")
        lbl_a_icon = ctk.CTkLabel(away_box, text="", width=48, height=48)
        lbl_a_icon.pack(pady=(2, 6))
        self.crests.bind(lbl_a_icon, away_obj.get("crest"), away_tla, 46)

        ctk.CTkLabel(
            away_box,
            text=away_name,
            font=(FONT_FAMILY, 13, "bold"),
            text_color=ACCENT_GOLD if is_away_mu else TEXT_PRIMARY,
        ).pack()
        ctk.CTkLabel(away_box, text="Sân khách", font=(FONT_FAMILY, 10), text_color=TEXT_MUTED).pack()

    def _render_match_card(self, m: dict):
        status = m.get("status", "SCHEDULED")
        is_live = status in ("IN_PLAY", "PAUSED")
        badge_text, badge_fg, badge_bg = STATUS_MAP.get(status, (status, TEXT_SECONDARY, BG_PILL))

        outcome = self.mu_outcome(m)
        if outcome:
            badge_text, badge_fg, badge_bg = outcome

        home_obj = m.get("homeTeam") or {}
        away_obj = m.get("awayTeam") or {}
        home_name = home_obj.get("shortName") or home_obj.get("name") or "TBD"
        away_name = away_obj.get("shortName") or away_obj.get("name") or "TBD"
        home_tla = home_obj.get("tla") or home_name[:3]
        away_tla = away_obj.get("tla") or away_name[:3]

        is_home_mu = home_obj.get("id") == MU_TEAM_ID
        is_away_mu = away_obj.get("id") == MU_TEAM_ID

        comp_name = (m.get("competition") or {}).get("name") or "Giải đấu"
        matchday = m.get("matchday")
        comp_label = f"{comp_name} • V{matchday}" if matchday else comp_name

        dt_vn = self.parse_vn_dt(m.get("utcDate"))
        hour_str, date_str, _ = self.format_vn_time(dt_vn)
        weekday = WEEKDAY_VN[dt_vn.weekday()] if dt_vn else ""

        score_ft = ((m.get("score") or {}).get("fullTime")) or {}
        hg, ag = score_ft.get("home"), score_ft.get("away")

        card = ctk.CTkFrame(
            self.match_scroll,
            fg_color=BG_HERO if is_live else BG_SURFACE,
            border_width=1,
            border_color=BORDER_LIVE if is_live else BORDER_SUBTLE,
            corner_radius=12,
        )
        card.pack(fill="x", padx=2, pady=4)

        top = ctk.CTkFrame(card, fg_color="transparent")
        top.pack(fill="x", padx=12, pady=(8, 4))

        venue_tag = "Sân nhà" if is_home_mu else "Sân khách"
        ctk.CTkLabel(
            top,
            text=f"{comp_label}  •  {venue_tag}",
            font=(FONT_FAMILY, 11),
            text_color=TEXT_MUTED,
        ).pack(side="left")

        ctk.CTkLabel(
            top,
            text=f" {badge_text} ",
            font=(FONT_FAMILY, 10, "bold"),
            text_color=badge_fg,
            fg_color=badge_bg,
            corner_radius=6,
            padx=6,
            pady=1,
        ).pack(side="right")

        mid = ctk.CTkFrame(card, fg_color="transparent")
        mid.pack(fill="x", padx=12, pady=(2, 10))
        mid.grid_columnconfigure(0, weight=1, uniform="row_team")
        mid.grid_columnconfigure(1, minsize=96)
        mid.grid_columnconfigure(2, weight=1, uniform="row_team")

        h_side = ctk.CTkFrame(mid, fg_color="transparent")
        h_side.grid(row=0, column=0, sticky="e")

        ctk.CTkLabel(
            h_side,
            text=home_name,
            font=(FONT_FAMILY, 13, "bold" if is_home_mu else "normal"),
            text_color=ACCENT_GOLD if is_home_mu else TEXT_PRIMARY,
            anchor="e",
        ).pack(side="left", padx=(0, 8))

        lbl_h_icon = ctk.CTkLabel(h_side, text="", width=28, height=28)
        lbl_h_icon.pack(side="right")
        self.crests.bind(lbl_h_icon, home_obj.get("crest"), home_tla, 26)

        center_box = ctk.CTkFrame(mid, fg_color=BG_PILL, corner_radius=8)
        center_box.grid(row=0, column=1, padx=8)

        if hg is not None and ag is not None:
            ctk.CTkLabel(
                center_box,
                text=f"{hg} - {ag}",
                font=(FONT_MONO, 14, "bold"),
                text_color=ACCENT_GOLD if is_live else TEXT_PRIMARY,
                width=80,
            ).pack(padx=6, pady=(3, 0))
            ctk.CTkLabel(center_box, text=f"{date_str}", font=(FONT_FAMILY, 9), text_color=TEXT_MUTED).pack(pady=(0, 3))
        else:
            ctk.CTkLabel(
                center_box,
                text=hour_str,
                font=(FONT_MONO, 13, "bold"),
                text_color=ACCENT_SKY,
                width=80,
            ).pack(padx=6, pady=(3, 0))
            ctk.CTkLabel(
                center_box,
                text=f"{weekday} {date_str}".strip(),
                font=(FONT_FAMILY, 10),
                text_color=TEXT_SECONDARY,
            ).pack(pady=(0, 3))

        a_side = ctk.CTkFrame(mid, fg_color="transparent")
        a_side.grid(row=0, column=2, sticky="w")

        lbl_a_icon = ctk.CTkLabel(a_side, text="", width=28, height=28)
        lbl_a_icon.pack(side="left")
        self.crests.bind(lbl_a_icon, away_obj.get("crest"), away_tla, 26)

        ctk.CTkLabel(
            a_side,
            text=away_name,
            font=(FONT_FAMILY, 13, "bold" if is_away_mu else "normal"),
            text_color=ACCENT_GOLD if is_away_mu else TEXT_PRIMARY,
            anchor="w",
        ).pack(side="left", padx=(8, 0))

    # ------------------------------------------------------------------
    # Rendering: Standings
    # ------------------------------------------------------------------
    def _configure_table_columns(self, row_frame: ctk.CTkFrame):
        row_frame.grid_columnconfigure(0, minsize=6)
        row_frame.grid_columnconfigure(1, minsize=34)
        row_frame.grid_columnconfigure(2, weight=1)
        row_frame.grid_columnconfigure(3, minsize=34)
        row_frame.grid_columnconfigure(4, minsize=32)
        row_frame.grid_columnconfigure(5, minsize=32)
        row_frame.grid_columnconfigure(6, minsize=32)
        row_frame.grid_columnconfigure(7, minsize=40)
        row_frame.grid_columnconfigure(8, minsize=44)

    @staticmethod
    def _zone_color(pos: int) -> str:
        if pos <= 4:
            return "#3B82F6"
        if pos == 5:
            return "#F59E0B"
        if pos >= 18:
            return "#EF4444"
        return "transparent"

    def render_standings(self):
        self.clear_frame(self.standing_scroll)
        if self.standings_err or not self.standings_data or "standings" not in self.standings_data:
            err_box = ctk.CTkFrame(self.standing_scroll, fg_color=BG_SURFACE, corner_radius=12)
            err_box.pack(fill="x", pady=16, padx=2)
            ctk.CTkLabel(
                err_box,
                text="Không tải được BXH Ngoại hạng Anh.",
                font=(FONT_FAMILY, 13),
                text_color="#F87171",
            ).pack(pady=28)
            return

        tables = self.standings_data.get("standings") or []
        total_table = next((s for s in tables if s.get("type") == "TOTAL"), tables[0] if tables else None)
        if not total_table:
            return

        hdr = ctk.CTkFrame(self.standing_scroll, fg_color=BG_SURFACE_ALT, corner_radius=8)
        hdr.pack(fill="x", padx=2, pady=(2, 6))
        self._configure_table_columns(hdr)

        headers = [
            (1, "#", "center"),
            (2, "ĐỘI BÓNG", "w"),
            (3, "TR", "center"),
            (4, "T", "center"),
            (5, "H", "center"),
            (6, "B", "center"),
            (7, "HS", "center"),
            (8, "ĐIỂM", "center"),
        ]
        for col, text, anchor in headers:
            ctk.CTkLabel(
                hdr,
                text=text,
                font=(FONT_FAMILY, 11, "bold"),
                text_color=TEXT_SECONDARY,
                anchor=anchor,
            ).grid(row=0, column=col, sticky="ew", padx=2, pady=7)

        for row in total_table.get("table", []):
            pos = row["position"]
            team = row["team"]
            team_id = team.get("id")
            name = team.get("shortName") or team.get("name") or ""
            tla = team.get("tla") or name[:3]

            played = row["playedGames"]
            won = row["won"]
            draw = row["draw"]
            lost = row["lost"]
            gd = row.get("goalDifference", 0)
            gd_str = f"+{gd}" if gd > 0 else str(gd)
            pts = row["points"]

            is_mu = team_id == MU_TEAM_ID
            row_bg = BG_MU_ROW if is_mu else BG_SURFACE
            border_c = BORDER_MU if is_mu else BORDER_SUBTLE

            item = ctk.CTkFrame(
                self.standing_scroll,
                fg_color=row_bg,
                border_width=1,
                border_color=border_c,
                corner_radius=9,
            )
            item.pack(fill="x", padx=2, pady=2)
            self._configure_table_columns(item)

            zone_c = ACCENT_RED if is_mu else self._zone_color(pos)
            zone_bar = ctk.CTkFrame(item, width=4, height=22, fg_color=zone_c, corner_radius=2)
            zone_bar.grid(row=0, column=0, padx=(5, 2), pady=7)

            ctk.CTkLabel(
                item,
                text=str(pos),
                font=(FONT_MONO, 12, "bold"),
                text_color=ACCENT_GOLD if is_mu else TEXT_SECONDARY,
            ).grid(row=0, column=1, sticky="ew", padx=2, pady=7)

            team_cell = ctk.CTkFrame(item, fg_color="transparent")
            team_cell.grid(row=0, column=2, sticky="w", padx=(2, 6), pady=5)

            lbl_icon = ctk.CTkLabel(team_cell, text="", width=22, height=22)
            lbl_icon.pack(side="left", padx=(0, 8))
            self.crests.bind(lbl_icon, team.get("crest"), tla, 22)

            ctk.CTkLabel(
                team_cell,
                text=name,
                font=(FONT_FAMILY, 12, "bold" if is_mu else "normal"),
                text_color=TEXT_PRIMARY,
                anchor="w",
            ).pack(side="left")

            stats = [
                (3, str(played), TEXT_SECONDARY, "normal"),
                (4, str(won), TEXT_SECONDARY, "normal"),
                (5, str(draw), TEXT_SECONDARY, "normal"),
                (6, str(lost), TEXT_SECONDARY, "normal"),
                (7, gd_str, ACCENT_GREEN if gd > 0 else ("#F87171" if gd < 0 else TEXT_SECONDARY), "normal"),
                (8, str(pts), ACCENT_GOLD if is_mu else TEXT_PRIMARY, "bold"),
            ]
            for col, val, color, weight in stats:
                ctk.CTkLabel(
                    item,
                    text=val,
                    font=(FONT_MONO, 12, weight),
                    text_color=color,
                ).grid(row=0, column=col, sticky="ew", padx=2, pady=7)

        legend = ctk.CTkFrame(self.standing_scroll, fg_color="transparent")
        legend.pack(fill="x", padx=6, pady=(10, 6))
        for color, label in [
            ("#3B82F6", "Top 4: Champions League"),
            ("#F59E0B", "Hạng 5: Europa League"),
            ("#EF4444", "18–20: Xuống hạng"),
        ]:
            ctk.CTkLabel(legend, text="●", font=(FONT_FAMILY, 11), text_color=color).pack(side="left", padx=(0, 4))
            ctk.CTkLabel(legend, text=label, font=(FONT_FAMILY, 11), text_color=TEXT_MUTED).pack(side="left", padx=(0, 14))


if __name__ == "__main__":
    start_min = "--minimized" in sys.argv or "--tray" in sys.argv
    app = MUApp(start_minimized=start_min)
    app.mainloop()
