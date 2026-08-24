"""Regresión del cliente SNTP.

Motivo de existir: la primera versión leía los campos 6/7 del paquete (`reference id` y
`reference timestamp`) en lugar de los 11/12 y 13/14 (`receive` y `transmit`). El resultado era
un offset de ~34 años que el sistema reportaba como calibración válida.

Ese fallo es peligroso justo por lo que dice ADR-0006: `clock_offset_ms` es la barra de error del
retraso de detección del que depende el gate del Sprint 4. Un offset silenciosamente absurdo no
rompe nada visible — sólo invalida la medición que decide el proyecto.
"""

import socket
import struct

from memecoin.clock import _NTP_PACKET_FMT, _NTP_UNIX_DELTA, query_ntp_offset


def _packet(recv_unix: float, xmit_unix: float) -> bytes:
    """Construye una respuesta NTP con timestamps conocidos en los campos correctos."""
    campos = [0] * 15
    campos[0] = 0x1C  # LI=0, VN=3, Mode=4 (server)
    campos[1] = 2  # stratum
    campos[3] = -20  # precision (signed byte)
    campos[6] = 0x7F7F0101  # reference id: ruido a proposito, no debe leerse como tiempo
    campos[7] = int(recv_unix + _NTP_UNIX_DELTA) - 3600  # reference ts: tampoco
    campos[11] = int(recv_unix + _NTP_UNIX_DELTA)
    campos[12] = int((recv_unix % 1) * 2**32)
    campos[13] = int(xmit_unix + _NTP_UNIX_DELTA)
    campos[14] = int((xmit_unix % 1) * 2**32)
    return struct.pack(_NTP_PACKET_FMT, *campos)


class _FakeSocket:
    def __init__(self, packet: bytes, now: float):
        self._packet = packet
        self._now = now

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def settimeout(self, t):
        pass

    def sendto(self, data, addr):
        pass

    def recvfrom(self, n):
        return self._packet, ("127.0.0.1", 123)


def test_offset_cero_cuando_los_relojes_coinciden(monkeypatch):
    import time

    ahora = time.time()
    pkt = _packet(recv_unix=ahora, xmit_unix=ahora)
    monkeypatch.setattr(socket, "socket", lambda *a, **k: _FakeSocket(pkt, ahora))
    offset = query_ntp_offset("x", 1.0)
    assert offset is not None
    assert abs(offset) < 50  # sólo el tiempo de ida y vuelta simulado


def test_detecta_un_reloj_local_adelantado(monkeypatch):
    """Positivo = vamos adelantados. Si el signo se invierte, el retraso medido cambia de signo."""
    import time

    ahora = time.time()
    # El servidor está 2 s por detrás de nosotros ⇒ nuestro reloj va +2 s adelantado.
    pkt = _packet(recv_unix=ahora - 2.0, xmit_unix=ahora - 2.0)
    monkeypatch.setattr(socket, "socket", lambda *a, **k: _FakeSocket(pkt, ahora))
    offset = query_ntp_offset("x", 1.0)
    assert offset is not None
    assert 1800 < offset < 2200


def test_no_confunde_reference_id_con_un_timestamp(monkeypatch):
    """El bug original: leer los campos 6/7 daba ~34 años de offset y parecía válido."""
    import time

    ahora = time.time()
    pkt = _packet(recv_unix=ahora, xmit_unix=ahora)
    monkeypatch.setattr(socket, "socket", lambda *a, **k: _FakeSocket(pkt, ahora))
    offset = query_ntp_offset("x", 1.0)
    assert offset is not None
    # Un offset de más de un minuto contra un servidor sincronizado sería el fallo antiguo.
    assert abs(offset) < 60_000


def test_fallo_de_red_devuelve_none(monkeypatch):
    """ADR-0006: sin calibración, `None`. Nunca un cero que finja estar sincronizado."""

    def boom(*a, **k):
        raise OSError("sin red")

    monkeypatch.setattr(socket, "socket", boom)
    assert query_ntp_offset("x", 1.0) is None


def test_respuesta_truncada_devuelve_none(monkeypatch):
    import time

    class Corto(_FakeSocket):
        def recvfrom(self, n):
            return b"\x1c" * 10, ("127.0.0.1", 123)

    monkeypatch.setattr(socket, "socket", lambda *a, **k: Corto(b"", time.time()))
    assert query_ntp_offset("x", 1.0) is None
