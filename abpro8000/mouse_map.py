"""Interactive Cairo mouse-diagram widget for the Amazon Basics Pro 8000 (ABKY-M610)."""

from __future__ import annotations

import math
from typing import Callable

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gtk

from .protocol import ButtonMap

CANVAS_W = 580.0
CANVAS_H = 440.0
PILL_W = 136.0
PILL_H = 26.0

# Layout: (slot, anchor_x, anchor_y, label_x, label_y, align_right, hit_radius)
# Left side (align_right=True) reflects the ABKY-M610 top view:
#   Forward (S7) -> Side thumb scroll wheel perched above & between S7/S8
#   (S15 up / S11 click / S16 down) -> Backward (S8).
HOTSPOTS: list[tuple[int, float, float, float, float, bool, float]] = [
    # Primary top buttons
    (1, 240, 126, 148, 76, True, 22),     # Left click
    (2, 340, 126, 432, 76, False, 22),    # Right click
    # Center top scroll wheel (up / middle-click / down) + DPI button
    (17, 290, 90, 432, 134, False, 15),   # Scroll wheel up
    (3, 290, 124, 432, 178, False, 15),   # Middle click (top wheel press)
    (18, 290, 158, 432, 222, False, 15),  # Scroll wheel down
    (4, 290, 206, 432, 274, False, 16),   # DPI / top button below wheel
    # Left thumb area: Forward (S7), thumb wheel (S15/S11/S16) between S7 & S8, Backward (S8)
    (7, 198, 202, 148, 142, True, 15),    # Side forward (front/upper)
    (15, 200, 232, 148, 192, True, 13),   # Side wheel up (above, between S7 & S8)
    (11, 200, 248, 148, 240, True, 13),   # Side wheel click (center of thumb wheel)
    (16, 200, 264, 148, 288, True, 13),   # Side wheel down
    (8, 200, 296, 148, 342, True, 15),    # Side backward (rear/lower)
]


def _rounded_rect(cr, x: float, y: float, w: float, h: float, r: float) -> None:
    r = min(r, w / 2.0, h / 2.0)
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


def _luminance(r: float, g: float, b: float) -> float:
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _safe_accent(rgb: tuple[int, int, int], dark_bg: bool) -> tuple[float, float, float]:
    """Ensure accent color has readable contrast against either light or dark themes."""
    r, g, b = rgb[0] / 255.0, rgb[1] / 255.0, rgb[2] / 255.0
    lum = _luminance(r, g, b)
    if dark_bg and lum < 0.22:
        # Very dark/off LED -> readable teal-green fallback
        return (0.18, 0.78, 0.56)
    if not dark_bg and lum > 0.78:
        # Very bright/white LED (like #f6f5f4) -> readable deep teal fallback
        return (0.06, 0.48, 0.42)
    return (r, g, b)


