"""Relojes y calibración — implementa ADR-0006.

Dos relojes, dos propósitos, y no son intercambiables:

- ``t_mono_ns``: monotonic. Mide **intervalos dentro del proceso**. Inmune a saltos de NTP,
  pero su origen es arbitrario: no significa nada fuera de este proceso.
- ``t_wall_ns``: UTC. Es el único comparable con **timestamps de la cadena**, que es lo que
  el gate del Sprint 4 (§4) necesita para calcular el retraso de detección.

Guardar sólo uno de los dos hace imposible una de las dos mediciones. El Sprint 1 tiene que
grabar ambos o el Sprint 4 se queda sin el dato del que depende su decisión.

``clock_offset_ms`` es la tercera pieza: sin una estimación del error de nuestro propio reloj,
un retraso medido no tiene barra de error, y un gate sin barra de error no es un gate. Si la
sincronización falla, el offset es ``None`` — nunca un cero que finja calibración.

El cliente SNTP es de stdlib (`socket` + `struct`, ~30 líneas) por la razón de ADR-0011: no
merece la pena una dependencia para esto.
"""

from __future__ import annotations

import contextlib
import socket
import struct
import threading
import time
from dataclasses import dataclass

# Segundos entre la época NTP (1900-01-01) y la época Unix (1970-01-01).
_NTP_UNIX_DELTA = 2_208_988_800
_NTP_PACKET_FMT = "!B B B b 11I"
_NTP_PACKET_SIZE = 48


@dataclass(frozen=True, slots=True)
class ClockReading:
    """Instantánea de los dos relojes tomada en el mismo punto del código.

    Se pasa como **parámetro** a las funciones de derivación de eventos, nunca se consulta
    desde dentro de ellas: es lo que hace que el replay sea reproducible (ADR-0007).
    """

    t_mono_ns: int
    t_wall_ns: int
    clock_offset_ms: float | None

    def to_dict(self) -> dict:
        return {
            "t_mono_ns": self.t_mono_ns,
            "t_wall_ns": self.t_wall_ns,
            "clock_offset_ms": self.clock_offset_ms,
        }

    @classmethod
    def from_dict(cls, d: dict) -> ClockReading:
        """Reconstruye una lectura registrada, para el runner de replay."""
        return cls(
            t_mono_ns=int(d["t_mono_ns"]),
            t_wall_ns=int(d["t_wall_ns"]),
            clock_offset_ms=(
                None if d.get("clock_offset_ms") is None else float(d["clock_offset_ms"])
            ),
        )


def query_ntp_offset(server: str, timeout_s: float) -> float | None:
    """Offset en ms entre nuestro reloj de pared y el servidor NTP. `None` si falla.

    Positivo = nuestro reloj va **adelantado** respecto al servidor.

    Usa el cálculo estándar de cuatro timestamps de SNTP, que cancela la latencia de ida y
    vuelta suponiéndola simétrica.
    """
    packet = bytearray(_NTP_PACKET_SIZE)
    packet[0] = 0x1B  # LI=0, VN=3, Mode=3 (client)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(timeout_s)
            t1 = time.time()
            sock.sendto(bytes(packet), (server, 123))
            data, _ = sock.recvfrom(_NTP_PACKET_SIZE)
            t4 = time.time()
    except (TimeoutError, OSError):
        return None

    if len(data) < _NTP_PACKET_SIZE:
        return None

    unpacked = struct.unpack(_NTP_PACKET_FMT, data[:_NTP_PACKET_SIZE])
    # Índices del paquete NTPv3/v4 tras la cabecera de 4 bytes:
    #   4=root delay  5=root dispersion  6=reference id
    #   7/8   = reference timestamp     9/10  = originate timestamp
    #   11/12 = receive timestamp (t2)  13/14 = transmit timestamp (t3)
    t2 = unpacked[11] + unpacked[12] / 2**32 - _NTP_UNIX_DELTA
    t3 = unpacked[13] + unpacked[14] / 2**32 - _NTP_UNIX_DELTA
    if t2 <= 0 or t3 <= 0:
        return None

    # offset = ((t2 - t1) + (t3 - t4)) / 2, con el signo invertido para que positivo
    # signifique "vamos adelantados".
    offset_s = ((t2 - t1) + (t3 - t4)) / 2.0
    return -offset_s * 1000.0


class Clock:
    """Fuente de `ClockReading`, con calibración NTP periódica en un hilo aparte.

    El hilo es *daemon* y hace I/O de red bloqueante: por eso vive fuera del event loop
    (§2.1 — nada bloqueante en el plano rápido).
    """

    def __init__(
        self,
        ntp_server: str = "pool.ntp.org",
        sync_interval_s: float = 300.0,
        timeout_s: float = 5.0,
    ) -> None:
        self._server = ntp_server
        self._interval = sync_interval_s
        self._timeout = timeout_s
        self._offset_ms: float | None = None
        self._last_sync_mono: float | None = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def offset_ms(self) -> float | None:
        with self._lock:
            return self._offset_ms

    def read(self) -> ClockReading:
        """Instantánea de los dos relojes. Barato: sin locks en el camino de los timestamps."""
        return ClockReading(
            t_mono_ns=time.monotonic_ns(),
            t_wall_ns=time.time_ns(),
            clock_offset_ms=self.offset_ms,
        )

    def sync_once(self) -> float | None:
        offset = query_ntp_offset(self._server, self._timeout)
        with self._lock:
            self._offset_ms = offset
            if offset is not None:
                self._last_sync_mono = time.monotonic()
        return offset

    def _loop(self) -> None:
        while not self._stop.is_set():
            with contextlib.suppress(Exception):
                self.sync_once()
            self._stop.wait(self._interval)

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, name="ntp-sync", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def health(self) -> dict:
        """Estado de la calibración, para el informe periódico."""
        with self._lock:
            age = (
                None
                if self._last_sync_mono is None
                else round(time.monotonic() - self._last_sync_mono, 1)
            )
            return {
                "clock_offset_ms": self._offset_ms,
                "clock_sync_age_s": age,
                "clock_synced": self._offset_ms is not None,
            }


class FrozenClock(Clock):
    """Reloj de valores fijos para tests y replay. No arranca hilos ni toca la red."""

    def __init__(self, readings: list[ClockReading] | None = None) -> None:
        super().__init__()
        self._readings = list(readings or [])
        self._i = 0

    def read(self) -> ClockReading:
        if not self._readings:
            return ClockReading(t_mono_ns=0, t_wall_ns=0, clock_offset_ms=None)
        r = self._readings[min(self._i, len(self._readings) - 1)]
        self._i += 1
        return r

    def start(self) -> None:  # pragma: no cover - no-op deliberado
        return

    def stop(self) -> None:  # pragma: no cover - no-op deliberado
        return
