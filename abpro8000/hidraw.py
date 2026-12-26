"""Pure-stdlib Linux hidraw transport and report-descriptor auto-discovery.

Uses the standard kernel ioctls from <linux/hidraw.h> without requiring hidapi,
libusb, or third-party Python packages:

    HIDIOCSFEATURE(len) = _IOC(_IOC_READ|_IOC_WRITE, 'H', 0x06, len)
    HIDIOCGFEATURE(len) = _IOC(_IOC_READ|_IOC_WRITE, 'H', 0x07, len)

Always locates /dev/hidrawN dynamically by inspecting VID/PID and the HID
report descriptor rather than hardcoding a device index.
"""

from __future__ import annotations

import array
import errno
import fcntl
import glob
import os
import select
from dataclasses import dataclass, field

__all__ = [
    "HIDIOCGFEATURE",
    "HIDIOCSFEATURE",
    "HidrawError",
    "HidrawNode",
    "HidrawDevice",
    "AltConnection",
    "describe_error",
    "parse_report_lengths",
    "feature_lengths",
    "input_lengths",
    "enumerate_hidraw",
    "scan_alternative_connections",
    "find_mouse_node",
]

VENDOR_ID = 0x1D57
KNOWN_PIDS = {
    0xFA60: "2.4 GHz wireless receiver",
    0xFA61: "USB-C wired mode (AMAZON BASICS ABKY-M610)",
    0xFA65: "2.4 GHz wireless receiver (alt)",
    0xFA55: "USB-C wired mode (alt)",
}
BUS_NAMES = {
    0x0003: "USB",
    0x0005: "Bluetooth",
    0x0018: "I2C",
}

_IOC_READ = 2
_IOC_WRITE = 1


def _ioc(direction: int, typ: str, nr: int, size: int) -> int:
    return (direction << 30) | (size << 16) | (ord(typ) << 8) | nr


def HIDIOCSFEATURE(size: int) -> int:
    """ioctl code for writing a feature report of ``size`` bytes (incl. ID)."""
    return _ioc(_IOC_READ | _IOC_WRITE, "H", 0x06, size)


def HIDIOCGFEATURE(size: int) -> int:
    """ioctl code for reading a feature report of ``size`` bytes (incl. ID)."""
    return _ioc(_IOC_READ | _IOC_WRITE, "H", 0x07, size)


class HidrawError(OSError):
    """Error opening or communicating with a /dev/hidraw node."""


def describe_error(exc: OSError, path: str) -> str:
    if exc.errno in (errno.EACCES, errno.EPERM):
        return (
            f"Permission denied opening {path}. Install the udev rule with "
            f"`./install.sh` (or run `sudo cp udev/70-amazon-basics-pro-8000.rules "
            f"/etc/udev/rules.d/ && sudo udevadm control --reload-rules && "
            f"sudo udevadm trigger --subsystem-match=hidraw`), then replug the receiver."
        )
    if exc.errno == errno.EPIPE:
        return f"{path}: control endpoint stalled (EPIPE) — mouse may be asleep or disconnected"
    if exc.errno == errno.EINVAL:
        return f"{path}: kernel rejected report (EINVAL) — report ID or length mismatch"
    if exc.errno in (errno.ENODEV, errno.ENOENT):
        return f"{path}: device disappeared (unplugged)"
    return f"{path}: {exc.strerror or exc}"


# --------------------------------------------------------- descriptor parsing

_TAG_REPORT_ID = 0x84
_TAG_REPORT_SIZE = 0x74
_TAG_REPORT_COUNT = 0x94
_MAIN_ITEMS = {0x80: "input", 0x90: "output", 0xB0: "feature"}


def parse_report_lengths(descriptor: bytes) -> dict[int, dict[str, int]]:
    """Parse a raw HID report descriptor into per-report payload lengths."""
    out: dict[int, dict[str, int]] = {}
    rid = 0
    size = 0
    count = 0
    i = 0
    end = len(descriptor)
    while i < end:
        b = descriptor[i]
        if b == 0xFE:  # long item
            if i + 1 >= end:
                break
            i += 2 + descriptor[i + 1]
            continue
        tag = b & 0xFC
        blen = b & 0x03
        blen = 4 if blen == 3 else blen
        data = int.from_bytes(descriptor[i + 1 : i + 1 + blen], "little") if blen else 0
        if tag == _TAG_REPORT_ID:
            rid = data
        elif tag == _TAG_REPORT_SIZE:
            size = data
        elif tag == _TAG_REPORT_COUNT:
            count = data
        elif tag in _MAIN_ITEMS:
            kind = _MAIN_ITEMS[tag]
            slot = out.setdefault(rid, {})
            slot[kind] = slot.get(kind, 0) + (size * count + 7) // 8
        i += 1 + blen
    return out


