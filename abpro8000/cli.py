"""Command-line interface (abpro8000-ctl) for Amazon Basics Pro 8000 Mouse."""

from __future__ import annotations

import argparse
import json
import sys
import time

from . import __version__
from .device import MouseSession
from .hidraw import KNOWN_PIDS, VENDOR_ID, HidrawError, enumerate_hidraw, scan_alternative_connections
from .profiles import list_profiles, load_profile, save_profile
from .protocol import (
    ABPRO_DPI_MAX,
    ABPRO_FACTORY_DPI_REPORT,
    ACTION_BY_NAME,
    BUTTON_NAMES,
    DEBOUNCE_CHOICES,
    DPI_INDICATOR_EFFECTS,
    LIGHT_MODES,
    LIFT_OFF_DISTANCES,
    POLL_RATES,
    ProtocolError,
    RID_BUTTONS,
    RID_DPI,
    RID_LIGHT,
    RID_POLL,
    RID_PROFILE_SET,
    RID_VERSION,
)


def _parse_hex_rgb(text: str) -> tuple[int, int, int]:
    s = text.strip().lstrip("#")
    if len(s) != 6:
        raise ValueError(f"Expected RRGGBB hex color, got {text!r}")
    return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))


def _print_json(obj) -> None:
    print(json.dumps(obj, indent=2))


def cmd_list(args: argparse.Namespace) -> int:
    nodes = enumerate_hidraw() if args.all else [
        n for n in enumerate_hidraw(vid=VENDOR_ID) if n.pid in KNOWN_PIDS
    ]
    if args.json:
        _print_json([
            {
                "path": n.path,
                "vid": f"{n.vid:04x}",
                "pid": f"{n.pid:04x}",
                "interface": n.interface,
                "name": n.name,
                "mode": n.connection_mode,
                "is_vendor_config": n.is_vendor_config,
                "feature_reports": {f"{k:#04x}": v for k, v in sorted(n.features.items())},
            }
            for n in nodes
        ])
        return 0
    if not nodes:
        print("No matching HID devices found.")
        return 1
    for n in nodes:
        print(n.summary())
        if n.is_vendor_config:
            rids = ", ".join(f"{k:#04x}({v}B)" for k, v in sorted(n.features.items()))
            print(f"    feature reports: {rids}")
    return 0


