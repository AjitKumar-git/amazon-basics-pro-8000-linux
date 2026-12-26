# Amazon Basics Pro 8000 Companion for Linux

Native, zero-pip-dependency Linux companion software (**CLI + GTK3 GUI**) for the **Amazon Basics Pro Series Triple Mode Ergonomic Mouse (ABKY-M610, 8000 DPI)**.

Verified live on both connection modes:
- **2.4 GHz wireless receiver:** `1d57:fa60` (56B DPI / 15B Lighting / 10B Profile + `0x03` battery heartbeats)
- **USB-C wired mode:** `1d57:fa61` (`AMAZON BASICS ABKY-M610`, 52B DPI / 13B Lighting / 6B Profile)
- **Also recognizes:** `1d57:fa65` (alt receiver) and `1d57:fa55` (alt wired)

## Features
- **Interactive Mouse Diagram (GTK3 + Cairo):** Theme-aware clickable top-view illustration mapping all 11 physical buttons, including the side thumb scroll wheel (`S15` up / `S11` click / `S16` down) positioned between Forward (`S7`) and Backward (`S8`).
- **Native Hardware Horizontal Scroll Toggle:** Switch the side thumb wheel directly in onboard memory between `scroll-right`/`scroll-left` (from built-in Profile 2) and `volume-up`/`volume-down` — no Input Remapper required.
- **USB / Bluetooth Alternative Connection Scanner:** `abpro8000-ctl scan` and in-app **Scan USB / BT** switcher auto-discover exact, compatible, same-vendor, and Bluetooth HID devices.
- **Accurate Battery Telemetry:** Decodes `model_id=0x10` `0x03` heartbeats on the verified `0–10` decile scale (`v1 × 10%`, cross-checked against Android Bluetooth) and notes wired USB-C mode clearly.
- **Dual-Axis X/Y DPI & Sensor Controls:** Exposes `X`/`Y` register bytes, hardware `2×` multiplier, linked `~1.05×` aspect ratio toggle, `LOD`, `Angle Snap`, `Motion Sync`, `Ripple Control`, DPI LED animation (`none`/`blink`/`flash`), and one-click **Restore Factory DPI**.
- **Polling Rate:** `125 / 250 / 500 / 1000 Hz`.
- **RGB Lighting & Power:** Modes (`off`, `steady`, `breathing`, `neon`, `rainbow`, `steady-dpi`, `breathing-dpi`, `oem-mode-7`), color, brightness (`1–8`), effect speed (`1–5`), light-off sleep, deep sleep, and hardware switch debounce (`0` or `4–50 ms`).
- **Local JSON Profiles:** Saved in `~/.config/abpro8000/profiles/`.
- **Safe Read-Only Diagnostics:** `abpro8000-ctl dump` and in-app Diagnostics tab.

## Safety & Compliance
- Uses a `udev` `TAG+="uaccess"` + `GROUP="input"` rule (`MODE="0660"`) instead of world-writable `0666`.
- Pure Python stdlib for HID I/O (`HIDIOCSFEATURE` / `HIDIOCGFEATURE`) and system GTK3/Cairo (`PyGObject`) for the GUI.
- **Zero-axis DPI guard:** Blocks writing `X=0` or `Y=0` on any enabled stage so horizontal/vertical tracking cannot be disabled accidentally.
- **Primary-click guard:** Blocks writing button map `0x08` without at least one `left-click` binding and locks slot 5.
- **Dirty-only verified writes:** Only writes changed reports, validates 16-bit big-endian checksums, retries transient 2.4 GHz `ChecksumError` frames, and verifies by read-back.
- **Forbidden writes:** Blocks unverified/dangerous report IDs (`0x07`, `0x0A`, `0x0B`, `0x0C`, `0x10`, `0x22`–`0x24`). No firmware flashing/DFU code.

## Installation

```bash
git clone https://github.com/AjitKumar-git/amazon-basics-pro-8000-linux.git
cd amazon-basics-pro-8000-linux
chmod +x install.sh
./install.sh
```

*(If `Permission denied` appears right after installing, unplug and replug the receiver once.)*

## Usage

### CLI (`abpro8000-ctl`)
```bash
abpro8000-ctl scan                      # Scan USB / wired / Bluetooth connections
abpro8000-ctl list                      # List matching hidraw interfaces
abpro8000-ctl dump                      # Safe read-only hex dump
abpro8000-ctl status                    # Full status + live battery %
abpro8000-ctl watch                     # Stream live 0x03 events
abpro8000-ctl polling 1000              # 125 / 250 / 500 / 1000 Hz
abpro8000-ctl wheel scroll              # Native horizontal scroll (or scroll-invert / volume)
abpro8000-ctl dpi                       # Show dual-axis X/Y stages & sensor toggles
abpro8000-ctl dpi --restore-factory     # Restore verified factory 0x04 report
abpro8000-ctl light --mode steady-dpi --brightness 8
abpro8000-ctl buttons                   # Show all 18 button slots
abpro8000-ctl profile save work
abpro8000-ctl profile apply work
```

### Desktop GUI (`abpro8000-gui`)
```bash
abpro8000-gui
```
Or launch **Amazon Basics Pro 8000 Companion** from your application menu.

## Running Tests
```bash
python3 -m unittest discover -s tests -v
```

## License
MIT License — see [LICENSE](LICENSE).
