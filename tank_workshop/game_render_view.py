"""Real visible client pixels; no shared GPU renderer, injection or scene control."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import ntpath
import sys

from PIL import ImageGrab
import shiboken6
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QImage, QPixmap
from .i18n import trs
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFileDialog,
                               QHBoxLayout, QLabel, QPushButton, QVBoxLayout)


def validate_rect(rect):
    """Return a nonempty screen rectangle (negative monitor origins are valid)."""
    if not isinstance(rect, (tuple, list)) or len(rect) != 4:
        return None
    if any(isinstance(v, bool) or not isinstance(v, int) for v in rect):
        return None
    left, top, right, bottom = rect
    return tuple(rect) if right > left and bottom > top else None


def expected_binary(client_root=''):
    return ntpath.normcase(ntpath.normpath(ntpath.join(str(client_root), 'win64', 'WorldOfTanks.exe')))


def matches_binary(image_path, client_root=''):
    return bool(image_path) and ntpath.normcase(ntpath.normpath(str(image_path))) == expected_binary(client_root)


@dataclass(frozen=True)
class CaptureDescriptor:
    hwnd: int = 0
    rect: tuple | None = None
    status: str = 'no_hwnd'
    message: str = 'Paused: no WoT client window found at a verified path; please start the game manually.'
    scene: str = 'unknown'


def capture_descriptor(hwnd=0, rect=None, *, minimized=False, visible=True,
                       foreground=False, image_path='', client_root=''):
    """Pure status policy, independently testable without a desktop."""
    if not hwnd:
        return CaptureDescriptor()
    if not matches_binary(image_path, client_root):
        return CaptureDescriptor(status='wrong_binary', message='Paused: window process path does not match the specified client.')
    if minimized:
        return CaptureDescriptor(hwnd=hwnd, status='minimized', message='Paused: the game is minimized.')
    if not visible:
        return CaptureDescriptor(hwnd=hwnd, status='hidden', message='Paused: the game window is hidden.')
    rect = validate_rect(rect)
    if rect is None:
        return CaptureDescriptor(hwnd=hwnd, status='invalid_rect', message='Paused: game client area is empty or coordinates are invalid.')
    return CaptureDescriptor(hwnd, rect, 'visible' if foreground else 'possibly_occluded',
        'Live visible pixels: may still be occluded by other windows.' if foreground else
        'Possibly occluded: the game is not in the foreground; this dialog and other windows will enter the screenshot, please move to another monitor or move away.')


class WindowsClientCapture:
    """Only queries window/process metadata and reads desktop visible pixels."""
    def __init__(self, client_root=''):
        self.client_root = client_root
        self.user32 = self.kernel32 = None
        if sys.platform != 'win32':
            return
        self.user32 = ctypes.WinDLL('user32', use_last_error=True)
        self.kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        self.callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        signatures = {
            'EnumWindows': ([self.callback_type, wintypes.LPARAM], wintypes.BOOL),
            'GetWindowThreadProcessId': ([wintypes.HWND, ctypes.POINTER(wintypes.DWORD)], wintypes.DWORD),
            'GetClientRect': ([wintypes.HWND, ctypes.POINTER(wintypes.RECT)], wintypes.BOOL),
            'ClientToScreen': ([wintypes.HWND, ctypes.POINTER(wintypes.POINT)], wintypes.BOOL),
            'IsIconic': ([wintypes.HWND], wintypes.BOOL),
            'IsWindowVisible': ([wintypes.HWND], wintypes.BOOL),
            'GetForegroundWindow': ([], wintypes.HWND),
            'SetForegroundWindow': ([wintypes.HWND], wintypes.BOOL),
            'ShowWindow': ([wintypes.HWND, ctypes.c_int], wintypes.BOOL),
        }
        for name, (args, result) in signatures.items():
            fn = getattr(self.user32, name)
            fn.argtypes, fn.restype = args, result
        self.kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self.kernel32.OpenProcess.restype = wintypes.HANDLE
        self.kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        self.kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        self.kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        self.kernel32.CloseHandle.restype = wintypes.BOOL

    def _image_path(self, hwnd):
        pid = wintypes.DWORD()
        self.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        handle = self.kernel32.OpenProcess(0x1000, False, pid.value)
        if not handle:
            return ''
        try:
            size = wintypes.DWORD(32768)
            text = ctypes.create_unicode_buffer(size.value)
            return text.value if self.kernel32.QueryFullProcessImageNameW(handle, 0, text, ctypes.byref(size)) else ''
        finally:
            self.kernel32.CloseHandle(handle)

    def describe(self):
        if self.user32 is None:
            return CaptureDescriptor(status='unsupported', message='Paused: live game window capture only supports Windows.')
        candidates = []
        @self.callback_type
        def visit(hwnd, _):
            path = self._image_path(hwnd)
            if matches_binary(path, self.client_root):
                box = wintypes.RECT()
                rect = None
                if self.user32.GetClientRect(hwnd, ctypes.byref(box)):
                    a, b = wintypes.POINT(box.left, box.top), wintypes.POINT(box.right, box.bottom)
                    if self.user32.ClientToScreen(hwnd, ctypes.byref(a)) and self.user32.ClientToScreen(hwnd, ctypes.byref(b)):
                        rect = (a.x, a.y, b.x, b.y)
                candidates.append(capture_descriptor(int(hwnd), rect,
                    minimized=bool(self.user32.IsIconic(hwnd)),
                    visible=bool(self.user32.IsWindowVisible(hwnd)),
                    foreground=self.user32.GetForegroundWindow() == hwnd,
                    image_path=path, client_root=self.client_root))
            return True
        self.user32.EnumWindows(visit, 0)
        # Prefer the visible main client over hidden helper windows of the same process.
        return min(candidates, key=lambda d: {'visible': 0, 'possibly_occluded': 1, 'minimized': 2}.get(d.status, 3)) if candidates else CaptureDescriptor()

    def capture(self, descriptor):
        if descriptor.status not in ('visible', 'possibly_occluded') or not validate_rect(descriptor.rect):
            return None
        return ImageGrab.grab(bbox=descriptor.rect, all_screens=True)

    def foreground(self, hwnd):
        if self.user32 and hwnd:
            if self.user32.IsIconic(hwnd):
                self.user32.ShowWindow(hwnd, 9)
            return bool(self.user32.SetForegroundWindow(hwnd))
        return False


class GameRenderDialog(QDialog):
    def __init__(self, parent=None, client_root='', mode='hangar'):
        super().__init__(parent)
        self.setWindowTitle(trs('游戏原生画面对照（实时窗口捕获）'))
        self.resize(980, 700)
        self.backend = WindowsClientCapture(client_root)
        self.last_frame = None
        self.descriptor = CaptureDescriptor()
        layout = QVBoxLayout(self)
        note = QLabel(trs('游戏原生画面对照（实时窗口捕获）\n必须先在游戏内导出、安装并选择测试车辆。本地预览与游戏画面是不同路径；本地场景修改不会直接改变游戏。\n这仅捕获实际 WoT HWND 客户区在桌面可见的像素；不是 GPU 共享，也不是进程内渲染器。\n遮挡警告：本对话框也会遮挡游戏并进入截图；请移到另一个显示器或移开。它不会自动启动游戏、切换账号或切换场景。'))
        note.setWordWrap(True)
        layout.addWidget(note)
        row = QHBoxLayout()
        self.mode_combo = QComboBox()
        self.mode_combo.addItem(trs('期望场景：车库 (hangar)'), trs('车库'))
        self.mode_combo.addItem(trs('期望场景：战斗 (battle)'), trs('战斗'))
        self.mode_combo.setCurrentIndex(1 if mode == 'battle' else 0)
        row.addWidget(self.mode_combo)
        self.scene_label = QLabel(trs('真实场景：未知（未读取到可靠的新场景日志）'))
        row.addWidget(self.scene_label)
        layout.addLayout(row)
        self.status_label = QLabel(trs('已暂停：等待窗口识别。'))
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)
        self.frame_label = QLabel(trs('尚无实时画面'))
        self.frame_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.frame_label.setMinimumSize(240, 160)
        layout.addWidget(self.frame_label, 1)
        buttons = QHBoxLayout()
        refresh = QPushButton(trs('刷新'))
        refresh.clicked.connect(self.refresh)
        buttons.addWidget(refresh)
        front = QPushButton(trs('置前游戏'))
        front.clicked.connect(self.foreground_game)
        buttons.addWidget(front)
        self.pause_box = QCheckBox(trs('暂停捕获'))
        self.pause_box.toggled.connect(self._pause_changed)
        buttons.addWidget(self.pause_box)
        save = QPushButton(trs('保存当前捕获 PNG…'))
        save.clicked.connect(self.save_png)
        buttons.addWidget(save)
        layout.addLayout(buttons)
        self.timer = QTimer(self)
        self.timer.setInterval(200)
        self.timer.timeout.connect(self.refresh)
        # Receiver is independent of this dialog's Python wrapper during destruction.
        self.destroyed.connect(self.timer.stop)

    def _pause_changed(self, paused):
        if paused:
            self.timer.stop()
            self.status_label.setText(trs('已暂停：用户暂停；显示画面为上次捕获。'))
        elif self.isVisible():
            self.timer.start()

    def refresh(self):
        if not shiboken6.isValid(self):
            return
        if self.pause_box.isChecked():
            self.status_label.setText(trs('已暂停：用户暂停；显示画面为上次捕获。'))
            return
        try:
            self.descriptor = self.backend.describe()
            self.status_label.setText(self.descriptor.message)
            frame = self.backend.capture(self.descriptor)
            if frame is None:
                self.last_frame = None
                self.frame_label.clear()
                self.frame_label.setText(self.descriptor.message)
                return
            self.last_frame = frame.copy()
            self._display_frame()
        except Exception as exc:
            self.last_frame = None
            self.frame_label.setText(trs('捕获已暂停'))
            self.status_label.setText(f'Paused: window capture failed: {exc}')

    def _display_frame(self):
        if self.last_frame is None:
            return
        image = self.last_frame.convert('RGB')
        data = image.tobytes('raw', 'RGB')
        qimage = QImage(data, image.width, image.height, image.width * 3, QImage.Format.Format_RGB888).copy()
        self.frame_label.setPixmap(QPixmap.fromImage(qimage).scaled(
            self.frame_label.size(), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))

    def foreground_game(self):
        self.descriptor = self.backend.describe()
        ok = self.backend.foreground(self.descriptor.hwnd)
        self.status_label.setText('Foreground game requested; please move away occluding windows.' if ok else 'Foreground failed: please manually select the game window.')

    def save_png(self):
        if self.last_frame is None:
            self.status_label.setText(trs('已暂停：尚无可保存的捕获画面。'))
            return
        path, _ = QFileDialog.getSaveFileName(self, trs('保存当前捕获 PNG'), 'wot_client_capture.png', 'PNG (*.png)')
        if path:
            try:
                self.last_frame.save(path, format='PNG')
                self.status_label.setText(trs('已保存上次捕获的可见像素 PNG。'))
            except OSError as exc:
                self.status_label.setText(f'Save failed: {exc}')

    def showEvent(self, event):
        super().showEvent(event)
        if not self.pause_box.isChecked():
            self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, 'last_frame'):
            self._display_frame()

    def done(self, result):
        self.timer.stop()
        super().done(result)

    def accept(self):
        self.timer.stop()
        super().accept()

    def reject(self):
        self.timer.stop()
        super().reject()

    def closeEvent(self, event):
        self.timer.stop()
        super().closeEvent(event)
