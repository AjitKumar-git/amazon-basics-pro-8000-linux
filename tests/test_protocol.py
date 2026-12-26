"""Unit tests for Amazon Basics Pro 8000 protocol codec and safety guards."""

import unittest

from abpro8000.hidraw import feature_lengths, parse_report_lengths
from abpro8000.protocol import (
    BUTTON_LENGTH,
    DPI_LENGTH,
    LIGHT_LENGTH,
    POLL_LENGTH,
    RID_BUTTONS,
    RID_DPI,
    RID_LIGHT,
    RID_POLL,
    RID_VERSION,
    ButtonMap,
    ChecksumError,
    DpiSettings,
    LightingSettings,
    PollingRate,
    ProtocolError,
    build_read_request,
    bytes_to_dpi,
    decode_event,
    dpi_to_bytes,
)


class TestDpiCodec(unittest.TestCase):
    def test_rated_dpi_roundtrip(self):
        for val in (800, 1000, 1200, 1600, 2400, 3200, 4000, 5000, 6400, 8000):
            xb, yb, dbl = dpi_to_bytes(val)
            self.assertEqual(bytes_to_dpi(xb, yb, dbl), val, f"roundtrip failed for {val}")

    def test_zero_sentinel(self):
        self.assertEqual(dpi_to_bytes(0), (0, 0, False))
        self.assertEqual(bytes_to_dpi(0, 0, False), 0)

    def test_report_roundtrip_and_checksum(self):
        d = DpiSettings(
            current_stage=3,
            active_stages=0x3F,
            dpi=[800, 1200, 1600, 2400, 5000, 8000, 0, 0],
            angle_snap=True,
            ripple_control=False,
        )
        frame = d.build()
        self.assertEqual(len(frame), DPI_LENGTH)
        self.assertEqual(frame[0], RID_DPI)
        parsed = DpiSettings.from_bytes(frame, verify=True)
        self.assertEqual(parsed.current_stage, 3)
        self.assertEqual(parsed.dpi, d.dpi)
        self.assertTrue(parsed.angle_snap)
        self.assertFalse(parsed.ripple_control)

        # Corrupt a byte -> must raise ChecksumError
        bad = bytearray(frame)
        bad[8] ^= 0xFF
        with self.assertRaises(ChecksumError):
            DpiSettings.from_bytes(bad, verify=True)

    def test_rated_max_guard(self):
        d = DpiSettings()
        with self.assertRaises(ProtocolError):
            d.set_stage_dpi(1, 12000, enforce_rated_max=True)

    def test_cannot_disable_last_stage(self):
        d = DpiSettings(active_stages=0x01)
        with self.assertRaises(ProtocolError):
            d.set_stage_enabled(1, False)

    def test_model_0x10_factory_roundtrip_and_zero_axis_guard(self):
        from abpro8000.protocol import ABPRO_FACTORY_DPI_REPORT
        d = DpiSettings.from_bytes(ABPRO_FACTORY_DPI_REPORT, verify=True, model_id=0x10)
        self.assertTrue(d.is_direct_xy)
        self.assertEqual(d.build(), ABPRO_FACTORY_DPI_REPORT)
        self.assertEqual(d.stage_raw(1), (0x14, 0x15, False, False))
        self.assertEqual(d.stage_raw(3), (0x52, 0x56, True, True))
        # Must block setting Y=0 or X=0 on an enabled stage
        with self.assertRaises(ProtocolError):
            d.set_stage_raw(1, 0x14, 0)
        with self.assertRaises(ProtocolError):
            d.set_stage_raw(1, 0, 0x15)


class TestLightingAndPolling(unittest.TestCase):
    def test_lighting_roundtrip(self):
        ls = LightingSettings(
            mode=2,
            led_speed=4,
            brightness=6,
            deep_sleep=15,
            rgb=(0x12, 0x34, 0x56),
            sleep=2.5,
            debounce=12,
        )
        frame = ls.build()
        self.assertEqual(len(frame), LIGHT_LENGTH)
        self.assertEqual(frame[0], RID_LIGHT)
        parsed = LightingSettings.from_bytes(frame, verify=True)
        self.assertEqual(parsed.mode, 2)
        self.assertEqual(parsed.led_speed, 4)
        self.assertEqual(parsed.brightness, 6)
        self.assertEqual(parsed.deep_sleep, 15)
        self.assertEqual(parsed.rgb, (0x12, 0x34, 0x56))
        self.assertEqual(parsed.sleep, 2.5)
        self.assertEqual(parsed.debounce, 12)

    def test_polling_roundtrip(self):
        for hz in (125, 250, 500, 1000):
            frame = PollingRate(hz=hz).build()
            self.assertEqual(len(frame), POLL_LENGTH)
            self.assertEqual(frame[0], RID_POLL)
            self.assertEqual(frame[3] ^ frame[4], 0xFF)
            self.assertEqual(PollingRate.from_bytes(frame).hz, hz)


