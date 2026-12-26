"""HID configuration protocol codec for the 1d57:fa60 / 1d57:fa55 mouse family.

Implements strict framing, checksum validation, safe defaults, and guards
against unverified/dangerous reports.

Safety guarantees:
* Never sends unknown/unverified reports (0x07, 0x0A writes, 0x0B writes, 0x10,
  0x22, or the unexplained 0x0C re-sync packet).
* Validates 16-bit big-endian checksums on reports 0x04, 0x05, and 0x08.
* Validates one's-complement bytes on report 0x0C.
* Refuses to serialize button report 0x08 without at least one left-click slot
  so the user cannot accidentally lose primary clicking.
* Preserves raw stage triples on read-modify-write cycles to avoid altering
  firmware-specific encodings.
"""

from __future__ import annotations

from dataclasses import dataclass, field

# --------------------------------------------------------------- report IDs

RID_EVENT = 0x03       # Interrupt-IN: battery/DPI/ACK/status events
RID_DPI = 0x04         # Feature: DPI stages, colors, sensor switches
RID_LIGHT = 0x05       # Feature: LED mode/color/brightness/speed/sleep/debounce
RID_POLL = 0x06        # Feature: polling rate (125/250/500/1000 Hz)
RID_BUTTONS = 0x08     # Feature: button mappings (18 slots x 3 bytes)
RID_MACRO = 0x09       # Feature: macro data (read-only here; writes disabled)
RID_PROFILE = 0x0A     # Feature: opaque profile blob (read-only)
RID_VERSION = 0x0B     # Feature: model/firmware info (read-only)
RID_PROFILE_SET = 0x0C # Feature: active profile / max profiles
RID_READ = 0xA0        # Feature: single-use read permission handshake

# Reports that must NEVER be written by this software.
FORBIDDEN_WRITE_RIDS = frozenset({0x07, 0x0A, 0x0B, 0x0C, 0x10, 0x22, 0x23, 0x24})

# Exact wire lengths (including report ID byte).
DPI_LENGTH = 0x38          # 56 bytes
LIGHT_LENGTH = 0x0F        # 15 bytes
POLL_LENGTH = 0x09         # 9 bytes
BUTTON_LENGTH = 0x3B       # 59 bytes
VERSION_LENGTH = 0x08      # 8 bytes
PROFILE_SET_LENGTH = 0x0A  # 10 bytes
PROFILE_SET_WIRED_LEN = 6
READ_LENGTH = 0x08         # 8 bytes

READ_GRANT_LENGTH = {
    RID_DPI: DPI_LENGTH,
    RID_LIGHT: LIGHT_LENGTH,
    RID_POLL: POLL_LENGTH,
    RID_BUTTONS: BUTTON_LENGTH,
    RID_MACRO: 0x83,
    RID_VERSION: VERSION_LENGTH,
    RID_PROFILE: 0x80,
    RID_PROFILE_SET: PROFILE_SET_LENGTH,
}

GRANT_PARAMETER_DEFAULT = {
    RID_PROFILE_SET: 0x00,
}

GRANT_GRANTED = 0x01
GRANT_DELAY_S = 0.25

# ------------------------------------------------------------------ errors


class ProtocolError(ValueError):
    """Malformed, unsupported, or unsafe protocol frame."""


class ChecksumError(ProtocolError):
    """Frame checksum or complement check failed."""


def checksum16(buf: bytes | bytearray, start: int, end: int) -> int:
    """Plain 16-bit sum of ``buf[start:end]``."""
    return sum(buf[start:end]) & 0xFFFF


def _u16_be(buf: bytes | bytearray, offset: int) -> int:
    return (buf[offset] << 8) | buf[offset + 1]


def _put_u16_be(buf: bytearray, offset: int, value: int) -> None:
    v = value & 0xFFFF
    buf[offset] = (v >> 8) & 0xFF
    buf[offset + 1] = v & 0xFF


def _require(cond: bool, msg: str) -> None:
    if not cond:
        raise ProtocolError(msg)


def _byte(value: int, name: str) -> int:
    _require(0 <= value <= 0xFF, f"{name} must be 0..255 (got {value!r})")
    return int(value)


def _rgb(value) -> tuple[int, int, int]:
    try:
        r, g, b = value
    except (TypeError, ValueError) as exc:
        raise ProtocolError(f"RGB color must be a 3-tuple (got {value!r})") from exc
    return (_byte(r, "red"), _byte(g, "green"), _byte(b, "blue"))


# --------------------------------------------------------------- DPI table

# Amazon Basics Pro 8000 rated DPI range.
ABPRO_DPI_MIN = 800
ABPRO_DPI_MAX = 8000

# Hardware table range for 1d57:fa60 firmware.
HW_DPI_MIN = 50
HW_DPI_MAX = 26000
DPI_MAGIC = 20100

