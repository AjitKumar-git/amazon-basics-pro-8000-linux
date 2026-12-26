"""Native GTK3 desktop companion GUI for the Amazon Basics Pro 8000 DPI Mouse."""

from __future__ import annotations

import sys
import threading

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk

from . import __version__
from .device import MouseSession
from .hidraw import HidrawError, find_mouse_node, scan_alternative_connections
from .mouse_map import HOTSPOTS, MouseMapWidget
from .profiles import list_profiles, load_profile, save_profile
from .protocol import (
    ABPRO_DPI_MAX,
    ABPRO_DPI_MIN,
    ABPRO_FACTORY_DPI_REPORT,
    ACTION_BY_NAME,
    BUTTON_NAMES,
    DEBOUNCE_CHOICES,
    DPI_INDICATOR_EFFECTS,
    LIGHT_MODES,
    LIFT_OFF_DISTANCES,
    POLL_RATES,
    READ_ONLY_SLOTS,
    RID_BUTTONS,
    RID_DPI,
    RID_LIGHT,
    RID_POLL,
    RID_PROFILE_SET,
    RID_VERSION,
    ButtonMap,
    DpiSettings,
    LightingSettings,
    PollingRate,
    ProtocolError,
)


def _rgba_to_rgb(rgba: Gdk.RGBA) -> tuple[int, int, int]:
    return (
        max(0, min(255, int(round(rgba.red * 255)))),
        max(0, min(255, int(round(rgba.green * 255)))),
        max(0, min(255, int(round(rgba.blue * 255)))),
    )


def _rgb_to_rgba(rgb: tuple[int, int, int]) -> Gdk.RGBA:
    rgba = Gdk.RGBA()
    rgba.red = rgb[0] / 255.0
    rgba.green = rgb[1] / 255.0
    rgba.blue = rgb[2] / 255.0
    rgba.alpha = 1.0
    return rgba