def cmd_scan(args: argparse.Namespace) -> int:
    """Scan USB, Bluetooth, and hidraw nodes for alternative mouse connections."""
    candidates = scan_alternative_connections()
    if args.json:
        _print_json([c.as_dict() for c in candidates])
        return 0
    if not candidates:
        print("No exact or alternative mouse/receiver connections found on USB or Bluetooth.")
        print("Tip: Plug in the 2.4 GHz dongle, connect via USB-C, or pair in Bluetooth mode.")
        return 1
    print(f"Found {len(candidates)} candidate connection(s):")
    for c in candidates:
        badge = "[CONFIGURABLE]" if c.configurable else f"[{c.kind.upper()}]"
        where = c.path or "(no hidraw)"
        print(f"  {badge:14s} {where:14s} {c.vid:04x}:{c.pid:04x}  {c.bus:9s}  {c.name}")
        if c.note:
            print(f"                 {c.note}")
        if c.configurable and c.path:
            print(f"                 -> connect: abpro8000-ctl -d {c.path} status")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    with MouseSession(args.device) as session:
        ver = None
        dpi = None
        light = None
        poll = None
        prof = None
        errors: dict[str, str] = {}

        for label, fn in (
            ("version", session.get_version),
            ("profile", lambda: session.get_profile_info(verify=not args.no_verify)),
            ("dpi", lambda: session.get_dpi(verify=not args.no_verify)),
            ("lighting", lambda: session.get_lighting(verify=not args.no_verify)),
            ("polling", session.get_polling),
        ):
            try:
                val = fn()
                if label == "version":
                    ver = val
                elif label == "profile":
                    prof = val
                elif label == "dpi":
                    dpi = val
                elif label == "lighting":
                    light = val
                elif label == "polling":
                    poll = val
            except (ProtocolError, HidrawError) as exc:
                errors[label] = str(exc)

        bat = session.probe_battery(timeout_s=args.battery_wait) if args.battery_wait > 0 else None

    if args.json:
        _print_json({
            "device": session.node.path,
            "mode": session.node.connection_mode,
            "version": ver.as_dict() if ver else None,
            "profile": {"current": prof.current, "maximum": prof.maximum} if prof else None,
            "battery": bat.detail if bat else None,
            "polling_hz": poll.hz if poll else None,
            "dpi": dpi.as_dict() if dpi else None,
            "lighting": light.as_dict() if light else None,
            "errors": errors,
        })
        return 0

    print(f"Device:   {session.node.path} ({session.node.connection_mode})")
    if ver:
        print(f"Model ID: {ver.model_id:#04x}  |  FW byte: {ver.version_byte:#04x}")
    if bat:
        pct = bat.detail.get("percent")
        pct_s = f"{pct}%" if pct is not None else "n/a"
        print(f"Battery:  {pct_s} ({bat.detail.get('state', 'unknown')})")
    elif session.node.pid in (0xFA61, 0xFA55):
        print("Battery:  USB-C wired / charging (firmware does not emit 0x03 wireless heartbeats)")
    else:
        print("Battery:  (no heartbeat received — move mouse briefly or pass --battery-wait 6)")
    if poll:
        print(f"Polling:  {poll.hz} Hz")
    if dpi:
        stages = []
        for s in range(1, 9):
            mark = "*" if s == dpi.current_stage else ""
            if dpi.stage_enabled(s):
                val = dpi.stage_dpi(s)
                if val > 0:
                    stages.append(f"S{s}={val}{mark}")
                elif dpi._raw_stages:
                    xb, yb, dbl = dpi._raw_stages[s - 1]
                    x2 = "x2" if dbl else ""
                    stages.append(f"S{s}=raw({xb:#04x}/{yb:#04x}{x2}){mark}")
        print(f"DPI:      active S{dpi.current_stage} | " + "  ".join(stages))
        print(f"Sensor:   LOD={dpi.lift_off_distance}  angle_snap={dpi.angle_snap}  ripple={dpi.ripple_control}")
    if light:
        r, g, b = light.rgb
        print(
            f"Lighting: mode={light.mode_name}  color=#{r:02x}{g:02x}{b:02x}  "
            f"brightness={light.brightness}/8  speed={light.led_speed}/5"
        )
        print(
            f"Power:    light_sleep={light.sleep}m  deep_sleep={light.deep_sleep}m  "
            f"debounce={light.debounce}ms"
        )
    if errors:
        print("\nRead warnings:")
        for k, msg in errors.items():
            print(f"  - {k}: {msg}")
    return 0


def cmd_dump(args: argparse.Namespace) -> int:
    """Safe read-only hex dump of standard feature reports for protocol verification."""
    reports = [
        ("version", RID_VERSION, 0x00),
        ("profile", RID_PROFILE_SET, 0x00),
        ("polling", RID_POLL, None),
        ("lighting", RID_LIGHT, None),
        ("dpi", RID_DPI, None),
        ("buttons", RID_BUTTONS, None),
    ]
    out: dict[str, str] = {}
    with MouseSession(args.device) as session:
        print(f"Read-only dump from {session.node.path} ({session.node.connection_mode}):")
        for name, rid, param in reports:
            try:
                raw = session.read_report(rid, parameter=param)
                hx = raw.hex(" ")
                out[name] = hx
                print(f"  {name:8s} ({rid:#04x}, {len(raw):2d}B): {hx}")
            except (ProtocolError, HidrawError) as exc:
                out[name] = f"ERROR: {exc}"
                print(f"  {name:8s} ({rid:#04x}): ERROR: {exc}")
    if args.json:
        _print_json(out)
    return 0


def cmd_watch(args: argparse.Namespace) -> int:
    with MouseSession(args.device, readonly=True) as session:
        print(f"Listening for live events on {session.node.path} (Ctrl+C to stop)...")
        deadline = time.monotonic() + args.seconds if args.seconds > 0 else None
        try:
            while deadline is None or time.monotonic() < deadline:
                data = session.dev.read_input(timeout_s=0.5)
                if not data:
                    continue
                from .protocol import decode_event
                evt = decode_event(data)
                if evt is None:
                    print(f"  raw: {data.hex(' ')}")
                elif args.json:
                    _print_json(evt.as_dict())
                else:
                    print(f"  [{evt.kind}] model={evt.model_id:#04x} detail={evt.detail} raw={data.hex(' ')}")
        except KeyboardInterrupt:
            print("\nStopped.")
    return 0