DPI_3311 = (
    0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x08, 0x09, 0x0A, 0x0B, 0x0C, 0x0E, 0x0F, 0x10, 0x11, 0x12,
    0x13, 0x15, 0x16, 0x17, 0x18, 0x19, 0x1B, 0x1C, 0x1D, 0x1E, 0x1F, 0x20, 0x22, 0x23, 0x24, 0x25,
    0x26, 0x27, 0x29, 0x2A, 0x2B, 0x2C, 0x2D, 0x2F, 0x30, 0x31, 0x32, 0x33, 0x34, 0x36, 0x37, 0x38,
    0x39, 0x3A, 0x3B, 0x3D, 0x3E, 0x3F, 0x40, 0x41, 0x43, 0x44, 0x45, 0x46, 0x47, 0x48, 0x4A, 0x4B,
    0x4C, 0x4D, 0x4E, 0x4F, 0x51, 0x52, 0x53, 0x54, 0x55, 0x57, 0x58, 0x59, 0x5A, 0x5B, 0x5C, 0x5E,
    0x5F, 0x60, 0x61, 0x62, 0x63, 0x65, 0x66, 0x67, 0x68, 0x69, 0x6B, 0x6C, 0x6D, 0x6E, 0x6F, 0x70,
    0x72, 0x73, 0x74, 0x75, 0x76, 0x77, 0x79, 0x7A, 0x7B, 0x7C, 0x7D, 0x7F, 0x80, 0x81, 0x82, 0x83,
    0x84, 0x86, 0x87, 0x88, 0x89, 0x8A, 0x8B, 0x8D, 0x8E, 0x8F, 0x90, 0x91, 0x93, 0x94, 0x95, 0x96,
    0x97, 0x98, 0x9A, 0x9B, 0x9C, 0x9D, 0x9E, 0x9F, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5, 0xA7, 0xA8, 0xA9,
    0xAA, 0xAB, 0xAC, 0xAE, 0xAF, 0xB0, 0xB1, 0xB2, 0xB3, 0xB5, 0xB6, 0xB7, 0xB8, 0xB9, 0xBB, 0xBC,
    0xBD, 0xBE, 0xBF, 0xC0, 0xC2, 0xC3, 0xC4, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCC, 0xCD, 0xCF,
    0xD0, 0xD1, 0xD2, 0xD3, 0xD4, 0xD6, 0xD7, 0xD8, 0xD9, 0xDA, 0xDB, 0xDD, 0xDE, 0xDF, 0xE0, 0xE1,
    0xE3, 0xE4, 0xE5, 0xE6, 0xE7, 0xE8, 0xEA, 0xEB, 0x76, 0x77, 0x79, 0x7A, 0x7B, 0x7C, 0x7D, 0x7F,
    0x80, 0x81, 0x82, 0x83, 0x84, 0x86, 0x87, 0x88, 0x89, 0x8A, 0x8B, 0x8D,
)