class CompanionWindow(Gtk.ApplicationWindow):
    def __init__(self, app: Gtk.Application) -> None:
        super().__init__(application=app, title="Amazon Basics Pro 8000 Companion")
        self.set_default_size(780, 600)
        self.set_border_width(0)

        self._dpi = DpiSettings()
        self._light = LightingSettings()
        self._poll = PollingRate()
        self._buttons = ButtonMap()
        self._model_id: int | None = None
        self._dpi_writable = False
        self._busy = False
        self._synced = False
        self._connected_path: str | None = None
        self._device_override: str | None = None
        self._orig_dpi_bytes: bytes | None = None
        self._orig_light_bytes: bytes | None = None
        self._orig_poll_hz: int | None = None
        self._orig_btn_bytes: bytes | None = None

        header = Gtk.HeaderBar()
        header.set_show_close_button(True)
        header.props.title = "Amazon Basics Pro 8000"
        header.props.subtitle = f"Linux Companion v{__version__}"
        self.set_titlebar(header)

        btn_refresh = Gtk.Button.new_from_icon_name("view-refresh-symbolic", Gtk.IconSize.BUTTON)
        btn_refresh.set_tooltip_text("Read current settings from mouse")
        btn_refresh.connect("clicked", lambda *_: self.refresh_async())
        header.pack_start(btn_refresh)

        self.btn_apply = Gtk.Button(label="Apply Changes")
        self.btn_apply.get_style_context().add_class("suggested-action")
        self.btn_apply.connect("clicked", lambda *_: self.apply_async())
        header.pack_end(self.btn_apply)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add(root)

        # Status banner
        self.status_bar = Gtk.InfoBar()
        self.status_bar.set_message_type(Gtk.MessageType.INFO)
        self.status_label = Gtk.Label(label="Click Refresh to read device state safely.")
        self.status_label.set_xalign(0)
        self.status_label.set_line_wrap(True)
        self.status_bar.get_content_area().add(self.status_label)
        root.pack_start(self.status_bar, False, False, 0)

        notebook = Gtk.Notebook()
        notebook.set_margin_start(12)
        notebook.set_margin_end(12)
        notebook.set_margin_top(12)
        notebook.set_margin_bottom(12)
        root.pack_start(notebook, True, True, 0)

        notebook.append_page(self._build_overview_tab(), Gtk.Label(label="Overview"))
        notebook.append_page(self._build_dpi_tab(), Gtk.Label(label="DPI & Sensor"))
        notebook.append_page(self._build_light_tab(), Gtk.Label(label="Lighting & Power"))
        notebook.append_page(self._build_buttons_tab(), Gtk.Label(label="Buttons"))
        notebook.append_page(self._build_diag_tab(), Gtk.Label(label="Diagnostics"))

        self.show_all()
        GLib.idle_add(self.refresh_async)
        GLib.timeout_add_seconds(3, self._auto_poll_tick)

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.btn_apply.set_sensitive(not busy)

    def _auto_poll_tick(self) -> bool:
        """Auto-detect receiver hot-plug, clear stale overrides, and auto-sync."""
        if self._busy:
            return True
        if self._device_override is not None:
            try:
                find_mouse_node(self._device_override)
            except HidrawError:
                # Stale manual override (e.g. USB-C unplugged, switched to 2.4 GHz dongle).
                self._device_override = None
        try:
            node = find_mouse_node(self._device_override)
        except HidrawError:
            if self._connected_path is not None or self._synced:
                self._connected_path = None
                self._synced = False
                self.lbl_device.set_text("Disconnected")
                self.lbl_mode.set_text("—")
                self._set_status(
                    "Waiting for mouse receiver (1d57:fa60 / fa61)… Will auto-fetch on connect.",
                    Gtk.MessageType.INFO,
                )
            return True
        if not self._synced or self._connected_path != node.path:
            self.refresh_async()
        return True

    def _set_status(self, message: str, msg_type: Gtk.MessageType = Gtk.MessageType.INFO) -> None:
        self.status_bar.set_message_type(msg_type)
        self.status_label.set_text(message)

    def _build_overview_tab(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_border_width(16)

        grid = Gtk.Grid(column_spacing=18, row_spacing=10)
        self.lbl_device = Gtk.Label(label="—", xalign=0)
        self.lbl_mode = Gtk.Label(label="—", xalign=0)
        self.lbl_fw = Gtk.Label(label="—", xalign=0)
        self.lbl_battery = Gtk.Label(label="Waiting for heartbeat…", xalign=0)
        self.prog_battery = Gtk.ProgressBar()
        self.prog_battery.set_show_text(True)
        self.prog_battery.set_text("—")

        rows = [
            ("Device Node", self.lbl_device),
            ("Connection Mode", self.lbl_mode),
            ("Model / FW Byte", self.lbl_fw),
            ("Battery Status", self.lbl_battery),
            ("Battery Level", self.prog_battery),
        ]
        for i, (title, widget) in enumerate(rows):
            lbl = Gtk.Label(xalign=0)
            lbl.set_markup(f"<b>{title}</b>")
            grid.attach(lbl, 0, i, 1, 1)
            grid.attach(widget, 1, i, 1, 1)

        box.pack_start(grid, False, False, 0)

        sep = Gtk.Separator()
        box.pack_start(sep, False, False, 6)

        pbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        plbl = Gtk.Label(xalign=0)
        plbl.set_markup("<b>Polling Rate</b>")
        pbox.pack_start(plbl, False, False, 0)
        self.cmb_poll = Gtk.ComboBoxText()
        for hz in POLL_RATES:
            self.cmb_poll.append(str(hz), f"{hz} Hz")
        self.cmb_poll.set_active_id("1000")
        pbox.pack_start(self.cmb_poll, False, False, 0)
        box.pack_start(pbox, False, False, 0)

        # Alternative connection scanner (USB / wired / Bluetooth / alt receiver)
        scan_frame = Gtk.Frame(label="USB & Alternative Connections")
        sbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        sbox.set_border_width(10)
        self.cmb_connections = Gtk.ComboBoxText()
        sbox.pack_start(self.cmb_connections, True, True, 0)
        btn_scan = Gtk.Button(label="Scan USB / BT")
        btn_scan.connect("clicked", lambda *_: self.scan_connections_async())
        sbox.pack_start(btn_scan, False, False, 0)
        btn_connect = Gtk.Button(label="Connect")
        btn_connect.connect("clicked", self._on_connect_selected)
        sbox.pack_start(btn_connect, False, False, 0)
        scan_frame.add(sbox)
        box.pack_start(scan_frame, False, False, 6)

        # Local profiles
        prof_frame = Gtk.Frame(label="Local Profiles")
        prof_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        prof_box.set_border_width(12)
        self.cmb_profiles = Gtk.ComboBoxText()
        self._reload_profile_list()
        prof_box.pack_start(self.cmb_profiles, True, True, 0)
        btn_load = Gtk.Button(label="Load")
        btn_load.connect("clicked", self._on_load_profile)
        prof_box.pack_start(btn_load, False, False, 0)
        self.entry_prof = Gtk.Entry()
        self.entry_prof.set_placeholder_text("New profile name…")
        prof_box.pack_start(self.entry_prof, True, True, 0)
        btn_save = Gtk.Button(label="Save")
        btn_save.connect("clicked", self._on_save_profile)
        prof_box.pack_start(btn_save, False, False, 0)
        prof_frame.add(prof_box)
        box.pack_start(prof_frame, False, False, 8)

        return box

    def _build_dpi_tab(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_border_width(14)

        self.dpi_note = Gtk.Label(
            label="Dual-axis X/Y register control for Amazon Basics Pro 8000 (minimum 1 when enabled).",
            xalign=0,
        )
        self.dpi_note.set_line_wrap(True)
        self.dpi_note.get_style_context().add_class("dim-label")
        box.pack_start(self.dpi_note, False, False, 0)

        top_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self.chk_link_xy = Gtk.CheckButton(label="Link X/Y ratio (~1.05x factory aspect)")
        self.chk_link_xy.set_active(True)
        top_bar.pack_start(self.chk_link_xy, False, False, 0)
        btn_factory = Gtk.Button(label="Restore Factory DPI")
        btn_factory.set_tooltip_text("Restore the verified factory 0x04 DPI report byte-for-byte")
        btn_factory.connect("clicked", lambda *_: self.restore_factory_dpi_async())
        top_bar.pack_end(btn_factory, False, False, 0)
        box.pack_start(top_bar, False, False, 0)

        grid = Gtk.Grid(column_spacing=10, row_spacing=6)
        headers = ("Stage", "X Reg (1–255)", "Y Reg (1–255)", "2×", "Est.", "Color", "Active")
        for col, h in enumerate(headers):
            lbl = Gtk.Label(xalign=0.5 if col > 0 else 0.0)
            lbl.set_markup(f"<b>{h}</b>")
            grid.attach(lbl, col, 0, 1, 1)

        self.dpi_enabled = []
        self.dpi_x_spins = []
        self.dpi_y_spins = []
        self.dpi_x2_checks = []
        self.dpi_est_labels = []
        self.dpi_colors = []
        self.dpi_active_radios = []
        self._updating_xy = False
        group_anchor = None

        for s in range(1, 9):
            idx = s - 1
            chk = Gtk.CheckButton(label=f"S{s}")
            x_spin = Gtk.SpinButton.new_with_range(1, 255, 1)
            x_spin.set_numeric(True)
            y_spin = Gtk.SpinButton.new_with_range(1, 255, 1)
            y_spin.set_numeric(True)
            x2_chk = Gtk.CheckButton()
            x2_chk.set_tooltip_text("Hardware 2× axis multiplier bit")
            est_lbl = Gtk.Label(label="—", xalign=0.5)
            est_lbl.set_width_chars(8)
            color = Gtk.ColorButton()
            color.set_rgba(_rgb_to_rgba(self._dpi.stage_color(s)))
            radio = Gtk.RadioButton.new_with_label_from_widget(group_anchor, "")
            if group_anchor is None:
                group_anchor = radio

            def _on_x_changed(spin, i=idx):
                if self._updating_xy:
                    return
                self._updating_xy = True
                try:
                    if self.chk_link_xy.get_active():
                        xv = int(spin.get_value())
                        # Preserve ~1.05x factory Y/X ratio, clamped to 1..255
                        yv = max(1, min(255, int(round(xv * 1.05))))
                        self.dpi_y_spins[i].set_value(yv)
                    self._update_est_label(i)
                finally:
                    self._updating_xy = False

            def _on_x2_toggled(_chk, i=idx):
                self._update_est_label(i)

            x_spin.connect("value-changed", _on_x_changed)
            x2_chk.connect("toggled", _on_x2_toggled)

            grid.attach(chk, 0, s, 1, 1)
            grid.attach(x_spin, 1, s, 1, 1)
            grid.attach(y_spin, 2, s, 1, 1)
            grid.attach(x2_chk, 3, s, 1, 1)
            grid.attach(est_lbl, 4, s, 1, 1)
            grid.attach(color, 5, s, 1, 1)
            grid.attach(radio, 6, s, 1, 1)

            self.dpi_enabled.append(chk)
            self.dpi_x_spins.append(x_spin)
            self.dpi_y_spins.append(y_spin)
            self.dpi_x2_checks.append(x2_chk)
            self.dpi_est_labels.append(est_lbl)
            self.dpi_colors.append(color)
            self.dpi_active_radios.append(radio)

        box.pack_start(grid, False, False, 4)

        sensor_frame = Gtk.Frame(label="Sensor Settings")
        sgrid = Gtk.Grid(column_spacing=16, row_spacing=8)
        sgrid.set_border_width(10)

        lbl_lod = Gtk.Label(xalign=0)
        lbl_lod.set_markup("<b>Lift-Off Distance</b>")
        self.cmb_lod = Gtk.ComboBoxText()
        for v in LIFT_OFF_DISTANCES:
            self.cmb_lod.append(str(v), f"Level {v}")

        lbl_ind = Gtk.Label(xalign=0)
        lbl_ind.set_markup("<b>DPI Change LED</b>")
        self.cmb_indicator = Gtk.ComboBoxText()
        for k, name in sorted(DPI_INDICATOR_EFFECTS.items()):
            self.cmb_indicator.append(str(k), name)

        self.chk_ripple = Gtk.CheckButton(label="Ripple Control")
        self.chk_angle = Gtk.CheckButton(label="Angle Snap")
        self.chk_motion_sync = Gtk.CheckButton(label="Motion Sync")

        sgrid.attach(lbl_lod, 0, 0, 1, 1)
        sgrid.attach(self.cmb_lod, 1, 0, 1, 1)
        sgrid.attach(lbl_ind, 2, 0, 1, 1)
        sgrid.attach(self.cmb_indicator, 3, 0, 1, 1)
        sgrid.attach(self.chk_ripple, 0, 1, 2, 1)
        sgrid.attach(self.chk_angle, 2, 1, 1, 1)
        sgrid.attach(self.chk_motion_sync, 3, 1, 1, 1)
        sensor_frame.add(sgrid)
        box.pack_start(sensor_frame, False, False, 6)
        return box

    def _update_est_label(self, idx: int) -> None:
        xv = int(self.dpi_x_spins[idx].get_value())
        mult = 2 if self.dpi_x2_checks[idx].get_active() else 1
        est = xv * 40 * mult
        self.dpi_est_labels[idx].set_text(f"≈{est}")

    def _build_light_tab(self) -> Gtk.Widget:
        grid = Gtk.Grid(column_spacing=16, row_spacing=12)
        grid.set_border_width(16)

        self.cmb_mode = Gtk.ComboBoxText()
        for name in sorted(LIGHT_MODES.keys()):
            self.cmb_mode.append(name, name)

        self.btn_light_color = Gtk.ColorButton()
        self.btn_light_color.connect(
            "color-set",
            lambda btn: self.mouse_map.set_accent_rgb(_rgba_to_rgb(btn.get_rgba())),
        )
        self.scale_bright = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 1, 8, 1)
        self.scale_bright.set_hexpand(True)
        self.scale_speed = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 1, 5, 1)
        self.scale_speed.set_hexpand(True)
        self.spin_sleep = Gtk.SpinButton.new_with_range(0.5, 30.0, 0.5)
        self.spin_deep = Gtk.SpinButton.new_with_range(1, 60, 1)
        self.cmb_debounce = Gtk.ComboBoxText()
        for ms in DEBOUNCE_CHOICES:
            self.cmb_debounce.append(str(ms), f"{ms} ms")

        rows = [
            ("LED Mode", self.cmb_mode),
            ("LED Color", self.btn_light_color),
            ("Brightness (1–8)", self.scale_bright),
            ("Effect Speed (1–5)", self.scale_speed),
            ("Light-Off Sleep (min)", self.spin_sleep),
            ("Deep Sleep (min)", self.spin_deep),
            ("Switch Debounce", self.cmb_debounce),
        ]
        for i, (label, widget) in enumerate(rows):
            lbl = Gtk.Label(xalign=0)
            lbl.set_markup(f"<b>{label}</b>")
            grid.attach(lbl, 0, i, 1, 1)
            grid.attach(widget, 1, i, 1, 1)
        return grid

    def _build_buttons_tab(self) -> Gtk.Widget:
        paned = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        paned.set_border_width(10)

        # Left: interactive mouse diagram with clickable button hotspots
        map_frame = Gtk.Frame(label="Click a button on the mouse to remap")
        self.mouse_map = MouseMapWidget(self._buttons, on_select_slot=self._on_map_slot_selected)
        map_frame.add(self.mouse_map)
        paned.pack_start(map_frame, True, True, 0)

        # Right: selected button inspector + compact list of mapped buttons
        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        right.set_size_request(250, -1)

        sel_frame = Gtk.Frame(label="Selected Button")
        sbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        sbox.set_border_width(10)
        self.lbl_sel_btn = Gtk.Label(xalign=0)
        self.lbl_sel_btn.set_markup("<b>Slot 1 — Left click</b>")
        sbox.pack_start(self.lbl_sel_btn, False, False, 0)

        self.cmb_sel_action = Gtk.ComboBoxText()
        for a in sorted(ACTION_BY_NAME.keys()):
            self.cmb_sel_action.append(a, a)
        self.cmb_sel_action.connect("changed", self._on_sel_action_changed)
        sbox.pack_start(self.cmb_sel_action, False, False, 0)

        note = Gtk.Label(
            label="Safety lock: at least one button must remain mapped to 'left-click'.",
            xalign=0,
        )
        note.set_line_wrap(True)
        note.get_style_context().add_class("dim-label")
        sbox.pack_start(note, False, False, 0)

        wbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        btn_w_scroll = Gtk.Button(label="Wheel: H-Scroll")
        btn_w_scroll.set_tooltip_text("Map thumb wheel to native horizontal scrolling (scroll-right/left)")
        btn_w_scroll.connect("clicked", lambda *_: self._set_thumb_wheel_mode("scroll"))
        btn_w_vol = Gtk.Button(label="Wheel: Volume")
        btn_w_vol.set_tooltip_text("Map thumb wheel to Volume Up / Down")
        btn_w_vol.connect("clicked", lambda *_: self._set_thumb_wheel_mode("volume"))
        wbox.pack_start(btn_w_scroll, True, True, 0)
        wbox.pack_start(btn_w_vol, True, True, 0)
        sbox.pack_start(wbox, False, False, 2)

        sel_frame.add(sbox)
        right.pack_start(sel_frame, False, False, 0)

        # Compact scrollable list synced with the mouse diagram
        list_frame = Gtk.Frame(label="All Mapped Buttons")
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        lbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        lbox.set_border_width(6)
        self._btn_list_rows: dict[int, Gtk.Button] = {}
        self._selected_btn_slot = 1
        self._updating_btn_ui = False

        for slot, *_ in HOTSPOTS:
            b = Gtk.Button()
            b.set_relief(Gtk.ReliefStyle.NONE)
            lbl = Gtk.Label(xalign=0)
            lbl.set_text(f"S{slot}: {BUTTON_NAMES[slot]} → {self._buttons.get(slot).name}")
            b.add(lbl)
            b.connect("clicked", lambda _w, s=slot: self._on_map_slot_selected(s))
            lbox.pack_start(b, False, False, 0)
            self._btn_list_rows[slot] = b

        sw.add(lbox)
        list_frame.add(sw)
        right.pack_start(list_frame, True, True, 0)

        paned.pack_start(right, False, False, 0)
        return paned

    def _set_thumb_wheel_mode(self, mode: str) -> None:
        if mode == "scroll":
            self._buttons.set(15, "scroll-right")
            self._buttons.set(16, "scroll-left")
        else:
            self._buttons.set(15, "volume-up")
            self._buttons.set(16, "volume-down")
        self._sync_button_list_labels()
        self.mouse_map.set_button_map(self._buttons)
        self._on_map_slot_selected(self._selected_btn_slot)
        self._set_status(
            f"Side thumb wheel staged as '{mode}'. Click Apply Changes to save to mouse.",
            Gtk.MessageType.INFO,
        )

    def _on_map_slot_selected(self, slot: int) -> None:
        self._selected_btn_slot = slot
        self.mouse_map.set_selected_slot(slot)
        self._updating_btn_ui = True
        try:
            self.lbl_sel_btn.set_markup(f"<b>Slot {slot} — {BUTTON_NAMES.get(slot, f'Slot {slot}')}</b>")
            binding = self._buttons.get(slot)
            if binding.name in ACTION_BY_NAME:
                self.cmb_sel_action.set_active_id(binding.name)
            self.cmb_sel_action.set_sensitive(slot not in READ_ONLY_SLOTS)
        finally:
            self._updating_btn_ui = False

    def _on_sel_action_changed(self, combo: Gtk.ComboBoxText) -> None:
        if self._updating_btn_ui:
            return
        slot = self._selected_btn_slot
        if slot in READ_ONLY_SLOTS:
            return
        aid = combo.get_active_id()
        if not aid:
            return
        self._buttons.set(slot, aid)
        self._sync_button_list_labels()
        self.mouse_map.set_button_map(self._buttons)

    def _sync_button_list_labels(self) -> None:
        for slot, btn in self._btn_list_rows.items():
            lbl = btn.get_child()
            if isinstance(lbl, Gtk.Label):
                lbl.set_text(f"S{slot}: {BUTTON_NAMES[slot]} → {self._buttons.get(slot).name}")

    def _build_diag_tab(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_border_width(14)

        btn_dump = Gtk.Button(label="Run Safe Read-Only Hex Dump")
        btn_dump.connect("clicked", lambda *_: self.dump_async())
        box.pack_start(btn_dump, False, False, 0)

        sw = Gtk.ScrolledWindow()
        self.diag_view = Gtk.TextView()
        self.diag_view.set_editable(False)
        self.diag_view.set_monospace(True)
        sw.add(self.diag_view)
        box.pack_start(sw, True, True, 0)
        return box

    def _reload_profile_list(self) -> None:
        self.cmb_profiles.remove_all()
        for name in list_profiles():
            self.cmb_profiles.append(name, name)

    def _on_save_profile(self, *_) -> None:
        name = self.entry_prof.get_text().strip()
        if not name:
            self._set_status("Enter a profile name first.", Gtk.MessageType.WARNING)
            return
        self._collect_ui_into_models()
        path = save_profile(name, self._dpi, self._light, self._poll, self._buttons)
        self._reload_profile_list()
        self.cmb_profiles.set_active_id(path.stem)
        self._set_status(f"Saved profile '{name}' to {path}", Gtk.MessageType.INFO)

    def _on_load_profile(self, *_) -> None:
        name = self.cmb_profiles.get_active_id()
        if not name:
            return
        try:
            data = load_profile(name)
            for st in data.get("dpi", {}).get("stages", []):
                s = st["stage"]
                if self._dpi.is_direct_xy and "x_raw" in st and "y_raw" in st:
                    en = bool(st.get("enabled", True))
                    if en:
                        self._dpi.active_stages |= 1 << (s - 1)
                    else:
                        self._dpi.active_stages &= ~(1 << (s - 1))
                    if en and st["x_raw"] > 0 and st["y_raw"] > 0:
                        self._dpi.set_stage_raw(
                            s,
                            int(st["x_raw"]),
                            int(st["y_raw"]),
                            x_2x=bool(st.get("x_2x", False)),
                            y_2x=bool(st.get("y_2x", st.get("x_2x", False))),
                        )
                elif not self._dpi.is_direct_xy:
                    self._dpi.set_stage_dpi(s, st["dpi"], enforce_rated_max=False)
                    if st["enabled"]:
                        self._dpi.active_stages |= 1 << (s - 1)
                    else:
                        self._dpi.active_stages &= ~(1 << (s - 1))
                hx = st["color"].lstrip("#")
                self._dpi.set_stage_color(s, (int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16)))
            self._dpi.current_stage = data.get("dpi", {}).get("current_stage", self._dpi.current_stage)
            ld = data.get("lighting", {})
            if "mode" in ld and ld["mode"] in LIGHT_MODES:
                self._light.mode = LIGHT_MODES[ld["mode"]]
            if "rgb" in ld:
                hx = ld["rgb"].lstrip("#")
                self._light.rgb = (int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16))
            if "brightness" in ld:
                self._light.brightness = ld["brightness"]
            if "speed" in ld:
                self._light.led_speed = ld["speed"]
            if "sleep_minutes" in ld:
                self._light.sleep = ld["sleep_minutes"]
            if "deep_sleep_minutes" in ld:
                self._light.deep_sleep = ld["deep_sleep_minutes"]
            if "debounce_ms" in ld:
                self._light.debounce = ld["debounce_ms"]
            if "polling_hz" in data:
                self._poll.hz = int(data["polling_hz"])
            self._populate_ui()
            self._set_status(f"Loaded profile '{name}'. Click Apply Changes to write to mouse.", Gtk.MessageType.INFO)
        except Exception as exc:
            self._set_status(f"Failed to load profile: {exc}", Gtk.MessageType.ERROR)

    def _populate_ui(self) -> None:
        self.cmb_poll.set_active_id(str(self._poll.hz))
        self._dpi_writable = self._model_id is not None
        if self._dpi.is_direct_xy:
            self.dpi_note.set_text(
                f"Direct X/Y register mode (model {self._model_id:#04x}): both X and Y are "
                f"guarded ≥ 1 when enabled. Use 'Restore Factory DPI' anytime to revert."
            )
        else:
            self.dpi_note.set_text("PAW3311 table DPI mode.")

        self._updating_xy = True
        try:
            for i in range(8):
                s = i + 1
                xb, yb, x2, _y2 = self._dpi.stage_raw(s)
                self.dpi_enabled[i].set_active(self._dpi.stage_enabled(s))
                self.dpi_enabled[i].set_sensitive(self._dpi_writable)
                self.dpi_x_spins[i].set_value(max(1, xb or 20))
                self.dpi_y_spins[i].set_value(max(1, yb or 21))
                self.dpi_x_spins[i].set_sensitive(self._dpi_writable)
                self.dpi_y_spins[i].set_sensitive(self._dpi_writable)
                self.dpi_x2_checks[i].set_active(x2)
                self.dpi_x2_checks[i].set_sensitive(self._dpi_writable)
                self._update_est_label(i)
                self.dpi_colors[i].set_rgba(_rgb_to_rgba(self._dpi.stage_color(s)))
                self.dpi_colors[i].set_sensitive(self._dpi_writable)
                self.dpi_active_radios[i].set_active(s == self._dpi.current_stage)
                self.dpi_active_radios[i].set_sensitive(self._dpi_writable)
        finally:
            self._updating_xy = False

        self.cmb_lod.set_active_id(str(self._dpi.lift_off_distance))
        self.cmb_indicator.set_active_id(str(self._dpi.indicator))
        self.chk_ripple.set_active(self._dpi.ripple_control)
        self.chk_angle.set_active(self._dpi.angle_snap)
        self.chk_motion_sync.set_active(self._dpi.motion_sync)

        self.cmb_mode.set_active_id(self._light.mode_name)
        self.btn_light_color.set_rgba(_rgb_to_rgba(self._light.rgb))
        self.scale_bright.set_value(self._light.brightness)
        self.scale_speed.set_value(self._light.led_speed)
        self.spin_sleep.set_value(self._light.sleep)
        self.spin_deep.set_value(self._light.deep_sleep)
        self.cmb_debounce.set_active_id(str(self._light.debounce))

        self.mouse_map.set_accent_rgb(self._light.rgb)
        self.mouse_map.set_button_map(self._buttons)
        self._sync_button_list_labels()
        self._on_map_slot_selected(self._selected_btn_slot)

    def _collect_ui_into_models(self) -> None:
        hz_id = self.cmb_poll.get_active_id()
        if hz_id:
            self._poll.hz = int(hz_id)
        if self._dpi_writable:
            for i in range(8):
                s = i + 1
                en = self.dpi_enabled[i].get_active()
                if en:
                    self._dpi.active_stages |= 1 << i
                else:
                    self._dpi.active_stages &= ~(1 << i)
                xv = int(self.dpi_x_spins[i].get_value())
                yv = int(self.dpi_y_spins[i].get_value())
                x2 = self.dpi_x2_checks[i].get_active()
                if en:
                    self._dpi.set_stage_raw(s, xv, yv, x_2x=x2, y_2x=x2)
                self._dpi.set_stage_color(s, _rgba_to_rgb(self.dpi_colors[i].get_rgba()))
                if self.dpi_active_radios[i].get_active():
                    self._dpi.current_stage = s
            if self._dpi.active_stages == 0:
                raise ProtocolError("At least one DPI stage must remain enabled")
            lod_id = self.cmb_lod.get_active_id()
            if lod_id is not None:
                self._dpi.lift_off_distance = int(lod_id)
            ind_id = self.cmb_indicator.get_active_id()
            if ind_id is not None:
                self._dpi.indicator = int(ind_id)
            self._dpi.ripple_control = self.chk_ripple.get_active()
            self._dpi.angle_snap = self.chk_angle.get_active()
            self._dpi.motion_sync = self.chk_motion_sync.get_active()

        mode_id = self.cmb_mode.get_active_id()
        if mode_id:
            self._light.mode = LIGHT_MODES[mode_id]
        self._light.rgb = _rgba_to_rgb(self.btn_light_color.get_rgba())
        self._light.brightness = int(round(self.scale_bright.get_value()))
        self._light.led_speed = int(round(self.scale_speed.get_value()))
        self._light.sleep = round(self.spin_sleep.get_value() * 2) / 2.0
        self._light.deep_sleep = int(round(self.spin_deep.get_value()))
        deb_id = self.cmb_debounce.get_active_id()
        if deb_id:
            self._light.debounce = int(deb_id)

    def scan_connections_async(self) -> None:
        self._set_status("Scanning USB, wired, and Bluetooth for alternative connections…", Gtk.MessageType.INFO)

        def worker():
            cands = scan_alternative_connections()

            def done():
                self.cmb_connections.remove_all()
                configurable = 0
                for c in cands:
                    if c.path:
                        tag = "CONFIG" if c.configurable else c.kind.upper()
                        label = f"[{tag}] {c.path} — {c.bus} {c.vid:04x}:{c.pid:04x} ({c.name})"
                        self.cmb_connections.append(c.path, label)
                        if c.configurable:
                            configurable += 1
                    else:
                        label = f"[{c.kind.upper()}] {c.bus} {c.vid:04x}:{c.pid:04x} ({c.name}) — no hidraw"
                        self.cmb_connections.append("", label)
                if cands:
                    self.cmb_connections.set_active(0)
                    self._set_status(
                        f"Scan found {len(cands)} candidate(s) ({configurable} configurable).",
                        Gtk.MessageType.INFO,
                    )
                else:
                    self._set_status(
                        "No alternative USB or Bluetooth mouse connections found.",
                        Gtk.MessageType.WARNING,
                    )
            GLib.idle_add(done)

        threading.Thread(target=worker, daemon=True).start()

    def _on_connect_selected(self, *_) -> None:
        path = self.cmb_connections.get_active_id()
        if not path:
            self._set_status("Selected device has no configurable /dev/hidraw node.", Gtk.MessageType.WARNING)
            return
        self._device_override = path
        self._synced = False
        self.refresh_async()

    def refresh_async(self) -> bool:
        if self._busy:
            return False
        self._set_busy(True)
        self._set_status("Reading mouse state safely…", Gtk.MessageType.INFO)

        def worker():
            try:
                with MouseSession(device_path=self._device_override) as session:
                    path = session.node.path
                    mode = session.node.connection_mode
                    ver = session.get_version()
                    dpi = session.get_dpi(model_id=ver.model_id)
                    light = session.get_lighting()
                    poll = session.get_polling()
                    btns = session.get_buttons()
                    bat = session.probe_battery(timeout_s=2.0)

                def done():
                    self._model_id = ver.model_id
                    self._connected_path = path
                    self._synced = True
                    self._dpi = dpi
                    self._light = light
                    self._poll = poll
                    self._buttons = btns
                    self._orig_dpi_bytes = bytes(dpi.build())
                    self._orig_light_bytes = bytes(light.build())
                    self._orig_poll_hz = poll.hz
                    self._orig_btn_bytes = bytes(btns.build())
                    self.lbl_device.set_text(path)
                    self.lbl_mode.set_text(mode)
                    self.lbl_fw.set_text(f"model={ver.model_id:#04x}  fw={ver.version_byte:#04x}")
                    if bat and bat.detail.get("percent") is not None:
                        pct = bat.detail["percent"]
                        self.lbl_battery.set_text(f"{pct}% ({bat.detail.get('state', 'unknown')})")
                        self.prog_battery.set_fraction(pct / 100.0)
                        self.prog_battery.set_text(f"{pct}%")
                    elif "wired" in mode.lower():
                        self.lbl_battery.set_text("USB-C wired / charging (no wireless heartbeat)")
                        self.prog_battery.set_fraction(1.0)
                        self.prog_battery.set_text("USB-C")
                    else:
                        self.lbl_battery.set_text("No heartbeat yet — move mouse & click Refresh")
                    self._populate_ui()
                    self._set_status("Connected and synced with mouse.", Gtk.MessageType.INFO)
                    self._set_busy(False)
                GLib.idle_add(done)
            except (HidrawError, ProtocolError, Exception) as exc:
                def err():
                    self._synced = False
                    self._device_override = None
                    self._set_status(str(exc), Gtk.MessageType.ERROR)
                    self._set_busy(False)
                GLib.idle_add(err)

        threading.Thread(target=worker, daemon=True).start()
        return False

    def apply_async(self) -> None:
        if self._busy:
            return
        if not self._synced:
            self._set_status("Not synced yet — click Refresh first so we don't overwrite mouse state.", Gtk.MessageType.WARNING)
            return
        try:
            self._collect_ui_into_models()
        except ProtocolError as exc:
            self._set_status(str(exc), Gtk.MessageType.ERROR)
            return

        write_dpi = self._dpi_writable and bytes(self._dpi.build()) != self._orig_dpi_bytes
        write_light = bytes(self._light.build()) != self._orig_light_bytes
        write_poll = self._poll.hz != self._orig_poll_hz
        write_btn = bytes(self._buttons.build()) != self._orig_btn_bytes

        if not (write_dpi or write_light or write_poll or write_btn):
            self._set_status("No changes to apply.", Gtk.MessageType.INFO)
            return

        self._set_busy(True)
        changed_names = [
            name for name, flag in (
                ("DPI", write_dpi),
                ("Lighting", write_light),
                ("Polling", write_poll),
                ("Buttons", write_btn),
            )
            if flag
        ]
        self._set_status(f"Applying {', '.join(changed_names)}…", Gtk.MessageType.INFO)

        def worker():
            try:
                with MouseSession(device_path=self._device_override) as session:
                    ok_dpi = session.set_dpi(self._dpi) if write_dpi else True
                    ok_light = session.set_lighting(self._light) if write_light else True
                    ok_poll = session.set_polling(self._poll.hz) if write_poll else True
                    ok_btn = session.set_buttons(self._buttons) if write_btn else True

                def done():
                    all_ok = ok_dpi and ok_light and ok_poll and ok_btn
                    if write_dpi and ok_dpi:
                        self._orig_dpi_bytes = bytes(self._dpi.build())
                    if write_light and ok_light:
                        self._orig_light_bytes = bytes(self._light.build())
                    if write_poll and ok_poll:
                        self._orig_poll_hz = self._poll.hz
                    if write_btn and ok_btn:
                        self._orig_btn_bytes = bytes(self._buttons.build())
                    if all_ok:
                        self._set_status(
                            f"Applied and verified: {', '.join(changed_names)}.",
                            Gtk.MessageType.INFO,
                        )
                    else:
                        self._set_status(
                            f"Sent (verify: dpi={ok_dpi} light={ok_light} poll={ok_poll} buttons={ok_btn}).",
                            Gtk.MessageType.WARNING,
                        )
                    self._set_busy(False)
                GLib.idle_add(done)
            except (HidrawError, ProtocolError, Exception) as exc:
                def err():
                    self._synced = False
                    self._set_status(str(exc), Gtk.MessageType.ERROR)
                    self._set_busy(False)
                GLib.idle_add(err)

        threading.Thread(target=worker, daemon=True).start()

    def restore_factory_dpi_async(self) -> None:
        if self._busy:
            return
        self._busy = True
        self._set_status("Restoring verified factory DPI report…", Gtk.MessageType.INFO)

        def worker():
            try:
                with MouseSession(device_path=self._device_override) as session:
                    session.dev.set_feature(ABPRO_FACTORY_DPI_REPORT)
                    import time
                    time.sleep(0.35)
                    dpi = session.get_dpi(model_id=self._model_id or 0x10)

                def done():
                    self._dpi = dpi
                    self._populate_ui()
                    self._set_status("Factory DPI report restored and verified.", Gtk.MessageType.INFO)
                    self._busy = False
                GLib.idle_add(done)
            except Exception as exc:
                def err():
                    self._set_status(f"Restore failed: {exc}", Gtk.MessageType.ERROR)
                    self._busy = False
                GLib.idle_add(err)

        threading.Thread(target=worker, daemon=True).start()

    def dump_async(self) -> None:
        buf = self.diag_view.get_buffer()
        buf.set_text("Running safe read-only dump…\n")

        def worker():
            lines = []
            try:
                with MouseSession(device_path=self._device_override) as session:
                    lines.append(f"Device: {session.node.path} ({session.node.connection_mode})")
                    for name, rid, param in (
                        ("version", RID_VERSION, 0x00),
                        ("profile", RID_PROFILE_SET, 0x00),
                        ("polling", RID_POLL, None),
                        ("lighting", RID_LIGHT, None),
                        ("dpi", RID_DPI, None),
                        ("buttons", RID_BUTTONS, None),
                    ):
                        try:
                            raw = session.read_report(rid, parameter=param)
                            lines.append(f"{name:8s} ({rid:#04x}, {len(raw):2d}B): {raw.hex(' ')}")
                        except Exception as exc:
                            lines.append(f"{name:8s} ({rid:#04x}): ERROR: {exc}")
            except Exception as exc:
                lines.append(f"ERROR: {exc}")
            GLib.idle_add(buf.set_text, "\n".join(lines) + "\n")

        threading.Thread(target=worker, daemon=True).start()


class CompanionApp(Gtk.Application):
    def __init__(self) -> None:
        super().__init__(application_id="org.local.abpro8000")

    def do_activate(self) -> None:
        win = self.props.active_window
        if not win:
            win = CompanionWindow(self)
        win.present()


def main() -> int:
    app = CompanionApp()
    return app.run(sys.argv)


if __name__ == "__main__":
    raise SystemExit(main())
