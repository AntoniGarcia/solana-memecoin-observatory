"""Price tracker — Sprint 3, el registro contrafactual.

Lo que se prueba aquí es el planificador y el loteo, no la red: el RPC va sustituido por uno
falso que cuenta llamadas.
"""

import asyncio
import base64
import struct

import pytest

from memecoin.clock import ClockReading
from memecoin.config import TrackingConfig
from memecoin.tracking.curve import BONDING_CURVE_DISCRIMINATOR
from memecoin.tracking.tracker import PriceTracker


def _cuenta_curva():
    crudo = (
        BONDING_CURVE_DISCRIMINATOR
        + struct.pack(
            "<QQQQQ", 1_073_000_000_000_000, 30_000_000_001, 793_100_000_000_000, 1, 10**15
        )
        + b"\x00"
    )
    return {"data": [base64.b64encode(crudo).decode(), "base64"]}


class _FakeClock:
    def read(self):
        return ClockReading(t_mono_ns=1, t_wall_ns=2, clock_offset_ms=0.0)


class FakeRpc:
    """Cuenta llamadas y cuántas cuentas pidió cada una: es lo que mide el ahorro de ADR-0001."""

    def __init__(self, fail=None):
        self.llamadas: list[int] = []
        self._fail = fail

    async def get_multiple_accounts(self, pubkeys, encoding="jsonParsed", category="screening"):
        self.llamadas.append(len(pubkeys))
        if self._fail:
            raise self._fail
        return [_cuenta_curva() for _ in pubkeys]


def _tracker(rpc, **kw):
    cfg = TrackingConfig(enabled=True, tick_s=0.05, **kw)
    emitidos: list[dict] = []
    it = iter(range(1, 10**6))
    return (
        PriceTracker(cfg, rpc, _FakeClock(), "r", emitidos.append, lambda: next(it)),
        emitidos,
    )


# --- Programación ----------------------------------------------------------------------------


def test_un_token_programa_todos_sus_checkpoints():
    t, _ = _tracker(FakeRpc(), checkpoints_min=(1, 5, 15, 30, 60, 360, 1440))
    assert t.track("MintA", "CurvaA") is True
    assert t.stats()["tracking_pendientes"] == 7


def test_sin_curva_no_se_puede_seguir():
    """El precio vive en la PDA. Sin `bondingCurveKey` no hay dónde mirar."""
    t, _ = _tracker(FakeRpc())
    assert t.track("MintA", None) is False
    assert t.track("MintA", "") is False


def test_el_tope_descarta_y_lo_CUENTA():
    """Un descarte silencioso es un agujero en el registro contrafactual que nadie ve."""
    t, _ = _tracker(FakeRpc(), checkpoints_min=(1,), max_pending=3)
    for i in range(10):
        t.track(f"Mint{i}", f"Curva{i}")
    s = t.stats()
    assert s["tracking_descartados_por_tope"] == 7
    assert s["tracking_tokens"] == 3


# --- Lectura en lote (ADR-0001 punto 2) --------------------------------------------------------


async def test_muchos_tokens_UNA_llamada():
    """La palanca entera de ADR-0001: 60 curvas en una sola peticion, no 60 peticiones.

    Sin esto, seguir a todos los candidatos cuesta dos ordenes de magnitud mas y no cabe en el
    tier gratuito ni de lejos.
    """
    rpc = FakeRpc()
    t, emitidos = _tracker(rpc, checkpoints_min=(0.0,))
    async with t:
        for i in range(60):
            t.track(f"Mint{i}", f"Curva{i}")
        await asyncio.sleep(0.25)
    assert len(rpc.llamadas) == 1, f"esperaba 1 llamada, hubo {len(rpc.llamadas)}"
    assert rpc.llamadas[0] == 60
    assert len(emitidos) == 60


async def test_se_trocea_en_el_limite_del_protocolo():
    """`getMultipleAccounts` admite 100 como maximo; 250 curvas son 3 llamadas, no un error."""
    rpc = FakeRpc()
    t, emitidos = _tracker(rpc, checkpoints_min=(0.0,))
    async with t:
        for i in range(250):
            t.track(f"Mint{i}", f"Curva{i}")
        await asyncio.sleep(0.4)
    assert rpc.llamadas == [100, 100, 50]
    assert len(emitidos) == 250


async def test_no_se_lee_antes_de_que_venza_el_checkpoint():
    rpc = FakeRpc()
    t, emitidos = _tracker(rpc, checkpoints_min=(10.0,))  # 10 minutos
    async with t:
        t.track("MintA", "CurvaA")
        await asyncio.sleep(0.2)
    assert rpc.llamadas == [] and emitidos == []


# --- Contenido de las filas --------------------------------------------------------------------


async def test_la_fila_lleva_precio_y_edad_REAL():
    """La etiqueta dice "t1m" pero el sistema puede ir cargado y haber leido a los 70 s.

    Guardar la edad real es lo que permite al analisis no creerse la etiqueta.
    """
    rpc = FakeRpc()
    t, emitidos = _tracker(rpc, checkpoints_min=(0.0,))
    async with t:
        t.track("MintA", "CurvaA")
        await asyncio.sleep(0.25)
    fila = emitidos[0]
    assert fila["event_type"] == "token_price"
    assert fila["mint"] == "MintA"
    assert fila["checkpoint"] == "t0m"
    assert fila["price_ok"] is True
    assert fila["price_sol"] == pytest.approx(0.000000027959, rel=1e-6)
    assert "edad_real_s" in fila


async def test_una_curva_ilegible_no_tumba_el_resto_del_lote():
    """Un fallo es una fila con `price_ok=false`, no una excepcion que se lleve 99 tokens."""

    class RpcMixto(FakeRpc):
        async def get_multiple_accounts(self, pubkeys, encoding="jsonParsed", category="screening"):
            self.llamadas.append(len(pubkeys))
            return [None if i == 0 else _cuenta_curva() for i in range(len(pubkeys))]

    rpc = RpcMixto()
    t, emitidos = _tracker(rpc, checkpoints_min=(0.0,))
    async with t:
        for i in range(5):
            t.track(f"Mint{i}", f"Curva{i}")
        await asyncio.sleep(0.25)
    assert len(emitidos) == 5
    fallidas = [e for e in emitidos if not e["price_ok"]]
    assert len(fallidas) == 1
    assert fallidas[0]["price_error"] == "curva_no_encontrada"


async def test_un_fallo_de_red_se_cuenta_y_no_mata_el_bucle():
    rpc = FakeRpc(fail=RuntimeError("nodo caido"))
    t, _ = _tracker(rpc, checkpoints_min=(0.0,))
    async with t:
        t.track("MintA", "CurvaA")
        await asyncio.sleep(0.25)
        assert t.stats()["tracking_checkpoints_fallidos"] == 1
        # El bucle sigue vivo: acepta y procesa lo siguiente.
        t.track("MintB", "CurvaB")
        await asyncio.sleep(0.25)
    assert len(rpc.llamadas) >= 2


async def test_desactivado_no_hace_nada():
    rpc = FakeRpc()
    cfg = TrackingConfig(enabled=False)
    t = PriceTracker(cfg, rpc, _FakeClock(), "r", lambda e: None, lambda: 1)
    async with t:
        assert t.track("MintA", "CurvaA") is False
        await asyncio.sleep(0.1)
    assert rpc.llamadas == []