def feature_lengths(descriptor: bytes) -> dict[int, int]:
    """Return ``{report_id: feature_payload_bytes}`` (excluding report ID byte)."""
    return {
        rid: kinds["feature"]
        for rid, kinds in parse_report_lengths(descriptor).items()
        if kinds.get("feature")
    }


def input_lengths(descriptor: bytes) -> dict[int, int]:
    """Return ``{report_id: input_payload_bytes}`` (excluding report ID byte)."""
    return {
        rid: kinds["input"]
        for rid, kinds in parse_report_lengths(descriptor).items()
        if kinds.get("input")
    }


# --------------------------------------------------------------- enumeration

def _read_uevent(sys_dir: str) -> dict[str, str]:
    info: dict[str, str] = {}
    uevent = os.path.join(sys_dir, "device", "uevent")
    try:
        with open(uevent, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if "=" in line:
                    k, v = line.strip().split("=", 1)
                    info[k] = v
    except OSError:
        pass
    return info


def _sysfs_interface(sys_dir: str) -> int | None:
    probe = os.path.realpath(os.path.join(sys_dir, "device"))
    for _ in range(6):
        probe = os.path.dirname(probe)
        if probe in ("", "/", "/sys"):
            return None
        candidate = os.path.join(probe, "bInterfaceNumber")
        if os.path.exists(candidate):
            try:
                with open(candidate, "r", encoding="utf-8") as fh:
                    return int(fh.read().strip(), 16)
            except (OSError, ValueError):
                return None
    return None


@dataclass
class HidrawNode:
    """Metadata for a single /dev/hidrawN interface."""

    path: str
    vid: int
    pid: int
    bus: int = 0
    name: str = ""
    phys: str = ""
    interface: int | None = None
    descriptor: bytes = b""
    features: dict[int, int] = field(default_factory=dict)
    inputs: dict[int, int] = field(default_factory=dict)

    @property
    def bus_name(self) -> str:
        return BUS_NAMES.get(self.bus, f"bus-{self.bus:#06x}")

    @property
    def is_vendor_config(self) -> bool:
        """True if this node exposes the vendor feature-report collection."""
        return (
            0x04 in self.features
            and 0x05 in self.features
            and 0x06 in self.features
            and 0xA0 in self.features
        )

    @property
    def connection_mode(self) -> str:
        if self.vid == VENDOR_ID and self.pid in KNOWN_PIDS:
            return KNOWN_PIDS[self.pid]
        if self.bus == 0x0005:
            return f"Bluetooth ({self.vid:04x}:{self.pid:04x})"
        return f"{self.bus_name} ({self.vid:04x}:{self.pid:04x})"

    def summary(self) -> str:
        iface = f"if{self.interface}" if self.interface is not None else "if?"
        tag = " [CONFIG]" if self.is_vendor_config else ""
        return (
            f"{self.path}  {self.vid:04x}:{self.pid:04x}  {self.bus_name:9s}  {iface}  "
            f"desc={len(self.descriptor)}B  {self.name}{tag}"
        )


@dataclass
class AltConnection:
    """A candidate USB/Bluetooth/HID connection discovered during scanning."""

    path: str | None
    vid: int
    pid: int
    bus: str
    name: str
    kind: str  # "exact", "compatible", "same-vendor", "usb-mouse"
    configurable: bool
    note: str = ""

    def as_dict(self) -> dict:
        return {
            "path": self.path,
            "vid": f"{self.vid:04x}",
            "pid": f"{self.pid:04x}",
            "bus": self.bus,
            "name": self.name,
            "kind": self.kind,
            "configurable": self.configurable,
            "note": self.note,
        }


def enumerate_hidraw(vid: int | None = None, pid: int | None = None) -> list[HidrawNode]:
    """Discover all matching hidraw nodes via sysfs."""
    nodes: list[HidrawNode] = []
    for sys_dir in sorted(glob.glob("/sys/class/hidraw/hidraw*")):
        uevent = _read_uevent(sys_dir)
        hid_id = uevent.get("HID_ID", "")
        parts = hid_id.split(":")
        if len(parts) != 3:
            continue
        try:
            node_bus = int(parts[0], 16)
            node_vid = int(parts[1], 16)
            node_pid = int(parts[2], 16)
        except ValueError:
            continue
        if vid is not None and node_vid != vid:
            continue
        if pid is not None and node_pid != pid:
            continue

        dev_name = os.path.basename(sys_dir)
        dev_path = f"/dev/{dev_name}"
        desc = b""
        desc_path = os.path.join(sys_dir, "device", "report_descriptor")
        try:
            with open(desc_path, "rb") as fh:
                desc = fh.read()
        except OSError:
            pass

        nodes.append(
            HidrawNode(
                path=dev_path,
                vid=node_vid,
                pid=node_pid,
                bus=node_bus,
                name=uevent.get("HID_NAME", ""),
                phys=uevent.get("HID_PHYS", ""),
                interface=_sysfs_interface(sys_dir),
                descriptor=desc,
                features=feature_lengths(desc) if desc else {},
                inputs=input_lengths(desc) if desc else {},
            )
        )
    return nodes


def _read_sysfs_text(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def scan_alternative_connections() -> list[AltConnection]:
    """Scan all hidraw and USB sysfs nodes for exact or alternative connections."""
    found: list[AltConnection] = []
    seen_usb: set[tuple[int, int]] = set()

    # 1. Inspect every hidraw node (covers USB, Bluetooth, and virtual HID).
    for node in enumerate_hidraw():
        if node.vid == VENDOR_ID and node.pid in KNOWN_PIDS and node.is_vendor_config:
            found.append(
                AltConnection(
                    path=node.path,
                    vid=node.vid,
                    pid=node.pid,
                    bus=node.bus_name,
                    name=node.name or KNOWN_PIDS[node.pid],
                    kind="exact",
                    configurable=True,
                    note=f"Primary {KNOWN_PIDS[node.pid]} config interface",
                )
            )
            seen_usb.add((node.vid, node.pid))
        elif node.is_vendor_config:
            found.append(
                AltConnection(
                    path=node.path,
                    vid=node.vid,
                    pid=node.pid,
                    bus=node.bus_name,
                    name=node.name or "Compatible HID device",
                    kind="compatible",
                    configurable=True,
                    note="Exposes matching 0x04/0x05/0x06/0xA0 feature reports",
                )
            )
            seen_usb.add((node.vid, node.pid))
        elif node.vid == VENDOR_ID:
            found.append(
                AltConnection(
                    path=node.path,
                    vid=node.vid,
                    pid=node.pid,
                    bus=node.bus_name,
                    name=node.name or "1d57 device",
                    kind="same-vendor",
                    configurable=False,
                    note="Same vendor ID (non-config interface)",
                )
            )
            seen_usb.add((node.vid, node.pid))
        elif node.bus == 0x0005 and any(k in node.name.lower() for k in ("mouse", "amazon", "basics", "pro", "2.4g", "bt")):
            found.append(
                AltConnection(
                    path=node.path,
                    vid=node.vid,
                    pid=node.pid,
                    bus=node.bus_name,
                    name=node.name,
                    kind="usb-mouse",
                    configurable=False,
                    note="Bluetooth HID mouse (standard input only; config requires USB/2.4G)",
                )
            )

    # 2. Inspect raw USB sysfs devices for any 1d57 or receiver devices without hidraw yet.
    for dev_dir in sorted(glob.glob("/sys/bus/usb/devices/*")):
        vid_s = _read_sysfs_text(os.path.join(dev_dir, "idVendor"))
        pid_s = _read_sysfs_text(os.path.join(dev_dir, "idProduct"))
        if not vid_s or not pid_s:
            continue
        try:
            u_vid, u_pid = int(vid_s, 16), int(pid_s, 16)
        except ValueError:
            continue
        if (u_vid, u_pid) in seen_usb:
            continue
        prod = _read_sysfs_text(os.path.join(dev_dir, "product"))
        mfg = _read_sysfs_text(os.path.join(dev_dir, "manufacturer"))
        label = " ".join(x for x in (mfg, prod) if x) or f"USB {u_vid:04x}:{u_pid:04x}"
        lower = label.lower()
        if u_vid == VENDOR_ID:
            found.append(
                AltConnection(
                    path=None,
                    vid=u_vid,
                    pid=u_pid,
                    bus="USB",
                    name=label,
                    kind="same-vendor",
                    configurable=False,
                    note="USB device detected with vendor 1d57 but no config hidraw interface",
                )
            )
            seen_usb.add((u_vid, u_pid))
        elif any(k in lower for k in ("mouse", "2.4g", "receiver", "wireless mouse", "dongle", "amazon")):
            found.append(
                AltConnection(
                    path=None,
                    vid=u_vid,
                    pid=u_pid,
                    bus="USB",
                    name=label,
                    kind="usb-mouse",
                    configurable=False,
                    note="Alternative USB pointer/receiver detected (not 1d57 protocol)",
                )
            )
            seen_usb.add((u_vid, u_pid))

    order = {"exact": 0, "compatible": 1, "same-vendor": 2, "usb-mouse": 3}
    found.sort(key=lambda c: (order.get(c.kind, 9), c.vid, c.pid, c.path or ""))
    return found


def find_mouse_node(path_override: str | None = None) -> HidrawNode:
    """Locate the vendor configuration hidraw interface for the mouse."""
    if path_override:
        for node in enumerate_hidraw():
            if node.path == path_override:
                return node
        raise HidrawError(errno.ENOENT, f"No hidraw node found at {path_override}")

    all_nodes = enumerate_hidraw()
    exact = [n for n in all_nodes if n.vid == VENDOR_ID and n.pid in KNOWN_PIDS and n.is_vendor_config]
    if exact:
        # Prefer wired mode if both are present, otherwise 2.4 GHz dongle.
        exact.sort(key=lambda n: 0 if n.pid == 0xFA55 else 1)
        return exact[0]

    # Fallback: accept any alternative VID/PID/BT node exposing the same config fingerprint.
    compatible = [n for n in all_nodes if n.is_vendor_config]
    if compatible:
        return compatible[0]

    same_vendor = [n for n in all_nodes if n.vid == VENDOR_ID]
    if same_vendor:
        raise HidrawError(
            errno.ENOENT,
            "Found 1d57 device, but none expose the vendor config feature reports "
            "(0x04, 0x05, 0x06, 0xA0). Run `abpro8000-ctl scan` for details.",
        )
    raise HidrawError(
        errno.ENOENT,
        "Amazon Basics Pro 8000 receiver (1d57:fa60/fa65) or wired mouse (1d57:fa55) "
        "not found. Run `abpro8000-ctl scan` to check alternative USB/Bluetooth connections.",
    )


# --------------------------------------------------------------- device I/O

class HidrawDevice:
    """Context-managed handle to a /dev/hidrawN node."""

    def __init__(self, path: str, readonly: bool = False) -> None:
        self.path = path
        self.readonly = readonly
        self._fd: int | None = None

    def open(self) -> "HidrawDevice":
        if self._fd is not None:
            return self
        flags = (os.O_RDONLY if self.readonly else os.O_RDWR) | os.O_NONBLOCK
        try:
            self._fd = os.open(self.path, flags)
        except OSError as exc:
            raise HidrawError(exc.errno, describe_error(exc, self.path)) from exc
        return self

    def close(self) -> None:
        if self._fd is not None:
            try:
                os.close(self._fd)
            finally:
                self._fd = None

    def __enter__(self) -> "HidrawDevice":
        return self.open()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def _require_fd(self) -> int:
        if self._fd is None:
            raise HidrawError(errno.EBADF, f"{self.path} is not open")
        return self._fd

    def set_feature(self, data: bytes | bytearray) -> None:
        """Send a HID SET_FEATURE report (byte 0 must be report ID)."""
        if self.readonly:
            raise HidrawError(errno.EPERM, f"{self.path} opened read-only")
        fd = self._require_fd()
        buf = array.array("B", data)
        try:
            fcntl.ioctl(fd, HIDIOCSFEATURE(len(buf)), buf, True)
        except OSError as exc:
            raise HidrawError(exc.errno, describe_error(exc, self.path)) from exc

    def get_feature(self, report_id: int, size: int) -> bytes:
        """Read a HID GET_FEATURE report of ``size`` bytes (including ID)."""
        fd = self._require_fd()
        buf = array.array("B", [report_id & 0xFF] + [0] * (size - 1))
        try:
            fcntl.ioctl(fd, HIDIOCGFEATURE(len(buf)), buf, True)
        except OSError as exc:
            raise HidrawError(exc.errno, describe_error(exc, self.path)) from exc
        return buf.tobytes()

    def read_input(self, timeout_s: float = 1.0, max_bytes: int = 64) -> bytes | None:
        """Read one interrupt-IN report, returning None on timeout."""
        fd = self._require_fd()
        ready, _, _ = select.select([fd], [], [], max(0.0, timeout_s))
        if not ready:
            return None
        try:
            return os.read(fd, max_bytes)
        except BlockingIOError:
            return None
        except OSError as exc:
            raise HidrawError(exc.errno, describe_error(exc, self.path)) from exc