class MouseMapWidget(Gtk.DrawingArea):
    """Clickable ergonomic ABKY-M610 mouse illustration with theme-aware colors."""

    def __init__(
        self,
        button_map: ButtonMap,
        on_select_slot: Callable[[int], None] | None = None,
    ) -> None:
        super().__init__()
        self._bmap = button_map
        self._on_select = on_select_slot
        self._selected_slot = 1
        self._hover_slot: int | None = None
        self._raw_accent_rgb = (0, 200, 140)

        self.set_size_request(520, 400)
        self.set_hexpand(True)
        self.set_vexpand(True)
        self.add_events(
            Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.POINTER_MOTION_MASK
            | Gdk.EventMask.LEAVE_NOTIFY_MASK
        )
        self.connect("draw", self._on_draw)
        self.connect("button-press-event", self._on_click)
        self.connect("motion-notify-event", self._on_motion)
        self.connect("leave-notify-event", self._on_leave)

    def set_button_map(self, bmap: ButtonMap) -> None:
        self._bmap = bmap
        self.queue_draw()

    def set_selected_slot(self, slot: int) -> None:
        self._selected_slot = slot
        self.queue_draw()

    def set_accent_rgb(self, rgb: tuple[int, int, int]) -> None:
        self._raw_accent_rgb = (int(rgb[0]), int(rgb[1]), int(rgb[2]))
        self.queue_draw()

    def _is_dark_theme(self) -> bool:
        try:
            ctx = self.get_style_context()
            bg = ctx.get_background_color(Gtk.StateFlags.NORMAL)
            return _luminance(bg.red, bg.green, bg.blue) < 0.5
        except Exception:
            return True

    def _transform(self) -> tuple[float, float, float]:
        alloc = self.get_allocation()
        scale = min(alloc.width / CANVAS_W, alloc.height / CANVAS_H)
        scale = max(0.5, scale)
        ox = (alloc.width - CANVAS_W * scale) / 2.0
        oy = (alloc.height - CANVAS_H * scale) / 2.0
        return scale, ox, oy

    def _to_canvas(self, ex: float, ey: float) -> tuple[float, float]:
        scale, ox, oy = self._transform()
        return (ex - ox) / scale, (ey - oy) / scale

    def _hit_test(self, cx: float, cy: float) -> int | None:
        # 1. Button anchor circles
        for slot, ax, ay, _lx, _ly, _ar, rad in HOTSPOTS:
            if math.hypot(cx - ax, cy - ay) <= rad:
                return slot
        # 2. Label callout pills
        for slot, _ax, _ay, lx, ly, align_right, _rad in HOTSPOTS:
            x0 = (lx - PILL_W) if align_right else lx
            x1 = lx if align_right else (lx + PILL_W)
            if x0 <= cx <= x1 and (ly - PILL_H / 2.0 - 2) <= cy <= (ly + PILL_H / 2.0 + 2):
                return slot
        return None

    def _on_motion(self, _widget, event: Gdk.EventMotion) -> bool:
        cx, cy = self._to_canvas(event.x, event.y)
        hit = self._hit_test(cx, cy)
        if hit != self._hover_slot:
            self._hover_slot = hit
            win = self.get_window()
            if win:
                cursor = (
                    Gdk.Cursor.new_from_name(self.get_display(), "pointer")
                    if hit is not None
                    else None
                )
                win.set_cursor(cursor)
            self.queue_draw()
        return False

    def _on_leave(self, _widget, _event) -> bool:
        if self._hover_slot is not None:
            self._hover_slot = None
            win = self.get_window()
            if win:
                win.set_cursor(None)
            self.queue_draw()
        return False

    def _on_click(self, _widget, event: Gdk.EventButton) -> bool:
        if event.button != 1:
            return False
        cx, cy = self._to_canvas(event.x, event.y)
        hit = self._hit_test(cx, cy)
        if hit is not None:
            self._selected_slot = hit
            self.queue_draw()
            if self._on_select:
                self._on_select(hit)
            return True
        return False

    def _trace_body_path(self, cr, dx: float = 0.0, dy: float = 0.0) -> None:
        """Contoured right-handed ergonomic shell with subtle thumb-rest wing."""
        cr.move_to(290 + dx, 48 + dy)
        cr.curve_to(352 + dx, 48 + dy, 382 + dx, 102 + dy, 386 + dx, 184 + dy)
        cr.curve_to(390 + dx, 272 + dy, 378 + dx, 368 + dy, 314 + dx, 386 + dy)
        cr.curve_to(266 + dx, 398 + dy, 214 + dx, 386 + dy, 194 + dx, 344 + dy)
        # Thumb-rest flare on the left side
        cr.curve_to(172 + dx, 316 + dy, 168 + dx, 266 + dy, 174 + dx, 216 + dy)
        cr.curve_to(180 + dx, 164 + dy, 194 + dx, 134 + dy, 206 + dx, 108 + dy)
        cr.curve_to(220 + dx, 66 + dy, 248 + dx, 48 + dy, 290 + dx, 48 + dy)
        cr.close_path()

    def _draw_mouse_body(self, cr, accent: tuple[float, float, float], dark_bg: bool) -> None:
        ar, ag, ab = accent

        # Ground shadow
        cr.save()
        self._trace_body_path(cr, dx=3, dy=9)
        cr.set_source_rgba(0, 0, 0, 0.28 if dark_bg else 0.16)
        cr.fill()
        cr.restore()

        # Sculpted mouse shell gradient (always dark matte charcoal like hardware)
        grad = cairo.LinearGradient(195, 55, 385, 385)
        grad.add_color_stop_rgb(0.0, 0.25, 0.28, 0.32)
        grad.add_color_stop_rgb(0.45, 0.16, 0.18, 0.22)
        grad.add_color_stop_rgb(1.0, 0.11, 0.12, 0.15)
        self._trace_body_path(cr)
        cr.set_source(grad)
        cr.fill_preserve()
        cr.set_source_rgb(0.38, 0.42, 0.48)
        cr.set_line_width(2.0)
        cr.stroke()

        # Left thumb-grip contour recess
        cr.save()
        cr.move_to(208, 152)
        cr.curve_to(186, 194, 182, 272, 206, 336)
        cr.set_source_rgba(0.06, 0.07, 0.09, 0.55)
        cr.set_line_width(3.0)
        cr.stroke()
        cr.restore()

        # Primary button center divider (Left / Right click plates)
        cr.set_source_rgb(0.07, 0.08, 0.10)
        cr.set_line_width(2.2)
        cr.move_to(290, 49)
        cr.line_to(290, 232)
        cr.stroke()

        # Curved top plate / palm-rest seam
        cr.move_to(206, 182)
        cr.curve_to(240, 238, 340, 238, 383, 182)
        cr.stroke()

        # Center top scroll wheel recess
        _rounded_rect(cr, 274, 76, 32, 92, 12)
        cr.set_source_rgb(0.07, 0.08, 0.10)
        cr.fill_preserve()
        cr.set_source_rgb(0.42, 0.47, 0.54)
        cr.set_line_width(1.2)
        cr.stroke()

        # Rubber top wheel body with fine ridges
        _rounded_rect(cr, 278, 82, 24, 80, 9)
        cr.set_source_rgb(0.20, 0.22, 0.26)
        cr.fill()
        cr.set_source_rgb(0.38, 0.42, 0.49)
        cr.set_line_width(1.5)
        for ry in range(92, 154, 8):
            cr.move_to(281, ry)
            cr.line_to(299, ry)
            cr.stroke()

        # DPI button below top wheel
        _rounded_rect(cr, 280, 190, 20, 32, 6)
        cr.set_source_rgb(0.26, 0.29, 0.35)
        cr.fill_preserve()
        cr.set_source_rgb(0.50, 0.55, 0.62)
        cr.set_line_width(1.2)
        cr.stroke()

        # Forward side button (S7) — upper/front along left edge
        _rounded_rect(cr, 190, 186, 14, 30, 4)
        cr.set_source_rgb(0.29, 0.32, 0.38)
        cr.fill_preserve()
        cr.set_source_rgb(0.56, 0.61, 0.68)
        cr.set_line_width(1.1)
        cr.stroke()

        # Backward side button (S8) — lower/rear along left edge
        _rounded_rect(cr, 193, 282, 14, 30, 4)
        cr.set_source_rgb(0.29, 0.32, 0.38)
        cr.fill_preserve()
        cr.set_source_rgb(0.56, 0.61, 0.68)
        cr.set_line_width(1.1)
        cr.stroke()

        # Side thumb scroll wheel — perched on TOP edge, BETWEEN Forward (S7) & Backward (S8)
        _rounded_rect(cr, 188, 224, 24, 50, 8)
        cr.set_source_rgb(0.10, 0.11, 0.14)
        cr.fill_preserve()
        cr.set_source_rgba(ar, ag, ab, 0.85)
        cr.set_line_width(1.6)
        cr.stroke()

        # Horizontal ridges showing top-view metallic thumb wheel between S7 & S8
        cr.set_source_rgb(0.52, 0.56, 0.63)
        cr.set_line_width(1.5)
        for ry in range(232, 268, 7):
            cr.move_to(192, ry)
            cr.line_to(208, ry)
            cr.stroke()

        # Subtle RGB strip arc along rear palm rest (using raw LED color for realism)
        rr, rg, rb = (
            self._raw_accent_rgb[0] / 255.0,
            self._raw_accent_rgb[1] / 255.0,
            self._raw_accent_rgb[2] / 255.0,
        )
        cr.set_source_rgba(rr, rg, rb, 0.90)
        cr.set_line_width(4.0)
        cr.move_to(236, 366)
        cr.curve_to(266, 384, 314, 384, 344, 364)
        cr.stroke()

        # Model badge on palm rest
        cr.select_font_face("Sans", 0, 0)
        cr.set_font_size(9.0)
        cr.set_source_rgba(0.72, 0.77, 0.84, 0.58)
        badge = "PRO 8000"
        ext = cr.text_extents(badge)
        cr.move_to(290 - ext.width / 2.0 - ext.x_bearing, 314)
        cr.show_text(badge)

    def _on_draw(self, _widget, cr) -> bool:
        dark_bg = self._is_dark_theme()
        accent = _safe_accent(self._raw_accent_rgb, dark_bg)
        ar, ag, ab = accent

        # Theme-matched callout pill palette
        if dark_bg:
            pill_bg = (0.14, 0.16, 0.20, 0.94)
            pill_border = (0.36, 0.41, 0.49)
            pill_hov_bg = (0.24, 0.28, 0.34, 0.96)
            pill_text = (0.88, 0.91, 0.95)
            pill_text_hi = (0.98, 0.99, 1.0)
            line_idle = (0.56, 0.62, 0.70, 0.70)
        else:
            pill_bg = (0.96, 0.97, 0.98, 0.96)
            pill_border = (0.68, 0.73, 0.79)
            pill_hov_bg = (0.89, 0.92, 0.95, 0.98)
            pill_text = (0.15, 0.18, 0.22)
            pill_text_hi = (0.05, 0.07, 0.10)
            line_idle = (0.38, 0.44, 0.52, 0.72)

        scale, ox, oy = self._transform()
        cr.save()
        cr.translate(ox, oy)
        cr.scale(scale, scale)

        self._draw_mouse_body(cr, accent, dark_bg)
        cr.select_font_face("Sans", 0, 1)

        for slot, ax, ay, lx, ly, align_right, _rad in HOTSPOTS:
            is_sel = slot == self._selected_slot
            is_hov = slot == self._hover_slot
            binding = self._bmap.get(slot)

            # Leader line
            if is_sel:
                cr.set_source_rgba(ar, ag, ab, 1.0)
                cr.set_line_width(2.1)
            elif is_hov:
                cr.set_source_rgba(*pill_text_hi, 0.90)
                cr.set_line_width(1.6)
            else:
                cr.set_source_rgba(*line_idle)
                cr.set_line_width(1.15)

            cr.move_to(ax, ay)
            elbow_x = (lx + 18) if align_right else (lx - 18)
            cr.line_to(elbow_x, ly)
            cr.line_to(lx, ly)
            cr.stroke()

            # Anchor dot on the physical button
            cr.arc(ax, ay, 5.5 if (is_sel or is_hov) else 3.8, 0, 2 * math.pi)
            if is_sel:
                cr.set_source_rgb(ar, ag, ab)
            elif is_hov:
                cr.set_source_rgb(*pill_text_hi)
            else:
                cr.set_source_rgb(0.80, 0.85, 0.91)
            cr.fill_preserve()
            cr.set_source_rgb(0.08, 0.09, 0.11)
            cr.set_line_width(1.2)
            cr.stroke()

            # Callout pill
            px = (lx - PILL_W) if align_right else lx
            py = ly - PILL_H / 2.0
            _rounded_rect(cr, px, py, PILL_W, PILL_H, 6.0)
            if is_sel:
                sel_bg = (
                    (ar * 0.25, ag * 0.25, ab * 0.25, 0.96)
                    if dark_bg
                    else (ar * 0.15 + 0.85, ag * 0.15 + 0.85, ab * 0.15 + 0.85, 0.98)
                )
                cr.set_source_rgba(*sel_bg)
                cr.fill_preserve()
                cr.set_source_rgb(ar, ag, ab)
                cr.set_line_width(1.9)
                cr.stroke()
            elif is_hov:
                cr.set_source_rgba(*pill_hov_bg)
                cr.fill_preserve()
                cr.set_source_rgb(*pill_text_hi)
                cr.set_line_width(1.4)
                cr.stroke()
            else:
                cr.set_source_rgba(*pill_bg)
                cr.fill_preserve()
                cr.set_source_rgb(*pill_border)
                cr.set_line_width(1.0)
                cr.stroke()

            cr.set_font_size(9.5)
            text = f"{slot}: {binding.name}"
            if len(text) > 19:
                text = text[:18] + "…"
            ext = cr.text_extents(text)
            cr.set_source_rgb(*(pill_text_hi if (is_sel or is_hov) else pill_text))
            cr.move_to(px + (PILL_W - ext.width) / 2.0 - ext.x_bearing, py + 16.8)
            cr.show_text(text)

        cr.restore()
        return False
