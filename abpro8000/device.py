"""High-level safe session wrapper around HidrawDevice + protocol codec."""

from __future__ import annotations

import time
from typing import Callable

from .hidraw import HidrawDevice, HidrawError, HidrawNode, find_mouse_node
from .protocol import (
    BUTTON_LENGTH,
    DPI_LENGTH,
    FORBIDDEN_WRITE_RIDS,
    GRANT_DELAY_S,
    GRANT_GRANTED,
    LIGHT_LENGTH,
    POLL_LENGTH,
    PROFILE_SET_LENGTH,
    READ_GRANT_LENGTH,
    READ_LENGTH,
    RID_BUTTONS,
    RID_DPI,
    RID_LIGHT,
    RID_POLL,
    RID_PROFILE_SET,
    RID_READ,
    RID_VERSION,
    VERSION_LENGTH,
    ButtonMap,
    DpiSettings,
    LightingSettings,
    MouseEvent,
    PollingRate,
    ProfileInfo,
    ProtocolError,
    VersionInfo,
    build_read_request,
    decode_event,
)


class MouseSession:
    """Thread-unsafe synchronous session for configuring the mouse safely."""

    def __init__(self, device_path: str | None = None, readonly: bool = False) -> None:
        self.node: HidrawNode = find_mouse_node(device_path)
        self.readonly = readonly
        self._dev: HidrawDevice | None = None

    def open(self) -> "MouseSession":
        if self._dev is None:
            self._dev = HidrawDevice(self.node.path, readonly=self.readonly).open()
        return self

    def close(self) -> None:
        if self._dev is not None:
            self._dev.close()
            self._dev = None

    def __enter__(self) -> "MouseSession":
        return self.open()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    @property
    def dev(self) -> HidrawDevice:
        if self._dev is None:
            self.open()
        assert self._dev is not None
        return self._dev

    # ------------------------------------------------------------ raw reads

    def read_report(
        self,
        report_id: int,
        parameter: int | None = None,
        timeout_s: float = 0.25,
        retries: int = 2,
    ) -> bytes:
        """Perform the 0xA0 read-permission handshake and fetch one feature report."""
        req = build_read_request(report_id, parameter=parameter)
        last_grant = b""
        for attempt in range(retries + 1):
            self.dev.set_feature(req)
            time.sleep(timeout_s)
            grant = self.dev.get_feature(RID_READ, READ_LENGTH)
            last_grant = grant
            if len(grant) >= 2 and grant[1] == GRANT_GRANTED:
                size = self.node.features.get(report_id, READ_GRANT_LENGTH[report_id] - 1) + 1
                return self.dev.get_feature(report_id, size)
            if attempt < retries:
                time.sleep(0.25)
        raise ProtocolError(
            f"Read handshake refused for report {report_id:#04x} "
            f"(response: {last_grant.hex(' ')}). Make sure the mouse is awake."
        )

    def _write_verified(self, frame: bytes | bytearray, verify: bool = True) -> bool:
        """Write a feature report with safety guard and optional read-back."""
        rid = frame[0]
        if rid in FORBIDDEN_WRITE_RIDS:
            raise ProtocolError(f"SAFETY BLOCK: report {rid:#04x} is marked read-only/forbidden")
        self.dev.set_feature(frame)
        if not verify:
            return True
        # Give the 2.4 GHz dongle time to forward the write and emit its 0x50 ACK
        time.sleep(0.35)
        try:
            rb = self.read_report(rid)
            # Compare payload bytes (some firmwares echo tail bytes slightly differently).
            return rb[: len(frame) - 2] == bytes(frame[: len(frame) - 2])
        except (ProtocolError, HidrawError):
            return False

    # --------------------------------------------------------- typed reads

    def get_version(self) -> VersionInfo:
        return VersionInfo.from_bytes(self.read_report(RID_VERSION, parameter=0x00))

    def _read_verified(self, reader, retries: int = 2):
        """Retry transient 2.4 GHz stale/shifted-byte frames on ChecksumError."""
        from .protocol import ChecksumError
        last_exc: Exception | None = None
        for attempt in range(retries + 1):
            try:
                return reader()
            except ChecksumError as exc:
                last_exc = exc
                if attempt < retries:
                    time.sleep(0.2)
        assert last_exc is not None
        raise last_exc

    def get_profile_info(self, verify: bool = True) -> ProfileInfo:
        return self._read_verified(
            lambda: ProfileInfo.from_bytes(self.read_report(RID_PROFILE_SET, parameter=0x00), verify=verify)
        )

    def get_dpi(self, verify: bool = True, model_id: int | None = None) -> DpiSettings:
        return self._read_verified(
            lambda: DpiSettings.from_bytes(self.read_report(RID_DPI), verify=verify, model_id=model_id)
        )

    def get_lighting(self, verify: bool = True) -> LightingSettings:
        return self._read_verified(
            lambda: LightingSettings.from_bytes(self.read_report(RID_LIGHT), verify=verify)
        )

    def get_polling(self) -> PollingRate:
        return PollingRate.from_bytes(self.read_report(RID_POLL))

    def get_buttons(self, verify: bool = True) -> ButtonMap:
        return self._read_verified(
            lambda: ButtonMap.from_bytes(self.read_report(RID_BUTTONS), verify=verify)
        )

    # -------------------------------------------------- read-modify-writes

    def set_dpi(self, settings: DpiSettings, verify: bool = True) -> bool:
        wire_len = self.node.features.get(RID_DPI, DPI_LENGTH - 1) + 1
        frame = settings.build(wire_len=wire_len)
        return self._write_verified(frame, verify=verify)

    def set_lighting(self, settings: LightingSettings, verify: bool = True) -> bool:
        wire_len = self.node.features.get(RID_LIGHT, LIGHT_LENGTH - 1) + 1
        frame = settings.build(wire_len=wire_len)
        return self._write_verified(frame, verify=verify)

    def set_polling(self, hz: int, profile: int = 1, verify: bool = True) -> bool:
        frame = PollingRate(profile=profile, hz=hz).build()
        assert len(frame) == POLL_LENGTH
        return self._write_verified(frame, verify=verify)

    def set_buttons(self, bmap: ButtonMap, verify: bool = True) -> bool:
        frame = bmap.build()
        assert len(frame) == BUTTON_LENGTH
        return self._write_verified(frame, verify=verify)

    def read_events(
        self,
        duration_s: float = 3.0,
        callback: Callable[[MouseEvent], None] | None = None,
    ) -> list[MouseEvent]:
        """Passively listen for interrupt-IN 0x03 status events."""
        events: list[MouseEvent] = []
        deadline = time.monotonic() + max(0.1, duration_s)
        while time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            data = self.dev.read_input(timeout_s=min(0.5, remaining))
            if not data:
                continue
            evt = decode_event(data)
            if evt is not None:
                events.append(evt)
                if callback:
                    callback(evt)
        return events

    def probe_battery(self, timeout_s: float = 4.0) -> MouseEvent | None:
        """Listen passively for the latest battery heartbeat event (code 0x40)."""
        deadline = time.monotonic() + max(0.5, timeout_s)
        latest: MouseEvent | None = None
        while time.monotonic() < deadline:
            data = self.dev.read_input(timeout_s=min(0.4, deadline - time.monotonic()))
            if not data:
                if latest is not None:
                    return latest
                continue
            evt = decode_event(data)
            if evt and evt.kind == "battery":
                latest = evt
        return latest
