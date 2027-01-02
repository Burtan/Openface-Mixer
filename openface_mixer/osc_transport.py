"""UDP and OSC codec worker for RemoteLink. Mixer state stays on the Qt thread."""
from collections import deque
from queue import Empty, Full, Queue
import socket
import threading

from PySide6.QtNetwork import QHostAddress, QNetworkInterface

from . import osc_remote


class OscTransport:
    def __init__(self, address, port):
        self.incoming = deque(maxlen=256)
        self.outgoing = Queue(maxsize=256)
        self._stop = threading.Event()
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self._sock.bind((address, port))
            self.port = self._sock.getsockname()[1]
            self._sock.settimeout(0.005)
            self.thread = threading.Thread(target=self._run, name="ofm-osc", daemon=True)
            self.thread.start()
        except Exception:
            self._sock.close()
            raise

    def close(self):
        self._stop.set()
        self.thread.join()
        self._sock.close()
        self.incoming.clear()

    def send(self, values, clients):
        if not values or not clients or self._stop.is_set():
            return
        try:
            self.outgoing.put_nowait((values.copy(), tuple(clients)))
        except Full:
            pass  # Drop feedback under overload instead of blocking Qt.

    def _run(self):
        while not self._stop.is_set():
            try:
                data, peer = self._sock.recvfrom(65535)
                messages = osc_remote.decode(data)
                if messages:
                    self.incoming.append((peer, deque(messages)))
            except (OSError, ValueError):
                pass  # Receive timeout, UDP error or malformed packet.

            # Bound each turn so a burst of feedback cannot starve received commands.
            for _ in range(16):
                if self._stop.is_set():
                    return
                try:
                    values, clients = self.outgoing.get_nowait()
                except Empty:
                    break
                try:
                    self._reply(values, clients)
                finally:
                    self.outgoing.task_done()

    def _reply(self, values, clients):
        packets = osc_remote.encode_bundles(osc_remote.messages(values))
        for host, port in clients:
            # Never interpret our own feedback as mixer commands.
            if port == self.port:
                addr = QHostAddress(host)
                if (addr.isLoopback() or addr.isNull() or addr == QHostAddress.AnyIPv4
                        or addr in QNetworkInterface.allAddresses()):
                    continue
            for packet in packets:
                if self._stop.is_set():
                    return
                try:
                    self._sock.sendto(packet, (host, port))
                except OSError:
                    break
