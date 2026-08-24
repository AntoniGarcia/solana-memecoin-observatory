"""Cliente WebSocket: backoff, huecos y detección de socket medio-abierto.

Todo con una fábrica de conexión falsa: sin red, determinista y rápido. Probar la reconexión
contra el servidor real sería, además de lento, una forma eficaz de ganarse el ban de una hora
que avisa §4 Sprint 1.
"""

import asyncio
import json

import pytest

from memecoin.clock import Clock, ClockReading
from memecoin.config import PumpPortalConfig
from memecoin.ingest.pumpportal import Connected, ConnectionGap, PumpPortalClient, RawMessage


class FakeWS:
    """WebSocket falso guionizado. `None` en el guion = silencio (socket medio-abierto)."""

    def __init__(self, script, sent):
        self._script = list(script)
        self._sent = sent

    async def send(self, msg):
        self._sent.append(json.loads(msg))

    async def recv(self):
        if not self._script:
            raise ConnectionError("stream agotado")
        item = self._script.pop(0)
        if item is None:
            await asyncio.sleep(3600)  # nunca responde: dispara el stale_timeout
        if isinstance(item, Exception):
            raise item
        return json.dumps(item)


class FakeConnect:
    """Fábrica que devuelve una conexión distinta por intento."""

    def __init__(self, scripts):
        self.scripts = list(scripts)
        self.attempts = 0
        self.sent: list = []

    def __call__(self, *args, **kwargs):
        self.attempts += 1
        script = self.scripts.pop(0) if self.scripts else [ConnectionError("sin guion")]
        return _Ctx(FakeWS(script, self.sent))


class _Ctx:
    def __init__(self, ws):
        self._ws = ws

    async def __aenter__(self):
        return self._ws

    async def __aexit__(self, *a):
        return False


class StepClock(Clock):
    """Reloj determinista: cada lectura avanza 10 ms."""

    def __init__(self):
        super().__init__()
        self._n = 0

    def read(self):
        self._n += 1
        return ClockReading(
            t_mono_ns=self._n * 10_000_000, t_wall_ns=1_755_000_000_000_000_000, clock_offset_ms=0.0
        )

    def start(self):
        return

    def stop(self):
        return


async def _collect(client, n, timeout=5.0):
    out = []

    async def run():
        async for item in client.run():
            out.append(item)
            if len(out) >= n:
                client.stop()
                return

    await asyncio.wait_for(run(), timeout=timeout)
    return out


async def test_se_suscribe_a_ambos_canales():
    """subscribeMigration no es opcional: sin él no hay etiqueta de graduación."""
    cfg = PumpPortalConfig(backoff_initial_s=0.001, backoff_max_s=0.002)
    conn = FakeConnect([[{"txType": "create", "mint": "M1"}]])
    client = PumpPortalClient(
        cfg, StepClock(), connect_factory=conn, sleep=lambda d: asyncio.sleep(0)
    )
    await _collect(client, 2)
    assert conn.sent == [{"method": "subscribeNewToken"}, {"method": "subscribeMigration"}]


async def test_entrega_mensajes_con_su_instante_de_recepcion():
    cfg = PumpPortalConfig()
    conn = FakeConnect([[{"txType": "create", "mint": "M1"}, {"txType": "migrate", "mint": "M1"}]])
    client = PumpPortalClient(
        cfg, StepClock(), connect_factory=conn, sleep=lambda d: asyncio.sleep(0)
    )
    items = await _collect(client, 3)
    msgs = [i for i in items if isinstance(i, RawMessage)]
    assert [m.payload["txType"] for m in msgs] == ["create", "migrate"]
    # Cada mensaje lleva SU instante, no uno compartido.
    assert msgs[0].clock.t_mono_ns != msgs[1].clock.t_mono_ns


async def test_reconecta_y_registra_el_hueco():
    """El hueco es una fila de primera clase: la métrica del sprint se calcula sobre ella."""
    cfg = PumpPortalConfig(backoff_initial_s=0.001, backoff_max_s=0.002)
    conn = FakeConnect(
        [
            [ConnectionError("caida")],
            [{"txType": "create", "mint": "M2"}],
        ]
    )
    client = PumpPortalClient(
        cfg, StepClock(), connect_factory=conn, sleep=lambda d: asyncio.sleep(0)
    )
    items = await _collect(client, 4)

    gaps = [i for i in items if isinstance(i, ConnectionGap)]
    assert len(gaps) == 1
    assert gaps[0].gap_ms > 0
    assert gaps[0].reason == "ConnectionError"
    assert conn.attempts == 2