def cmd_polling(args: argparse.Namespace) -> int:
    with MouseSession(args.device) as session:
        if args.hz is None:
            p = session.get_polling()
            print(f"{p.hz} Hz")
            return 0
        ok = session.set_polling(args.hz, verify=not args.no_verify)
        print(f"Polling rate set to {args.hz} Hz ({'verified' if ok else 'sent, read-back unconfirmed'}).")
    return 0


def cmd_dpi(args: argparse.Namespace) -> int:
    with MouseSession(args.device) as session:
        ver = session.get_version()
        if args.restore_factory:
            session.dev.set_feature(ABPRO_FACTORY_DPI_REPORT)
            time.sleep(0.35)
            rb = session.get_dpi(model_id=ver.model_id)
            print("Factory DPI report restored." + (" (verified)" if rb.build() == ABPRO_FACTORY_DPI_REPORT else ""))
            return 0

        dpi = session.get_dpi(verify=not args.no_verify, model_id=ver.model_id)
        changed = False

        if args.value is not None and args.stage is not None:
            if dpi.is_direct_xy:
                raise ProtocolError(
                    "Model 0x10 uses direct X/Y registers — use --x-raw and --y-raw "
                    "(or --restore-factory) instead of --value."
                )
            if args.value > ABPRO_DPI_MAX and not args.allow_overclock:
                raise ProtocolError(
                    f"Value {args.value} exceeds rated {ABPRO_DPI_MAX} DPI. "
                    f"Pass --allow-overclock to override."
                )
            dpi.set_stage_dpi(args.stage, args.value, enforce_rated_max=not args.allow_overclock)
            dpi.set_stage_enabled(args.stage, True)
            changed = True

        if (args.x_raw is not None or args.y_raw is not None or args.x2 is not None) and args.stage is not None:
            xb, yb, x2, y2 = dpi.stage_raw(args.stage)
            new_x = args.x_raw if args.x_raw is not None else xb
            new_y = args.y_raw if args.y_raw is not None else yb
            new_x2 = (args.x2 == "on") if args.x2 is not None else x2
            dpi.set_stage_raw(args.stage, new_x, new_y, x_2x=new_x2, y_2x=new_x2)
            changed = True

        if args.color is not None and args.stage is not None:
            dpi.set_stage_color(args.stage, _parse_hex_rgb(args.color))
            changed = True

        if args.active is not None:
            dpi.current_stage = args.active
            changed = True

        if args.enable is not None:
            dpi.set_stage_enabled(args.enable, True)
            changed = True

        if args.disable is not None:
            dpi.set_stage_enabled(args.disable, False)
            changed = True

        if args.lod is not None:
            dpi.lift_off_distance = args.lod
            changed = True

        if args.indicator is not None:
            dpi.indicator = args.indicator
            changed = True

        if args.ripple is not None:
            dpi.ripple_control = args.ripple == "on"
            changed = True

        if args.angle_snap is not None:
            dpi.angle_snap = args.angle_snap == "on"
            changed = True

        if args.motion_sync is not None:
            dpi.motion_sync = args.motion_sync == "on"
            changed = True

        if changed:
            ok = session.set_dpi(dpi, verify=not args.no_verify)
            print(f"DPI/sensor updated ({'verified' if ok else 'sent, read-back unconfirmed'}).")
        else:
            if args.json:
                _print_json(dpi.as_dict())
            else:
                mode = "direct-xy" if dpi.is_direct_xy else "paw3311"
                print(
                    f"Mode: {mode} | Active: S{dpi.current_stage} | "
                    f"LOD={dpi.lift_off_distance} angle_snap={dpi.angle_snap} "
                    f"motion_sync={dpi.motion_sync} ripple={dpi.ripple_control} "
                    f"indicator={DPI_INDICATOR_EFFECTS.get(dpi.indicator, dpi.indicator)}"
                )
                for s in range(1, 9):
                    en = "on " if dpi.stage_enabled(s) else "off"
                    act = " <- active" if s == dpi.current_stage else ""
                    r, g, b = dpi.stage_color(s)
                    xb, yb, x2, _ = dpi.stage_raw(s)
                    est = dpi.stage_estimate_dpi(s)
                    if dpi.is_direct_xy:
                        x2s = "x2" if x2 else "  "
                        print(
                            f"  Stage {s}: X={xb:#04x} Y={yb:#04x} {x2s} (≈{est:4d})  "
                            f"[{en}]  #{r:02x}{g:02x}{b:02x}{act}"
                        )
                    else:
                        print(f"  Stage {s}: {dpi.stage_dpi(s):5d} DPI  [{en}]  #{r:02x}{g:02x}{b:02x}{act}")
    return 0


