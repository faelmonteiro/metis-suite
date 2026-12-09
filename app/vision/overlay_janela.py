"""Posição da janela do Metis Screen: monitor ativo, Hyprland, animações e arrastar."""

import logging
import json
import os
import subprocess
from typing import Optional
from PyQt6.QtCore import Qt, QRect, QPropertyAnimation, QEasingCurve, QTimer
from PyQt6.QtGui import QGuiApplication, QCursor

logger = logging.getLogger(__name__)


class _JanelaMixin:
    """Parte da ScreenAIOverlay (ver o módulo principal)."""

    def resizeEvent(self, event):
        super().resizeEvent(event)
        QTimer.singleShot(15, self.update_preview_image)

    def get_hyprland_address(self) -> Optional[str]:
        """Obtém o endereço da janela atual no Hyprland."""
        if not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
            return None
        if getattr(self, "_cached_hypr_addr", None):
            return self._cached_hypr_addr
        try:
            my_pid = os.getpid()
            r = subprocess.run(["hyprctl", "clients", "-j"], stdout=subprocess.PIPE, text=True, timeout=0.6)
            if r.returncode == 0 and r.stdout.strip():
                clients = json.loads(r.stdout)
                for c in clients:
                    if c.get("pid") == my_pid:
                        self._cached_hypr_addr = c.get("address")
                        return self._cached_hypr_addr
                for c in clients:
                    title = (c.get("title") or "").lower()
                    initial_title = (c.get("initialTitle") or "").lower()
                    cls = (c.get("class") or "").lower()
                    initial_cls = (c.get("initialClass") or "").lower()
                    if any(x in title or x in initial_title or x in cls or x in initial_cls for x in ["metis", "screenai"]):
                        self._cached_hypr_addr = c.get("address")
                        return self._cached_hypr_addr
        except Exception as _silent_e:
            logger.debug("Exceção silenciosa tratada: %s", _silent_e, exc_info=True)
        return None

    def get_active_monitor_workarea(self) -> tuple[int, int, int, int]:
        """Calcula com precisão a área útil do monitor ativo no Hyprland ou via Qt nativo."""
        if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
            try:
                r = subprocess.run(["hyprctl", "monitors", "-j"], stdout=subprocess.PIPE, text=True, timeout=0.5)
                if r.returncode == 0 and r.stdout.strip():
                    monitors = json.loads(r.stdout)
                    focused_mon = next((m for m in monitors if m.get("focused")), monitors[0])
                    mx = int(focused_mon.get("x", 0))
                    my = int(focused_mon.get("y", 0))
                    mw = int(focused_mon.get("width", 1920))
                    mh = int(focused_mon.get("height", 1080))
                    scale = float(focused_mon.get("scale", 1.0))
                    
                    if scale > 0 and scale != 1.0:
                        mw = int(mw / scale)
                        mh = int(mh / scale)

                    reserved = focused_mon.get("reserved", [0, 0, 0, 0])
                    r_left = int(reserved[0] / scale if scale > 0 else reserved[0])
                    r_top = int(reserved[1] / scale if scale > 0 else reserved[1])
                    r_right = int(reserved[2] / scale if scale > 0 else reserved[2])
                    r_bottom = int(reserved[3] / scale if scale > 0 else reserved[3])

                    work_x = mx + r_left
                    work_y = my + r_top
                    work_w = mw - r_left - r_right
                    work_h = mh - r_top - r_bottom
                    return work_x, work_y, work_w, work_h
            except Exception as _silent_e:
                logger.debug("Exceção silenciosa tratada: %s", _silent_e, exc_info=True)

        # Fallback nativo universal cross-desktop (GNOME, KDE, XFCE, Cinnamon, X11, Wayland)
        try:
            cursor_pos = QCursor.pos()
            screen = QGuiApplication.screenAt(cursor_pos) or QGuiApplication.primaryScreen()
            if screen:
                geo = screen.availableGeometry()
                return geo.x(), geo.y(), geo.width(), geo.height()
        except Exception as _silent_e:
            logger.debug("Exceção silenciosa tratada: %s", _silent_e, exc_info=True)

        return 0, 0, 1920, 1080

    def showEvent(self, event):
        super().showEvent(event)
        if not self.chat_history:
            QTimer.singleShot(40, self.center_on_screen)

    def center_on_screen(self):
        work_x, work_y, work_w, work_h = self.get_active_monitor_workarea()
        w = min(640, work_w - 48)
        h = min(400, work_h - 48)
        self.setFixedSize(w, h)

        actual_w = max(w, self.frameGeometry().width(), self.width())
        actual_h = max(h, self.frameGeometry().height(), self.height())
        x = work_x + (work_w - actual_w) // 2
        y = work_y + max((work_h - actual_h) // 3, 20)
        self.setGeometry(x, y, actual_w, actual_h)

        addr = self.get_hyprland_address()
        if addr:
            batch = f"dispatch moveoutofgroup address:{addr} ; dispatch setfloating address:{addr} ; dispatch resizewindowpixel exact {actual_w} {actual_h},address:{addr} ; dispatch movewindowpixel exact {x} {y},address:{addr}"
            self._hyprctl_batch(batch)

    def _hyprctl_batch(self, batch: str) -> None:
        """Roda um lote de dispatch do Hyprland sem travar a thread da GUI.

        IPC travado (compositor instável, sem Hyprland) deixava o `run` sem
        timeout bloquear a interface inteira. Um dispatch perdido é
        insignificante perto de uma GUI congelada.
        """
        try:
            subprocess.run(
                ["hyprctl", "--batch", batch],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=0.5,
            )
        except subprocess.TimeoutExpired:
            logger.warning("hyprctl --batch expirou; dispatch ignorado")
        except OSError:
            logger.debug("hyprctl indisponível", exc_info=True)

    def animate_to_bottom_right(self):
        """Desloca e expande a janela suavemente para o canto inferior direito sem cortar bordas."""
        work_x, work_y, work_w, work_h = self.get_active_monitor_workarea()
        margin_x = 24
        margin_y = 24

        target_w = min(780, work_w - (margin_x * 2))
        target_h = min(540, work_h - (margin_y * 2))

        self.setFixedSize(target_w, target_h)

        # Garante que o cálculo use exatamente a largura e altura reais no compositor
        actual_w = max(target_w, self.frameGeometry().width(), self.width())
        actual_h = max(target_h, self.frameGeometry().height(), self.height())

        target_x = max(work_x + margin_x, work_x + work_w - actual_w - margin_x)
        target_y = max(work_y + margin_y, work_y + work_h - actual_h - margin_y)

        self.setGeometry(target_x, target_y, actual_w, actual_h)

        addr = self.get_hyprland_address()
        if addr:
            batch = f"dispatch moveoutofgroup address:{addr} ; dispatch setfloating address:{addr} ; dispatch resizewindowpixel exact {actual_w} {actual_h},address:{addr} ; dispatch movewindowpixel exact {target_x} {target_y},address:{addr}"
            self._hyprctl_batch(batch)
        else:
            self.anim = QPropertyAnimation(self, b"geometry")
            self.anim.setDuration(240)
            self.anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            self.anim.setStartValue(self.geometry())
            self.anim.setEndValue(QRect(target_x, target_y, actual_w, actual_h))
            self.anim.start()

    def animate_to_center(self):
        """Retorna suavemente para a posição compacta central."""
        self.center_on_screen()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.drag_position = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event):
        if event.buttons() == Qt.MouseButton.LeftButton and not self.drag_position.isNull():
            self.move(event.globalPosition().toPoint() - self.drag_position)
            event.accept()