class TestButtonsSafety(unittest.TestCase):
    def test_left_click_required(self):
        bm = ButtonMap()
        with self.assertRaises(ProtocolError):
            bm.build()

    def test_readonly_slot_protected(self):
        bm = ButtonMap()
        bm.set(1, "left-click")
        with self.assertRaises(ProtocolError):
            bm.set(5, "disabled")

    def test_button_roundtrip(self):
        bm = ButtonMap()
        bm.set(1, "left-click")
        bm.set(2, "right-click")
        bm.set(3, "middle-click")
        bm.set(6, "dpi-cycle")
        frame = bm.build()
        self.assertEqual(len(frame), BUTTON_LENGTH)
        self.assertEqual(frame[0], RID_BUTTONS)
        parsed = ButtonMap.from_bytes(frame, verify=True)
        self.assertEqual(parsed.get(1).name, "left-click")
        self.assertEqual(parsed.get(6).name, "dpi-cycle")


class TestHandshakeAndEvents(unittest.TestCase):
    def test_read_request(self):
        req = build_read_request(RID_VERSION, parameter=0x00)
        self.assertEqual(list(req), [0xA0, 0x0B, 0x08, 0x00, 0x00, 0x00, 0x00, 0x00])

    def test_battery_event(self):
        # Standard 0..100% model (e.g. X11, model 0x55)
        evt = decode_event(bytes([0x03, 0x55, 0x40, 0x01, 0x52]))
        self.assertIsNotNone(evt)
        self.assertEqual(evt.kind, "battery")
        self.assertEqual(evt.detail["percent"], 82)
        self.assertEqual(evt.detail["state"], "discharging")

        # Amazon Basics Pro 8000 (ABKY-M610, model 0x10): 0..10 decile scale
        evt10_9 = decode_event(bytes([0x03, 0x10, 0x40, 0x01, 0x09]))
        self.assertEqual(evt10_9.detail["percent"], 90)
        evt10_5 = decode_event(bytes([0x03, 0x10, 0x40, 0x01, 0x05]))
        self.assertEqual(evt10_5.detail["percent"], 50)
        evt10_10 = decode_event(bytes([0x03, 0x10, 0x40, 0x01, 0x0A]))
        self.assertEqual(evt10_10.detail["percent"], 100)

    def test_descriptor_parser_real_fa60_layout(self):
        # Exact hidraw3 descriptor bytes observed on the attached 1d57:fa60 receiver.
        desc = bytes.fromhex(
            "05 01 09 80 a1 01 85 01 05 01 19 81 29 83 15 00 25 01 95 03 75 01 81 06 "
            "95 01 75 05 81 01 c0 05 0c 09 01 a1 01 85 02 15 00 26 80 03 19 00 2a 80 "
            "03 75 10 95 01 81 00 c0 05 0a 09 00 a1 01 85 03 19 00 29 00 15 00 25 00 "
            "75 08 95 04 81 01 c0 05 0b 09 00 a1 01 85 04 95 37 b1 01 85 05 95 0e b1 "
            "01 85 06 95 08 b1 01 85 07 95 07 b1 01 85 08 95 3a b1 01 85 09 95 82 b1 "
            "01 85 0a 95 07 b1 01 85 0b 95 07 b1 01 85 0c 95 09 b1 01 85 10 95 07 b1 "
            "01 85 a0 95 07 b1 01 85 22 95 85 b1 01 85 23 95 85 b1 01 85 24 95 07 b1 "
            "01 85 25 95 0e b1 01 85 26 95 08 b1 01 85 27 95 07 b1 01 85 28 95 84 b1 "
            "01 85 29 95 82 b1 01 85 2a 95 84 b1 01 85 2b 95 07 b1 01 85 2c 95 09 b1 "
            "01 85 2d 95 84 b1 01 85 2e 95 06 b1 01 c0"
        )
        feats = feature_lengths(desc)
        self.assertEqual(feats[0x04], 0x37)
        self.assertEqual(feats[0x05], 0x0E)
        self.assertEqual(feats[0x06], 0x08)
        self.assertEqual(feats[0x08], 0x3A)
        self.assertEqual(feats[0xA0], 0x07)
        parsed = parse_report_lengths(desc)
        self.assertEqual(parsed[0x03]["input"], 4)


if __name__ == "__main__":
    unittest.main()