def dpi_to_bytes(dpi: int) -> tuple[int, int, bool]:
    """Encode DPI value into firmware (x_byte, y_byte, is_double)."""
    value = int(dpi)
    if value <= 0:
        return 0x00, 0x00, False
    value = max(HW_DPI_MIN, min(value, HW_DPI_MAX))
    if value == DPI_MAGIC:
        return 0xEB, 0x01, True
    is_double = False
    target = value
    if value > 10000:
        target = (value + 1) // 2
        is_double = True
    if target > 22000:
        combined = 199 + (target - 10100) // 100
        return combined & 0xFF, (combined >> 8) & 0xFF, is_double
    if target > 5000 and target % 100 == 0:
        return DPI_3311[target // 100 - 1], 0x01, is_double
    return DPI_3311[(target - 50) // 50], 0x00, is_double


def bytes_to_dpi(x_byte: int, y_byte: int, is_double: bool, model_id: int | None = None) -> int:
    """Decode firmware (x_byte, y_byte, is_double) into integer DPI.

    For PAW3311-class firmware (e.g. model 0x55), y_byte is 0/1 and x_byte
    indexes DPI_3311. For non-PAW3311 sensors (like Amazon Basics Pro 8000
    model 0x10), y_byte encodes the Y-axis register value directly rather than
    a table selector — return 0 so callers display raw register bytes instead
    of bogus multi-million DPI numbers.
    """
    if x_byte == 0 and y_byte == 0:
        return 0
    if model_id == 0x10 or y_byte >= 2:
        return 0
    if y_byte == 0:
        index = DPI_3311.index(x_byte) if x_byte in DPI_3311 else -1
        value = index * 50 + 50 if index >= 0 else HW_DPI_MIN
    else:
        index = DPI_3311.index(x_byte) if x_byte in DPI_3311 else -1
        value = index * 100 + 100 if index >= 0 else 100
    if is_double:
        if x_byte == 0xEB:
            return DPI_MAGIC
        value *= 2
    return value


# ------------------------------------------------------- Report 0x04: DPI

MAX_DPI_STAGES = 8
DPI_DOUBLE_MASK_OFFSET = 6
DPI_TRIPLE_MASK_OFFSET = 7
DPI_X_OFFSET = 8
DPI_Y_OFFSET = 16
DPI_STAGE_INDEX_OFFSET = 24
DPI_COLOR_OFFSET = 25
DPI_INDICATOR_OFFSET = 49
DPI_CHECKSUM_OFFSET = 50
LIFT_OFF_DISTANCES = (0, 1, 2)

DEFAULT_STAGE_COLORS = (
    (0xFF, 0x00, 0x00),
    (0x00, 0xFF, 0x00),
    (0x00, 0x00, 0xFF),
    (0xFF, 0xFF, 0x00),
    (0x00, 0xFF, 0xFF),
    (0xFF, 0x00, 0xFF),
    (0xFF, 0x40, 0x00),
    (0xFF, 0xFF, 0xFF),
)


DPI_INDICATOR_EFFECTS = {
    0: "none",
    1: "blink",
    2: "flash",
}

# Verified factory DPI report snapshot for Amazon Basics Pro 8000 (model 0x10).
ABPRO_FACTORY_DPI_REPORT = bytes.fromhex(
    "04 38 01 00 00 0f 0c 0c "
    "14 52 52 66 66 66 00 14 "
    "15 56 56 6c 6c 6c 00 15 "
    "02 ff 00 00 ff ff 00 00 "
    "00 ff 00 ff 00 00 ff ff "
    "ff 00 ff ff 40 00 ff ff "
    "ff 02 11 76 00 00 00 00"
)

MODEL_DIRECT_XY = frozenset({0x10})


@dataclass
class DpiSettings:
    """Feature Report 0x04: DPI stages, colors, and sensor toggles.

    Supports both:
      * PAW3311 table encoding (e.g. model 0x55) where y_byte selects 0/1.
      * Direct dual-axis X/Y register encoding (Amazon Basics Pro 8000,
        model 0x10) where byte[8+i] is X, byte[16+i] is Y, byte[6] bit i is
        the X 2x multiplier, and byte[7] bit i is the Y 2x multiplier.
    """

    profile: int = 1
    lift_off_distance: int = 0
    angle_snap: bool = False
    motion_sync: bool = False
    ripple_control: bool = True
    active_stages: int = 0x3F
    current_stage: int = 2
    dpi: list[int] = field(default_factory=lambda: [800, 1200, 1600, 2400, 5000, 8000, 0, 0])
    colors: list[tuple[int, int, int]] = field(default_factory=lambda: list(DEFAULT_STAGE_COLORS))
    indicator: int = 2
    triple_mask: int = 0x20
    _raw_stages: list[tuple[int, int, bool]] | None = field(default=None, repr=False, compare=False)
    _raw_tail: bytes = field(default=b"\x00\x00\x00\x00", repr=False, compare=False)
    _model_id: int | None = field(default=None, repr=False, compare=False)

    @property
    def is_direct_xy(self) -> bool:
        """True if this report uses direct X/Y axis register bytes (model 0x10)."""
        if self._model_id in MODEL_DIRECT_XY:
            return True
        if self._raw_stages:
            return any(yb >= 2 for _, yb, _ in self._raw_stages)
        return False

    def stage_raw(self, stage: int) -> tuple[int, int, bool, bool]:
        """Return (x_raw, y_raw, x_2x, y_2x) for 1-based stage."""
        idx = self._stage_index(stage)
        if self._raw_stages is not None:
            xb, yb, x2 = self._raw_stages[idx]
        else:
            xb, yb, x2 = dpi_to_bytes(self.dpi[idx])
        y2 = bool((self.triple_mask >> idx) & 1)
        return (xb, yb, x2, y2)

    def set_stage_raw(
        self,
        stage: int,
        x_raw: int,
        y_raw: int,
        x_2x: bool = False,
        y_2x: bool | None = None,
    ) -> None:
        """Set direct X/Y register bytes with safety guard against zero axes."""
        idx = self._stage_index(stage)
        xb = _byte(x_raw, "x_raw")
        yb = _byte(y_raw, "y_raw")
        if self.stage_enabled(stage):
            _require(xb > 0, f"SAFETY BLOCK: X-axis register for enabled stage {stage} cannot be 0")
            _require(yb > 0, f"SAFETY BLOCK: Y-axis register for enabled stage {stage} cannot be 0")
        if y_2x is None:
            y_2x = x_2x
        if self._raw_stages is None:
            self._raw_stages = [dpi_to_bytes(v) for v in self.dpi]
        self._raw_stages[idx] = (xb, yb, bool(x_2x))
        if y_2x:
            self.triple_mask |= 1 << idx
        else:
            self.triple_mask &= ~(1 << idx)
        self.dpi[idx] = bytes_to_dpi(xb, yb, bool(x_2x), model_id=self._model_id)

    def stage_estimate_dpi(self, stage: int) -> int | None:
        """Approximate DPI estimate for display on uncalibrated direct-XY sensors."""
        xb, yb, x2, _ = self.stage_raw(stage)
        if xb == 0 and yb == 0:
            return 0
        if not self.is_direct_xy:
            return self.stage_dpi(stage)
        # Rough linear reference anchored near 0x14 (20) ~= 800 DPI.
        # Returned as an estimate only; never used for writes.
        est = xb * 40 * (2 if x2 else 1)
        return est

    @staticmethod
    def _stage_index(stage: int) -> int:
        _require(1 <= int(stage) <= MAX_DPI_STAGES, f"stage must be 1..{MAX_DPI_STAGES} (got {stage!r})")
        return int(stage) - 1

    def stage_dpi(self, stage: int) -> int:
        return self.dpi[self._stage_index(stage)]

    def set_stage_dpi(self, stage: int, value: int, enforce_rated_max: bool = False) -> None:
        index = self._stage_index(stage)
        val = int(value)
        if val != 0:
            max_dpi = ABPRO_DPI_MAX if enforce_rated_max else HW_DPI_MAX
            _require(
                HW_DPI_MIN <= val <= max_dpi,
                f"DPI must be {HW_DPI_MIN}..{max_dpi} (got {val})",
            )
        self.dpi[index] = val
        if self._raw_stages is not None:
            self._raw_stages[index] = dpi_to_bytes(val)

    def stage_enabled(self, stage: int) -> bool:
        return bool(self.active_stages & (1 << self._stage_index(stage)))

    def set_stage_enabled(self, stage: int, enabled: bool) -> None:
        bit = 1 << self._stage_index(stage)
        new_mask = (self.active_stages | bit) if enabled else (self.active_stages & ~bit)
        _require(new_mask != 0, "At least one DPI stage must remain enabled")
        self.active_stages = new_mask

    def stage_color(self, stage: int) -> tuple[int, int, int]:
        return tuple(self.colors[self._stage_index(stage)])

    def set_stage_color(self, stage: int, rgb) -> None:
        self.colors[self._stage_index(stage)] = _rgb(rgb)

    def build(self, wire_len: int = DPI_LENGTH) -> bytearray:
        _require(self.lift_off_distance in LIFT_OFF_DISTANCES, f"Invalid LOD: {self.lift_off_distance}")
        _require(1 <= self.current_stage <= MAX_DPI_STAGES, f"Invalid current stage: {self.current_stage}")
        _require(self.active_stages != 0, "At least one DPI stage must be enabled")
        buf = bytearray(DPI_LENGTH)
        buf[0] = RID_DPI
        buf[1] = DPI_LENGTH
        buf[2] = _byte(self.profile, "profile")
        buf[3] = ((self.lift_off_distance & 0x0F) << 4) | (0x01 if self.angle_snap else 0x00)
        buf[4] = (0x10 if self.motion_sync else 0x00) | (0x01 if self.ripple_control else 0x00)
        buf[5] = _byte(self.active_stages, "active_stages")
        double_mask = 0
        for idx in range(MAX_DPI_STAGES):
            if self._raw_stages is not None:
                xb, yb, dbl = self._raw_stages[idx]
            else:
                xb, yb, dbl = dpi_to_bytes(self.dpi[idx])
            if self.is_direct_xy and (self.active_stages & (1 << idx)):
                _require(xb > 0 and yb > 0, f"SAFETY BLOCK: Enabled stage {idx + 1} has zero X or Y DPI register")
            buf[DPI_X_OFFSET + idx] = xb
            buf[DPI_Y_OFFSET + idx] = yb
            if dbl:
                double_mask |= 1 << idx
        buf[DPI_DOUBLE_MASK_OFFSET] = double_mask
        buf[DPI_TRIPLE_MASK_OFFSET] = _byte(self.triple_mask, "triple_mask")
        buf[DPI_STAGE_INDEX_OFFSET] = _byte(self.current_stage, "current_stage")
        for idx in range(MAX_DPI_STAGES):
            base = DPI_COLOR_OFFSET + 3 * idx
            buf[base : base + 3] = bytes(_rgb(self.colors[idx]))
        buf[DPI_INDICATOR_OFFSET] = _byte(self.indicator, "indicator")
        _put_u16_be(buf, DPI_CHECKSUM_OFFSET, checksum16(buf, 3, DPI_CHECKSUM_OFFSET))
        tail = self._raw_tail[:4].ljust(4, b"\x00")
        buf[52:56] = tail
        if wire_len == 52:
            return buf[:52]
        return buf

    @classmethod
    def from_bytes(cls, buf: bytes | bytearray, verify: bool = True, model_id: int | None = None) -> "DpiSettings":
        raw = bytes(buf)
        _require(len(raw) in (52, DPI_LENGTH), f"DPI report must be 52 or {DPI_LENGTH} bytes, got {len(raw)}")
        if verify:
            expected = _u16_be(raw, DPI_CHECKSUM_OFFSET)
            actual = checksum16(raw, 3, DPI_CHECKSUM_OFFSET)
            if expected != actual:
                raise ChecksumError(f"DPI checksum mismatch: device={expected:#06x} computed={actual:#06x}")
        dpi, colors, raw_stages = [], [], []
        for idx in range(MAX_DPI_STAGES):
            xb = raw[DPI_X_OFFSET + idx]
            yb = raw[DPI_Y_OFFSET + idx]
            dbl = bool((raw[DPI_DOUBLE_MASK_OFFSET] >> idx) & 1)
            raw_stages.append((xb, yb, dbl))
            dpi.append(bytes_to_dpi(xb, yb, dbl, model_id=model_id))
            base = DPI_COLOR_OFFSET + 3 * idx
            colors.append((raw[base], raw[base + 1], raw[base + 2]))
        lift = raw[3] >> 4
        return cls(
            profile=raw[2],
            lift_off_distance=lift if lift in LIFT_OFF_DISTANCES else 0,
            angle_snap=(raw[3] & 0x0F) == 0x01,
            motion_sync=(raw[4] >> 4) == 0x01,
            ripple_control=(raw[4] & 0x0F) == 0x01,
            active_stages=raw[5],
            current_stage=raw[DPI_STAGE_INDEX_OFFSET],
            dpi=dpi,
            colors=colors,
            indicator=raw[DPI_INDICATOR_OFFSET],
            triple_mask=raw[DPI_TRIPLE_MASK_OFFSET],
            _raw_stages=raw_stages,
            _raw_tail=raw[52:56],
            _model_id=model_id,
        )

    def as_dict(self) -> dict:
        stages = []
        for i in range(MAX_DPI_STAGES):
            s = i + 1
            xb, yb, x2, y2 = self.stage_raw(s)
            stages.append({
                "stage": s,
                "enabled": self.stage_enabled(s),
                "dpi": self.dpi[i],
                "x_raw": xb,
                "y_raw": yb,
                "x_2x": x2,
                "y_2x": y2,
                "color": f"#{self.colors[i][0]:02x}{self.colors[i][1]:02x}{self.colors[i][2]:02x}",
            })
        return {
            "profile": self.profile,
            "encoding": "direct-xy" if self.is_direct_xy else "paw3311",
            "lift_off_distance": self.lift_off_distance,
            "angle_snap": self.angle_snap,
            "motion_sync": self.motion_sync,
            "ripple_control": self.ripple_control,
            "active_stages": self.active_stages,
            "current_stage": self.current_stage,
            "stages": stages,
            "indicator": self.indicator,
            "indicator_name": DPI_INDICATOR_EFFECTS.get(self.indicator, f"unknown({self.indicator})"),
        }


# --------------------------------------------------- Report 0x05: Lighting

LIGHT_MODES = {
    "off": 0x00,
    "steady": 0x01,
    "breathing": 0x02,
    "neon": 0x03,
    "rainbow": 0x04,
    "steady-dpi": 0x05,
    "breathing-dpi": 0x06,
    "oem-mode-7": 0x07,
}
MODE_BY_VALUE = {v: k for k, v in LIGHT_MODES.items()}

BRIGHTNESS_MIN, BRIGHTNESS_MAX = 0, 8
LED_SPEED_MIN, LED_SPEED_MAX = 1, 5
DEEP_SLEEP_MIN, DEEP_SLEEP_MAX = 0, 60
SLEEP_CHOICES = tuple(step / 2 for step in range(1, 61))  # 0.5..30.0 min
DEBOUNCE_CHOICES = (0,) + tuple(range(4, 51, 2))          # 0 (fw default) or 4..50 ms

LIGHT_MODE_OFFSET = 3
LIGHT_DEEP_LED_OFFSET = 4
LIGHT_DEEP_BRIGHT_OFFSET = 5
LIGHT_RGB_OFFSET = 6
LIGHT_SLEEP_OFFSET = 9
LIGHT_DEBOUNCE_OFFSET = 10
LIGHT_CHECKSUM_OFFSET = 11


@dataclass
class LightingSettings:
    """Feature Report 0x05: LED mode, color, brightness, speed, sleep & debounce."""

    profile: int = 1
    mode: int = LIGHT_MODES["off"]
    led_speed: int = 3
    brightness: int = 8
    deep_sleep: int = 10
    rgb: tuple[int, int, int] = (0x00, 0xFF, 0x00)
    sleep: float = 0.5
    debounce: int = 8
    _raw_tail: bytes = field(default=b"\x00\x00", repr=False, compare=False)

    @property
    def mode_name(self) -> str:
        return MODE_BY_VALUE.get(self.mode, f"unknown({self.mode:#04x})")

    @property
    def sleep_byte(self) -> int:
        return int(round(self.sleep * 2))

    def build(self, wire_len: int = LIGHT_LENGTH) -> bytearray:
        _require(self.mode in MODE_BY_VALUE, f"unknown lighting mode {self.mode!r}")
        _require(LED_SPEED_MIN <= self.led_speed <= LED_SPEED_MAX, f"LED speed must be {LED_SPEED_MIN}..{LED_SPEED_MAX}")
        _require(BRIGHTNESS_MIN <= self.brightness <= BRIGHTNESS_MAX, f"brightness must be {BRIGHTNESS_MIN}..{BRIGHTNESS_MAX}")
        _require(DEEP_SLEEP_MIN <= self.deep_sleep <= DEEP_SLEEP_MAX, f"deep sleep must be {DEEP_SLEEP_MIN}..{DEEP_SLEEP_MAX} min")
        _require(self.sleep in SLEEP_CHOICES, f"sleep must be 0.5..30.0 min in 0.5 steps (got {self.sleep!r})")
        _require(self.debounce in DEBOUNCE_CHOICES, f"debounce must be 4..50 ms in 2 ms steps (got {self.debounce!r})")

        r, g, b = _rgb(self.rgb)
        buf = bytearray(LIGHT_LENGTH)
        buf[0] = RID_LIGHT
        buf[1] = LIGHT_LENGTH
        buf[2] = _byte(self.profile, "profile")
        buf[LIGHT_MODE_OFFSET] = (self.mode & 0x0F) << 4
        # Firmware stores inverted speed: 5 (fastest) -> 1, 1 (slowest) -> 5
        speed_wire = (LED_SPEED_MAX + 1) - self.led_speed
        buf[LIGHT_DEEP_LED_OFFSET] = (self.deep_sleep & 0xF0) | (speed_wire & 0x0F)
        buf[LIGHT_DEEP_BRIGHT_OFFSET] = ((self.deep_sleep & 0x0F) << 4) | (self.brightness & 0x0F)
        buf[LIGHT_RGB_OFFSET : LIGHT_RGB_OFFSET + 3] = bytes((r, g, b))
        buf[LIGHT_SLEEP_OFFSET] = self.sleep_byte
        buf[LIGHT_DEBOUNCE_OFFSET] = self.debounce // 2
        _put_u16_be(buf, LIGHT_CHECKSUM_OFFSET, checksum16(buf, 3, LIGHT_CHECKSUM_OFFSET))
        buf[13:15] = self._raw_tail[:2].ljust(2, b"\x00")
        if wire_len == 13:
            return buf[:13]
        return buf

    @classmethod
    def from_bytes(cls, buf: bytes | bytearray, verify: bool = True) -> "LightingSettings":
        raw = bytes(buf)
        _require(len(raw) in (13, LIGHT_LENGTH), f"Lighting report must be 13 or {LIGHT_LENGTH} bytes, got {len(raw)}")
        if verify:
            expected = _u16_be(raw, LIGHT_CHECKSUM_OFFSET)
            actual = checksum16(raw, 3, LIGHT_CHECKSUM_OFFSET)
            if expected != actual:
                raise ChecksumError(f"Lighting checksum mismatch: device={expected:#06x} computed={actual:#06x}")
        mode = (raw[LIGHT_MODE_OFFSET] >> 4) & 0x0F
        speed_wire = raw[LIGHT_DEEP_LED_OFFSET] & 0x0F
        speed = max(LED_SPEED_MIN, min(LED_SPEED_MAX, (LED_SPEED_MAX + 1) - speed_wire))
        brightness = max(BRIGHTNESS_MIN, min(BRIGHTNESS_MAX, raw[LIGHT_DEEP_BRIGHT_OFFSET] & 0x0F))
        deep_sleep = (raw[LIGHT_DEEP_LED_OFFSET] & 0xF0) | ((raw[LIGHT_DEEP_BRIGHT_OFFSET] >> 4) & 0x0F)
        if not (DEEP_SLEEP_MIN <= deep_sleep <= DEEP_SLEEP_MAX):
            deep_sleep = 0
        sb = raw[LIGHT_SLEEP_OFFSET]
        sleep_val = SLEEP_CHOICES[sb - 1] if 1 <= sb <= len(SLEEP_CHOICES) else SLEEP_CHOICES[0]
        debounce_val = raw[LIGHT_DEBOUNCE_OFFSET] * 2
        if debounce_val not in DEBOUNCE_CHOICES:
            debounce_val = 0
        return cls(
            profile=raw[2],
            mode=mode,
            led_speed=speed,
            brightness=brightness,
            deep_sleep=deep_sleep,
            rgb=(raw[LIGHT_RGB_OFFSET], raw[LIGHT_RGB_OFFSET + 1], raw[LIGHT_RGB_OFFSET + 2]),
            sleep=sleep_val,
            debounce=debounce_val,
            _raw_tail=raw[13:15],
        )

    def as_dict(self) -> dict:
        r, g, b = self.rgb
        return {
            "profile": self.profile,
            "mode": self.mode_name,
            "rgb": f"#{r:02x}{g:02x}{b:02x}",
            "brightness": self.brightness,
            "speed": self.led_speed,
            "sleep_minutes": self.sleep,
            "deep_sleep_minutes": self.deep_sleep,
            "debounce_ms": self.debounce,
        }


# --------------------------------------------------- Report 0x06: Polling

POLL_BY_BYTE = {0x08: 125, 0x04: 250, 0x02: 500, 0x01: 1000}
BYTE_BY_POLL = {hz: b for b, hz in POLL_BY_BYTE.items()}
POLL_RATES = (125, 250, 500, 1000)
POLL_RATE_OFFSET = 3
POLL_INVERSE_OFFSET = 4


@dataclass
class PollingRate:
    """Feature Report 0x06: USB/2.4 GHz polling rate."""

    profile: int = 1
    hz: int = 1000

    def build(self) -> bytearray:
        _require(self.hz in BYTE_BY_POLL, f"Polling rate must be one of {POLL_RATES} (got {self.hz!r})")
        rate_byte = BYTE_BY_POLL[self.hz]
        buf = bytearray(POLL_LENGTH)
        buf[0] = RID_POLL
        buf[1] = POLL_LENGTH
        buf[2] = _byte(self.profile, "profile")
        buf[POLL_RATE_OFFSET] = rate_byte
        buf[POLL_INVERSE_OFFSET] = (~rate_byte) & 0xFF
        return buf

    @classmethod
    def from_bytes(cls, buf: bytes | bytearray) -> "PollingRate":
        raw = bytes(buf)
        _require(len(raw) == POLL_LENGTH, f"Polling report must be {POLL_LENGTH} bytes, got {len(raw)}")
        rate = raw[POLL_RATE_OFFSET]
        if rate not in POLL_BY_BYTE:
            raise ProtocolError(f"Unsupported polling-rate byte {rate:#04x}")
        return cls(profile=raw[2], hz=POLL_BY_BYTE[rate])

    def as_dict(self) -> dict:
        return {"profile": self.profile, "hz": self.hz}


# --------------------------------------------------- Report 0x08: Buttons

FIRMWARE_ACTIONS = {
    0x01: "disabled",
    0x02: "left-click",
    0x03: "right-click",
    0x04: "middle-click",
    0x05: "backward",
    0x06: "forward",
    0x07: "double-click",
    0x08: "fire",
    0x09: "scroll-up",
    0x0A: "scroll-down",
    0x0B: "scroll-left",
    0x0C: "scroll-right",
    0x0D: "dpi-cycle",
    0x0E: "dpi-plus",
    0x0F: "dpi-minus",
    0x10: "easy-aim",
    0x11: "keyboard-key",
    0x12: "macro",
    0x15: "media-player",
    0x16: "previous-track",
    0x17: "next-track",
    0x18: "play-pause",
    0x19: "stop",
    0x1A: "mute",
    0x1B: "volume-up",
    0x1C: "volume-down",
    0x1D: "calculator",
    0x1E: "email",
    0x20: "browser-forward",
    0x21: "browser-backward",
    0x22: "browser-stop",
    0x23: "my-computer",
    0x24: "browser-refresh",
    0x25: "browser-home",
    0x26: "browser-search",
    0x34: "profile-cycle",
    0x35: "profile-up",
    0x36: "profile-down",
    0x3C: "mode-key",
    0x40: "polling-rate-cycle",
}
ACTION_BY_NAME = {name: code for code, name in FIRMWARE_ACTIONS.items()}

BUTTON_SLOTS = 18
BUTTON_CHECKSUM_OFFSET = 57
BUTTON_NAMES = {
    1: "Left click",
    2: "Right click",
    3: "Middle click (wheel)",
    4: "DPI cycle",
    5: "Slot 5 (protected)",
    6: "Slot 6",
    7: "Side forward",
    8: "Side backward",
    11: "Side wheel click",
    15: "Side wheel up",
    16: "Side wheel down",
    17: "Scroll wheel up",
    18: "Scroll wheel down",
}
for _slot in range(1, BUTTON_SLOTS + 1):
    BUTTON_NAMES.setdefault(_slot, f"Slot {_slot}")
READ_ONLY_SLOTS = frozenset({5})


@dataclass
class ButtonBinding:
    action: int = 0x01
    param1: int = 0x00
    param2: int = 0x00

    @property
    def name(self) -> str:
        return FIRMWARE_ACTIONS.get(self.action, f"unknown({self.action:#04x})")


@dataclass
class ButtonMap:
    """Feature Report 0x08: 18 button slots (3 bytes each) + 16-bit BE checksum."""

    profile: int = 1
    slots: list[ButtonBinding] = field(default_factory=lambda: [ButtonBinding() for _ in range(BUTTON_SLOTS)])

    def get(self, slot: int) -> ButtonBinding:
        _require(1 <= slot <= BUTTON_SLOTS, f"slot must be 1..{BUTTON_SLOTS}")
        return self.slots[slot - 1]

    def set(self, slot: int, action: int | str, param1: int = 0, param2: int = 0) -> None:
        _require(1 <= slot <= BUTTON_SLOTS, f"slot must be 1..{BUTTON_SLOTS}")
        _require(slot not in READ_ONLY_SLOTS, f"Slot {slot} ({BUTTON_NAMES[slot]}) is read-only for safety")
        if isinstance(action, str):
            _require(action in ACTION_BY_NAME, f"Unknown button action {action!r}")
            code = ACTION_BY_NAME[action]
        else:
            code = _byte(action, "button action")
        self.slots[slot - 1] = ButtonBinding(code, _byte(param1, "param1"), _byte(param2, "param2"))

    def has_left_click(self) -> bool:
        return any(b.action == 0x02 for b in self.slots)

    def build(self) -> bytearray:
        _require(len(self.slots) == BUTTON_SLOTS, f"ButtonMap must have {BUTTON_SLOTS} slots")
        _require(
            self.has_left_click(),
            "SAFETY BLOCK: Refusing to write button map without at least one 'left-click' binding!",
        )
        buf = bytearray(BUTTON_LENGTH)
        buf[0] = RID_BUTTONS
        buf[1] = BUTTON_LENGTH
        buf[2] = _byte(self.profile, "profile")
        for idx, binding in enumerate(self.slots):
            off = 3 + 3 * idx
            buf[off] = _byte(binding.action, "action")
            buf[off + 1] = _byte(binding.param1, "param1")
            buf[off + 2] = _byte(binding.param2, "param2")
        _put_u16_be(buf, BUTTON_CHECKSUM_OFFSET, checksum16(buf, 3, BUTTON_CHECKSUM_OFFSET))
        return buf

    @classmethod
    def from_bytes(cls, buf: bytes | bytearray, verify: bool = True) -> "ButtonMap":
        raw = bytes(buf)
        _require(len(raw) == BUTTON_LENGTH, f"Button report must be {BUTTON_LENGTH} bytes, got {len(raw)}")
        if verify:
            expected = _u16_be(raw, BUTTON_CHECKSUM_OFFSET)
            actual = checksum16(raw, 3, BUTTON_CHECKSUM_OFFSET)
            if expected != actual:
                raise ChecksumError(f"Button checksum mismatch: device={expected:#06x} computed={actual:#06x}")
        slots = []
        for idx in range(BUTTON_SLOTS):
            off = 3 + 3 * idx
            slots.append(ButtonBinding(raw[off], raw[off + 1], raw[off + 2]))
        return cls(profile=raw[2], slots=slots)

    def as_dict(self) -> dict:
        return {
            "profile": self.profile,
            "slots": [
                {
                    "slot": idx + 1,
                    "label": BUTTON_NAMES[idx + 1],
                    "action": b.name,
                    "code": f"{b.action:#04x}",
                    "param1": b.param1,
                    "param2": b.param2,
                }
                for idx, b in enumerate(self.slots)
            ],
        }


# --------------------------------------------------- Report 0x0B & 0x0C

@dataclass
class VersionInfo:
    model_id: int
    version_byte: int
    raw: bytes

    def as_dict(self) -> dict:
        return {
            "model_id": f"{self.model_id:#04x}",
            "version_byte": f"{self.version_byte:#04x}",
            "raw": self.raw.hex(" "),
        }

    @classmethod
    def from_bytes(cls, buf: bytes | bytearray) -> "VersionInfo":
        raw = bytes(buf)
        _require(len(raw) >= 4, "Version report too short")
        return cls(model_id=raw[2], version_byte=raw[3], raw=raw)


@dataclass
class ProfileInfo:
    current: int
    maximum: int

    @classmethod
    def from_bytes(cls, buf: bytes | bytearray, verify: bool = True) -> "ProfileInfo":
        raw = bytes(buf)
        _require(len(raw) in (PROFILE_SET_WIRED_LEN, PROFILE_SET_LENGTH), f"Invalid profile report length {len(raw)}")
        if verify:
            for val_off, chk_off, label in ((2, 3, "current"), (4, 5, "max")):
                exp = (~raw[val_off]) & 0xFF
                if exp != raw[chk_off]:
                    raise ChecksumError(f"Profile {label} complement mismatch: {raw[chk_off]:#04x} != {exp:#04x}")
        return cls(current=raw[2], maximum=raw[4])


# --------------------------------------------------- Read Handshake 0xA0

def build_read_request(report_id: int, parameter: int | None = None) -> bytearray:
    """Build the 8-byte 0xA0 permission request packet."""
    _require(report_id in READ_GRANT_LENGTH, f"Report {report_id:#04x} has no defined read handshake")
    param = GRANT_PARAMETER_DEFAULT.get(report_id, 0x01) if parameter is None else parameter
    buf = bytearray(READ_LENGTH)
    buf[0] = RID_READ
    buf[1] = report_id & 0xFF
    buf[2] = READ_GRANT_LENGTH[report_id] & 0xFF
    buf[3] = 0x00
    buf[4] = _byte(param, "grant parameter")
    return buf


# --------------------------------------------------- Input Report 0x03

BATTERY_STATES = {
    0x01: "discharging",
    0x02: "full",
    0x03: "charging",
}


@dataclass
class MouseEvent:
    kind: str
    model_id: int
    code: int
    v0: int
    v1: int
    raw: bytes
    detail: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "kind": self.kind,
            "model_id": f"{self.model_id:#04x}",
            "code": f"{self.code:#04x}",
            "v0": self.v0,
            "v1": self.v1,
            "detail": self.detail,
        }


def decode_event(data: bytes | bytearray) -> MouseEvent | None:
    """Decode an interrupt-IN report 0x03 status event."""
    if not data or len(data) < 5 or data[0] != RID_EVENT:
        return None
    model_id, code, v0, v1 = data[1], data[2], data[3], data[4]
    if code == 0x10:
        return MouseEvent("dpi-stage", model_id, code, v0, v1, bytes(data), {"stage": v0})
    if code == 0x20:
        return MouseEvent("polling-rate", model_id, code, v0, v1, bytes(data), {"rate_code": v0})
    if code == 0x40:
        state = BATTERY_STATES.get(v0, f"state-{v0:#04x}")
        if model_id == 0x10 and 0 <= v1 <= 10:
            # Amazon Basics Pro 8000 (ABKY-M610, model 0x10) reports battery
            # on a 0..10 decile scale (verified against Android Bluetooth:
            # 0x09 == 90%, 0x05 == 50%).
            percent = v1 * 10
        elif 0 <= v1 <= 100:
            percent = v1
        else:
            percent = None
        return MouseEvent(
            "battery",
            model_id,
            code,
            v0,
            v1,
            bytes(data),
            {"state": state, "percent": percent, "raw_level": v1},
        )
    if code == 0x50:
        return MouseEvent("ack", model_id, code, v0, v1, bytes(data), {"ok": v0 == 0})
    if code == 0x60:
        return MouseEvent("battery-tenths", model_id, code, v0, v1, bytes(data), {"level": v0})
    if code == 0x70:
        mode_val = v0 >> 4
        return MouseEvent(
            "light-mode",
            model_id,
            code,
            v0,
            v1,
            bytes(data),
            {"mode": MODE_BY_VALUE.get(mode_val, f"unknown({mode_val:#04x})")},
        )
    return MouseEvent("other", model_id, code, v0, v1, bytes(data), {})