def cmd_light(args: argparse.Namespace) -> int:
    with MouseSession(args.device) as session:
        light = session.get_lighting(verify=not args.no_verify)
        changed = False
        if args.mode is not None:
            light.mode = LIGHT_MODES[args.mode]
            changed = True
        if args.color is not None:
            light.rgb = _parse_hex_rgb(args.color)
            changed = True
        if args.brightness is not None:
            light.brightness = args.brightness
            changed = True
        if args.speed is not None:
            light.led_speed = args.speed
            changed = True
        if args.sleep is not None:
            light.sleep = args.sleep
            changed = True
        if args.deep_sleep is not None:
            light.deep_sleep = args.deep_sleep
            changed = True
        if args.debounce is not None:
            light.debounce = args.debounce
            changed = True

        if changed:
            ok = session.set_lighting(light, verify=not args.no_verify)
            print(f"Lighting/power updated ({'verified' if ok else 'sent, read-back unconfirmed'}).")
        elif args.json:
            _print_json(light.as_dict())
        else:
            r, g, b = light.rgb
            print(f"Mode:       {light.mode_name}")
            print(f"Color:      #{r:02x}{g:02x}{b:02x}")
            print(f"Brightness: {light.brightness}/8")
            print(f"Speed:      {light.led_speed}/5")
            print(f"Sleep:      {light.sleep} min (light off) / {light.deep_sleep} min (deep sleep)")
            print(f"Debounce:   {light.debounce} ms")
    return 0


def cmd_wheel(args: argparse.Namespace) -> int:
    """Switch the side thumb wheel between horizontal scrolling and volume control."""
    with MouseSession(args.device) as session:
        bmap = session.get_buttons(verify=not args.no_verify)
        if args.mode is None:
            s15, s16 = bmap.get(15).name, bmap.get(16).name
            print(f"Side wheel: slot15={s15}, slot16={s16}")
            return 0
        if args.mode == "scroll":
            bmap.set(15, "scroll-right")
            bmap.set(16, "scroll-left")
        elif args.mode == "scroll-invert":
            bmap.set(15, "scroll-left")
            bmap.set(16, "scroll-right")
        else:
            bmap.set(15, "volume-up")
            bmap.set(16, "volume-down")
        ok = session.set_buttons(bmap, verify=not args.no_verify)
        print(
            f"Side thumb wheel set to '{args.mode}' "
            f"(slot15={bmap.get(15).name}, slot16={bmap.get(16).name}) "
            f"({'verified' if ok else 'sent, read-back unconfirmed'})."
        )
    return 0


def cmd_buttons(args: argparse.Namespace) -> int:
    with MouseSession(args.device) as session:
        bmap = session.get_buttons(verify=not args.no_verify)
        if args.slot is not None and args.action is not None:
            bmap.set(args.slot, args.action)
            ok = session.set_buttons(bmap, verify=not args.no_verify)
            print(
                f"Button slot {args.slot} ({BUTTON_NAMES[args.slot]}) -> {args.action} "
                f"({'verified' if ok else 'sent, read-back unconfirmed'})."
            )
            return 0
        if args.json:
            _print_json(bmap.as_dict())
            return 0
        for idx, b in enumerate(bmap.slots, start=1):
            print(f"  Slot {idx:2d} ({BUTTON_NAMES[idx]:26s}): {b.name} ({b.action:#04x})")
    return 0


