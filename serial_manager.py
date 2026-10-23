"""COFFEE3: handshake, cấu hình, hàng đợi có ACK và heartbeat thực từ ESP32."""

from collections import deque
import secrets, threading, time
import serial
from PyQt6.QtCore import QThread, pyqtSignal
from domain import item_command


class SerialManager(QThread):
    log_signal = pyqtSignal(str)
    status_signal = pyqtSignal(str)
    fatal_signal = pyqtSignal(str)
    response_signal = pyqtSignal(str)
    delivery_signal = pyqtSignal(int, str)

    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.settings = dict(settings)
        self.token = secrets.randbelow(2**32 - 1) + 1
        self.cancel = threading.Event()
        self.lock = threading.Lock()
        self.pending = deque()
        self.armed = False
        self.ser = None
        self.buffer = b""
        self.last_rx = 0
        self.last_ping = 0

    def queue_item(self, event):
        with self.lock:
            if self.cancel.is_set():
                return
            if not self.armed or len(self.pending) >= 128:
                self.cancel.set()
                self.fatal_signal.emit(
                    "ESP32 chưa sẵn sàng hoặc hàng đợi đầy. Dừng và làm trống băng trước khi chạy lại."
                )
                return
            self.pending.append(dict(event))

    def stop(self):
        self.cancel.set()
        with self.lock:
            self.pending.clear()

    request_estop = stop

    def _send(self, text):
        payload = (text + "\n").encode("ascii")
        written = self.ser.write(payload)
        if written != len(payload):
            raise OSError("Serial chỉ gửi được một phần lệnh")

    def _pump(self):
        messages = []
        n = self.ser.in_waiting
        if n:
            self.buffer += self.ser.read(min(n, 2048))
        if len(self.buffer) > 4096:
            raise RuntimeError("Dữ liệu ESP32 không hợp lệ")
        while b"\n" in self.buffer:
            raw, self.buffer = self.buffer.split(b"\n", 1)
            line = raw.decode("ascii", errors="replace").strip()
            if not line:
                continue
            self.last_rx = time.monotonic()
            messages.append(line)
            self.response_signal.emit(line)
            if line.startswith("<FAULT:"):
                raise RuntimeError("ESP32 báo " + line)
            if self.armed and line == "<READY:COFFEE3>":
                raise RuntimeError(
                    "ESP32 vừa khởi động lại; hàng đợi cũ không còn hợp lệ"
                )
            if line.startswith(f"<EVENT:{self.token}:"):
                parts = line[1:-1].split(":")
                if len(parts) == 5:
                    self.delivery_signal.emit(
                        int(parts[2]), f"block{parts[3]}_{parts[4]}"
                    )
        return messages

    def _heartbeat(self):
        t = time.monotonic()
        if t - self.last_ping > 0.2:
            self._send("<PING>")
            self.last_ping = t
        if self.armed and t - self.last_rx > 1.0:
            raise RuntimeError("Mất phản hồi ESP32; không tự nối lại hàng đợi cũ")

    def _exchange(self, command, expected, timeout=0.6):
        for _ in range(3):
            if self.cancel.is_set():
                raise InterruptedError()
            self._send(command)
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if self.cancel.is_set():
                    raise InterruptedError()
                if expected in self._pump():
                    return
                self._heartbeat()
                time.sleep(0.005)
        raise RuntimeError("Không nhận xác nhận cho " + command)

    def run(self):
        try:
            self.status_signal.emit("Đang xác nhận firmware COFFEE3")
            self.ser = serial.Serial(
                self.settings["port"],
                self.settings["baud"],
                timeout=0.02,
                write_timeout=0.2,
            )
            self.last_rx = time.monotonic()
            self.last_ping = 0
            # Board thường tự reset khi mở USB. Đợi READY đúng phiên bản, không chấp nhận firmware thử cũ.
            deadline = time.monotonic() + 6
            ready = False
            while time.monotonic() < deadline and not self.cancel.is_set():
                self._send("<HELLO:3>")
                end = time.monotonic() + 0.2
                while time.monotonic() < end and not self.cancel.is_set():
                    if "<READY:COFFEE3>" in self._pump():
                        ready = True
                        break
                    time.sleep(0.01)
                if ready:
                    break
            if self.cancel.is_set():
                raise InterruptedError()
            if not ready:
                raise RuntimeError(
                    "Không có firmware COFFEE3 (3 làn). Nạp file firmware/CoffeeSorter_ESP32_3Lan trước."
                )
            for i, (delay, pulse, rest) in enumerate(self.settings["timings"], 1):
                self._exchange(f"<CFG:{i}:{delay}:{pulse}:{rest}>", f"<ACK_CFG:{i}>")
            self._exchange(f"<ARM:{self.token}>", f"<ARMED:{self.token}>")
            self.armed = True
            self.status_signal.emit("READY")
            while not self.cancel.is_set():
                self._pump()
                self._heartbeat()
                with self.lock:
                    event = self.pending.popleft() if self.pending else None
                if event:
                    cmd = item_command(
                        self.token, event["seq"], event["lane"], event["route"]
                    )
                    self._exchange(cmd, f"<ACK_ITEM:{self.token}:{event['seq']}>")
                    self.delivery_signal.emit(event["seq"], "accepted")
                time.sleep(0.005)
        except InterruptedError:
            pass
        except Exception as e:
            self.cancel.set()
            self.fatal_signal.emit(str(e))
        finally:
            self.armed = False
            with self.lock:
                self.pending.clear()
            if self.ser is not None:
                try:
                    self._send("<ESTOP>")
                    self.ser.flush()
                except Exception:
                    pass
                try:
                    self.ser.close()
                except Exception:
                    pass
            self.status_signal.emit("STOPPED")
