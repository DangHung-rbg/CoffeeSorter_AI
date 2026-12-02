# CoffeeSorter_AI — 3-Lane Real-Time AI Coffee Bean Sorter

> **Student Scientific Research** | Real-time **ONNX Computer Vision (YOLO11n + EfficientNet-B0)** desktop pipeline integrated with **ESP32 (WROOM-32)** deterministic actuator firmware for a **3-lane × 2-stage** coffee bean sorting machine.

---

## System Overview

`CoffeeSorter_AI` combines a local GPU-accelerated vision pipeline with an ESP32 hardware controller to inspect and physically sort coffee cherries across **3 parallel conveyor lanes** and **2 sequential ejection stages** into **3 output bins** (`Unripe`, `Reject/Defect`, and `Ripe`).

### Architecture

```text
[Camera Feed] ─► [YOLO11n Detector (ONNX)] ─► [Multi-Object Tracker] ─► [EfficientNet-B0 5-Class Classifier]
                                                                                     │
                                                                 UART 115200 baud (`COFFEE3` protocol: U/D/R/X)
                                                                                     ▼
                                                                      [ESP32-WROOM-32 Firmware]
                                                                      ├─ Per-lane FIFO Queues (3 lanes)
                                                                      ├─ 6 Active-LOW Optical Sensors (Debounced)
                                                                      ├─ 6 MOSFET-Driven Solenoids + Flyback Diodes
                                                                      └─ Pulse-Overlap Protection & Watchdog Cutoff
```

---

## Sorting Logic (`SORT_PLAN = 'D'`)

| Belt Stage | Hardware | Ejected Classes | Passed Through |
|---|---|---|---|
| **Stage 1 (Block 1)** | 3 solenoids (1 per lane) | **Unripe (`U`)** — green to yellow cherries | All other cherries |
| **Stage 2 (Block 2)** | 3 solenoids (1 per lane) | **Dry (`D`)**, **Foreign Object (`V`)**, **Unknown/Error (`X`)**, missed unripe | **Ripe (`R`)** only |
| **Belt End** | Passive drop | — | **Ripe (`R`)** — red cherries (≥2/3 surface) |

---

## My Role & Contributions

As the **Embedded Firmware & Hardware Integration Developer** in this Student Scientific Research team, I was responsible for:
- Developing the **ESP32 (WROOM-32)** 3-lane × 2-stage actuator control firmware (per-lane FIFO queues, `COFFEE3` UART protocol, sensor debouncing, pulse-overlap protection, and watchdog safety cutoff).
- Wiring and integrating the **6 active-LOW optical sensors** and **6 MOSFET-driven solenoids** (with flyback diode protection), and validating real-time sorting on hardware.

---

## Key Technical Highlights

### Embedded Firmware (`firmware/`)
- **ESP32 (WROOM-32)** control for **6 active-LOW sensors** and **6 MOSFET-driven solenoids** (with flyback diode protection).
- **Deterministic Per-Lane FIFO Queues** with queue expiration timeouts to prevent stale triggers from ejecting the wrong bean.
- **Safety & Reliability:** Hardware sensor debouncing, solenoid pulse-overlap protection, automatic fault/watchdog solenoid shutdown, and live firmware plan mismatch detection.
- **Custom UART Protocol (`COFFEE3`):** `115200` baud bidirectional framing between the Python host app and ESP32.

### Vision & Host Application
- **Local Offline Inference (ONNX Runtime GPU/CPU):**
  - Detector: `YOLO11n` (`models/best.onnx`) — **~9 ms/frame** (960 px on RTX 5060 Laptop).
  - Classifier: `EfficientNet-B0` 5-color classifier (`224×224` RGB) — **~1.4 ms/bean**.
- **Desktop GUI & Logging:** Real-time lane monitoring, 5-category counters, and local **SQLite + CSV** session logging.

### Automated Verification (`tests/`)
- **Host-side C++ Firmware Unit & Gate Tests:** `test_core3.cpp`, `test_firmware3.cpp`, `test_testsolenoid.cpp`
- **Python Pipeline, Tracker & Replay Tests:** `test_decisions_pipeline.py`, `test_decisions_replay.py`, `test_tracker.py`, `test_robustness`

---

## Quick Start (Windows)

Requires **Python 3.11 or 3.12** (with `models/` kept in the project root):

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

*(Uses `onnxruntime-gpu` with automatic fallback to CPU if no NVIDIA GPU is available. You can also launch via `CHAY_APP.bat`.)*

---

## Repository Structure

- `firmware/` — ESP32 3-lane production firmware & solenoid test utilities
- `ai_engine.py`, `pipeline.py`, `video_thread.py` — ONNX vision detection, tracking & classification
- `serial_manager.py`, `domain.py`, `storage.py`, `gui.py` — UART `COFFEE3` protocol, state logic, SQLite/CSV storage & UI
- `tests/` — C++ firmware tests & Python pipeline/replay test suite
- `models/` — Exported ONNX detector & classifier models