def cmd_profile(args: argparse.Namespace) -> int:
    if args.action == "list":
        names = list_profiles()
        print("\n".join(names) if names else "No saved profiles.")
        return 0
    if args.action == "save":
        if not args.name:
            raise ProtocolError("Profile name required")
        with MouseSession(args.device) as session:
            dpi = session.get_dpi(verify=not args.no_verify)
            light = session.get_lighting(verify=not args.no_verify)
            poll = session.get_polling()
            btns = session.get_buttons(verify=not args.no_verify)
        path = save_profile(args.name, dpi, light, poll, btns)
        print(f"Saved profile to {path}")
        return 0
    if args.action == "apply":
        if not args.name:
            raise ProtocolError("Profile name required")
        data = load_profile(args.name)
        with MouseSession(args.device) as session:
            ver = session.get_version()
            dpi = session.get_dpi(verify=not args.no_verify, model_id=ver.model_id)
            for st in data.get("dpi", {}).get("stages", []):
                s = st["stage"]
                if dpi.is_direct_xy and "x_raw" in st and "y_raw" in st:
                    en = bool(st.get("enabled", True))
                    if en:
                        dpi.active_stages |= 1 << (s - 1)
                    else:
                        dpi.active_stages &= ~(1 << (s - 1))
                    if en and st["x_raw"] > 0 and st["y_raw"] > 0:
                        dpi.set_stage_raw(
                            s,
                            int(st["x_raw"]),
                            int(st["y_raw"]),
                            x_2x=bool(st.get("x_2x", False)),
                            y_2x=bool(st.get("y_2x", st.get("x_2x", False))),
                        )
                elif not dpi.is_direct_xy:
                    dpi.set_stage_dpi(s, st["dpi"], enforce_rated_max=False)
                    if st["enabled"]:
                        dpi.active_stages |= 1 << (s - 1)
                    else:
                        dpi.active_stages &= ~(1 << (s - 1))
                dpi.set_stage_color(s, _parse_hex_rgb(st["color"]))
            dpi.current_stage = data.get("dpi", {}).get("current_stage", dpi.current_stage)
            session.set_dpi(dpi, verify=not args.no_verify)

            light = session.get_lighting(verify=not args.no_verify)
            ld = data.get("lighting", {})
            if "mode" in ld and ld["mode"] in LIGHT_MODES:
                light.mode = LIGHT_MODES[ld["mode"]]
            if "rgb" in ld:
                light.rgb = _parse_hex_rgb(ld["rgb"])
            if "brightness" in ld:
                light.brightness = ld["brightness"]
            if "speed" in ld:
                light.led_speed = ld["speed"]
            if "sleep_minutes" in ld:
                light.sleep = ld["sleep_minutes"]
            if "deep_sleep_minutes" in ld:
                light.deep_sleep = ld["deep_sleep_minutes"]
            if "debounce_ms" in ld:
                light.debounce = ld["debounce_ms"]
            session.set_lighting(light, verify=not args.no_verify)

            if "polling_hz" in data:
                session.set_polling(int(data["polling_hz"]), verify=not args.no_verify)
        print(f"Applied profile '{args.name}'.")
        return 0
    return 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="abpro8000-ctl",
        description="Linux companion CLI for the Amazon Basics Pro 8000 DPI Mouse (1d57:fa60 / fa55).",
    )
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    p.add_argument("-d", "--device", help="Explicit /dev/hidrawN path override")
    p.add_argument("--json", action="store_true", help="Output structured JSON")
    p.add_argument("--no-verify", action="store_true", help="Skip read-back/checksum verification")

    sub = p.add_subparsers(dest="cmd", required=True)

    sp_list = sub.add_parser("list", help="List matching HID devices")
    sp_list.add_argument("--all", action="store_true", help="Show all hidraw devices")
    sp_list.set_defaults(func=cmd_list)

    sp_scan = sub.add_parser("scan", help="Scan USB and Bluetooth for alternative mouse connections")
    sp_scan.set_defaults(func=cmd_scan)

    sp_status = sub.add_parser("status", help="Read device status, battery, DPI, lighting, polling")
    sp_status.add_argument("--battery-wait", type=float, default=3.0, help="Seconds to wait for battery heartbeat")
    sp_status.set_defaults(func=cmd_status)

    sp_dump = sub.add_parser("dump", help="Safe read-only hex dump of standard feature reports")
    sp_dump.set_defaults(func=cmd_dump)

    sp_watch = sub.add_parser("watch", help="Stream live interrupt-IN events (battery, DPI shifts)")
    sp_watch.add_argument("--seconds", type=float, default=0.0, help="Stop after N seconds (0 = infinite)")
    sp_watch.set_defaults(func=cmd_watch)

    sp_poll = sub.add_parser("polling", help="Get or set polling rate (125/250/500/1000 Hz)")
    sp_poll.add_argument("hz", nargs="?", type=int, choices=POLL_RATES)
    sp_poll.set_defaults(func=cmd_polling)

    sp_dpi = sub.add_parser("dpi", help="Get or set DPI stages, dual-axis X/Y registers, colors, and sensor toggles")
    sp_dpi.add_argument("--stage", type=int, choices=range(1, 9))
    sp_dpi.add_argument("--value", type=int, help="DPI value for PAW3311 table models")
    sp_dpi.add_argument("--x-raw", type=int, help="Direct X-axis register byte (1..255)")
    sp_dpi.add_argument("--y-raw", type=int, help="Direct Y-axis register byte (1..255)")
    sp_dpi.add_argument("--x2", choices=("on", "off"), help="Hardware 2x axis multiplier")
    sp_dpi.add_argument("--color", help="Stage LED hex color, e.g. #00ff88")
    sp_dpi.add_argument("--active", type=int, choices=range(1, 9), help="Switch active DPI stage")
    sp_dpi.add_argument("--enable", type=int, choices=range(1, 9))
    sp_dpi.add_argument("--disable", type=int, choices=range(1, 9))
    sp_dpi.add_argument("--lod", type=int, choices=LIFT_OFF_DISTANCES, help="Lift-off distance level (0/1/2)")
    sp_dpi.add_argument("--indicator", type=int, choices=sorted(DPI_INDICATOR_EFFECTS.keys()), help="DPI LED animation")
    sp_dpi.add_argument("--ripple", choices=("on", "off"))
    sp_dpi.add_argument("--angle-snap", choices=("on", "off"))
    sp_dpi.add_argument("--motion-sync", choices=("on", "off"))
    sp_dpi.add_argument("--restore-factory", action="store_true", help="Restore verified factory DPI report")
    sp_dpi.add_argument("--allow-overclock", action="store_true", help="Allow DPI values above 8000")
    sp_dpi.set_defaults(func=cmd_dpi)

    sp_light = sub.add_parser("light", help="Get or set RGB lighting, sleep timers, and debounce")
    sp_light.add_argument("--mode", choices=sorted(LIGHT_MODES.keys()))
    sp_light.add_argument("--color", help="Hex RGB color, e.g. #00aaff")
    sp_light.add_argument("--brightness", type=int, choices=range(1, 9))
    sp_light.add_argument("--speed", type=int, choices=range(1, 6))
    sp_light.add_argument("--sleep", type=float, help="Light-off sleep minutes (0.5..30.0)")
    sp_light.add_argument("--deep-sleep", type=int, help="Deep sleep minutes (1..60)")
    sp_light.add_argument("--debounce", type=int, choices=DEBOUNCE_CHOICES)
    sp_light.set_defaults(func=cmd_light)

    sp_btn = sub.add_parser("buttons", help="Read or remap button slots")
    sp_btn.add_argument("--slot", type=int, choices=range(1, 19))
    sp_btn.add_argument("--action", choices=sorted(ACTION_BY_NAME.keys()))
    sp_btn.set_defaults(func=cmd_buttons)

    sp_wheel = sub.add_parser("wheel", help="Switch side thumb wheel between horizontal scroll and volume")
    sp_wheel.add_argument("mode", nargs="?", choices=("scroll", "scroll-invert", "volume"))
    sp_wheel.set_defaults(func=cmd_wheel)

    sp_prof = sub.add_parser("profile", help="Manage local JSON profiles")
    sp_prof.add_argument("action", choices=("list", "save", "apply"))
    sp_prof.add_argument("name", nargs="?")
    sp_prof.set_defaults(func=cmd_profile)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (HidrawError, ProtocolError, FileNotFoundError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