async def test_la_primera_conexion_no_es_un_hueco():
    cfg = PumpPortalConfig()
    conn = FakeConnect([[{"txType": "create", "mint": "M1"}]])
    client = PumpPortalClient(
        cfg, StepClock(), connect_factory=conn, sleep=lambda d: asyncio.sleep(0)
    )
    items = await _collect(client, 2)
    assert not [i for i in items if isinstance(i, ConnectionGap)]
    assert isinstance(items[0], Connected)


async def test_detecta_socket_medio_abierto():
    """Un TCP vivo para el SO y muerto para los datos: sin esto, horas de silencio sin error."""
    cfg = PumpPortalConfig(stale_timeout_s=0.05, backoff_initial_s=0.001, backoff_max_s=0.002)
    conn = FakeConnect(
        [
            [None],  # conecta, se suscribe y nunca responde
            [{"txType": "create", "mint": "M3"}],
        ]
    )
    client = PumpPortalClient(
        cfg, StepClock(), connect_factory=conn, sleep=lambda d: asyncio.sleep(0)
    )
    items = await _collect(client, 4)

    gaps = [i for i in items if isinstance(i, ConnectionGap)]
    assert gaps and gaps[0].reason == "stale_no_messages"
    assert any(isinstance(i, RawMessage) for i in items)


async def test_mensaje_no_json_no_tumba_el_cliente():
    cfg = PumpPortalConfig()
    conn = FakeConnect([[{"ok": 1}]])
    client = PumpPortalClient(
        cfg, StepClock(), connect_factory=conn, sleep=lambda d: asyncio.sleep(0)
    )

    original = FakeWS.recv

    async def recv_basura(self):
        self._script.pop(0) if self._script else None
        return "<html>502 Bad Gateway</html>"

    FakeWS.recv = recv_basura
    try:
        items = await _collect(client, 2)
    finally:
        FakeWS.recv = original
    msgs = [i for i in items if isinstance(i, RawMessage)]
    assert msgs and "_unparsed_text" in msgs[0].payload


@pytest.mark.parametrize("attempt", [0, 1, 5, 20])
async def test_backoff_con_jitter_dentro_del_cap(attempt):
    """Jitter completo: uniforme en [0, cap], y el cap nunca supera backoff_max_s."""
    cfg = PumpPortalConfig(backoff_initial_s=1.0, backoff_max_s=60.0, backoff_factor=2.0)
    client = PumpPortalClient(cfg, StepClock(), connect_factory=FakeConnect([]))
    delays = [client._backoff_delay(attempt) for _ in range(200)]
    cap = min(60.0, 1.0 * 2.0**attempt)
    assert all(0.0 <= d <= cap for d in delays)
    if attempt >= 5:
        assert max(delays) > cap * 0.5  # hay dispersión real, no un valor fijo


async def test_backoff_se_reinicia_tras_conexion_sana():
    """Si no se reinicia, una caída aislada deja el backoff alto para siempre."""
    cfg = PumpPortalConfig(backoff_initial_s=0.001, backoff_max_s=0.002)
    conn = FakeConnect(
        [
            [ConnectionError("1")],
            [{"txType": "create", "mint": "A"}],
            [ConnectionError("2")],
            [{"txType": "create", "mint": "B"}],
        ]
    )
    client = PumpPortalClient(
        cfg, StepClock(), connect_factory=conn, sleep=lambda d: asyncio.sleep(0)
    )
    items = await _collect(client, 8)
    gaps = [i for i in items if isinstance(i, ConnectionGap)]
    # La propiedad que importa: TODO hueco ocurre en el intento 1, nunca en el 2 o el 3.
    # Si el contador no se reiniciara tras cada conexión sana, iría creciendo (1, 2, 3...) y
    # una caída aislada dejaría el backoff alto para el resto de la vida del proceso.
    assert len(gaps) >= 2
    assert all(g.attempt == 1 for g in gaps), [g.attempt for g in gaps]
