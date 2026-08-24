"""Price tracker — el registro contrafactual del Sprint 3.

§4 Sprint 3 lo llama "el sprint que produce el activo real del proyecto", y con razón: es lo que
convierte "graduó / no graduó" en una serie de precios. Sin esto, todo el análisis del Sprint 1
—incluido el lift de Telegram— habla de un **proxy**, no de dinero. Un token puede graduar y
arruinarte igual si entraste arriba.

Se sigue a **todo** candidato, aceptado y rechazado. Seguir sólo a los aceptados destruiría el
valor del registro: sin saber qué hicieron los rechazados no hay contrafactual, no se puede
comparar contra el brazo aleatorio de [ADR-0010] y el filtro es incontrastable por construcción.

**Los lotes son la razón de que esto sea asequible** ([ADR-0001] punto 2). Una llamada
`getMultipleAccounts` cubre 100 curvas: a ~55.000 lanzamientos/día y 7 checkpoints, seguir a
todos son ~3.850 llamadas/día en vez de 385.000. Y hay un beneficio que no es de coste: las 100
cuentas de un lote se leen **en el mismo slot**, así que los precios de un checkpoint son
comparables entre sí. Muestrear token a token daría instantes distintos comparados como si
fueran simultáneos, que es un sesgo silencioso y difícil de deshacer después.

El planificador es un montículo por instante de vencimiento. Como el retraso de cada checkpoint
es fijo, se despierta cada `tick_s`, saca todo lo vencido y lo agrupa. Cada fila guarda el
tiempo **realmente** transcurrido desde el lanzamiento, no el nominal: si el sistema va cargado,
el "precio a 1 minuto" puede haberse leído a los 70 segundos, y el análisis tiene derecho a
saberlo en vez de creerse la etiqueta.
"""

from __future__ import annotations

import asyncio
import contextlib
import heapq
import time

from ..clock import Clock
from ..config import TrackingConfig
from ..events import build_price_event
from ..logging_setup import get_logger
from ..rpc.client import MAX_ACCOUNTS_PER_CALL, BudgetExceeded, SolanaRpcClient
from .curve import parse_curve_account

log = get_logger(__name__)


class PriceTracker:
    """Programa checkpoints por token y lee las curvas en lote."""

    def __init__(
        self,
        config: TrackingConfig,
        rpc: SolanaRpcClient,
        clock: Clock,
        run_id: str,
        emit,
        next_seq,
    ) -> None:
        self._cfg = config
        self._rpc = rpc
        self._clock = clock
        self._run_id = run_id
        self._emit = emit
        self._next_seq = next_seq
        # (vence_en_mono, mint, curve_key, etiqueta, lanzado_en_mono)
        self._heap: list[tuple[float, str, str, str, float]] = []
        self._task: asyncio.Task | None = None
        self._seguidos = 0
        self._checkpoints_hechos = 0
        self._checkpoints_fallidos = 0
        self._descartados_por_tope = 0
        self._lotes = 0

    # --- Programación ------------------------------------------------------------------------

    def track(self, mint: str, bonding_curve_key: str | None) -> bool:
        """Programa toda la serie de checkpoints de un token. No bloquea ni hace red."""
        if not self._cfg.enabled or not mint or not bonding_curve_key:
            return False
        # Tope de seguridad: cada token pendiente ocupa memoria hasta su último checkpoint, y con
        # el de 24 h eso son muchas horas. Si se desborda, se descarta y **se cuenta**; nunca en
        # silencio, porque un descarte es pérdida de registro contrafactual.
        if len(self._heap) >= self._cfg.max_pending:
            self._descartados_por_tope += 1
            return False
        ahora = time.monotonic()
        for etiqueta, minutos in self._cfg.checkpoints():
            heapq.heappush(
                self._heap, (ahora + minutos * 60.0, mint, bonding_curve_key, etiqueta, ahora)
            )
        self._seguidos += 1
        return True

    def _vencidos(self, ahora: float, tope: int) -> list[tuple[float, str, str, str, float]]:
        salida = []
        while self._heap and self._heap[0][0] <= ahora and len(salida) < tope:
            salida.append(heapq.heappop(self._heap))
        return salida

    # --- Lectura en lote ---------------------------------------------------------------------

    async def _procesar_lote(self, lote: list[tuple[float, str, str, str, float]]) -> None:
        """Una llamada RPC para hasta 100 curvas. Todas en el mismo slot."""
        claves = [x[2] for x in lote]
        try:
            cuentas = await self._rpc.get_multiple_accounts(
                claves, encoding="base64", category="tracking"
            )
        except BudgetExceeded as exc:
            # Sin presupuesto no se reintenta: se registra el hueco y se sigue. Reintentar
            # gastaría el crédito que hace falta para cerrar los seguimientos ya empezados.
            self._checkpoints_fallidos += len(lote)
            log.warning("tracking_sin_presupuesto", extra={"n": len(lote), "error": str(exc)[:120]})
            return
        except Exception as exc:
            self._checkpoints_fallidos += len(lote)
            log.warning("tracking_lote_fallido", extra={"n": len(lote), "error": str(exc)[:120]})
            return

        self._lotes += 1
        ahora = time.monotonic()
        lectura = self._clock.read()
        for (_, mint, curva, etiqueta, lanzado), cuenta in zip(lote, cuentas, strict=False):
            estado, error = parse_curve_account(cuenta)
            fila: dict = {
                "bonding_curve_key": curva,
                "checkpoint": etiqueta,
                # Nominal contra real: si el sistema va cargado, el "precio a 1 min" puede ser
                # de los 70 s. El análisis tiene derecho a saberlo.
                "edad_real_s": round(ahora - lanzado, 2),
                "price_ok": error is None,
            }
            if error:
                fila["price_error"] = error
                self._checkpoints_fallidos += 1
            else:
                fila.update(estado.to_dict())
                self._checkpoints_hechos += 1
            self._emit(
                build_price_event(
                    mint=mint,
                    price=fila,
                    clock=lectura,
                    run_id=self._run_id,
                    seq=self._next_seq(),
                )
            )

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(self._cfg.tick_s)
            ahora = time.monotonic()
            # Se procesa en lotes del tamaño del protocolo hasta vaciar lo vencido: si se acumuló
            # trabajo, se recupera en este tick en vez de arrastrar el retraso indefinidamente.
            while True:
                lote = self._vencidos(ahora, MAX_ACCOUNTS_PER_CALL)
                if not lote:
                    break
                await self._procesar_lote(lote)

    # --- Ciclo de vida -----------------------------------------------------------------------

    async def __aenter__(self) -> PriceTracker:
        if self._cfg.enabled:
            self._task = asyncio.create_task(self._loop(), name="price-tracker")
        return self

    async def __aexit__(self, *exc_info) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
            self._task = None

    def stats(self) -> dict:
        return {
            "tracking_tokens": self._seguidos,
            "tracking_pendientes": len(self._heap),
            "tracking_checkpoints_ok": self._checkpoints_hechos,
            "tracking_checkpoints_fallidos": self._checkpoints_fallidos,
            "tracking_lotes": self._lotes,
            "tracking_descartados_por_tope": self._descartados_por_tope,
            # Cuántas curvas por llamada. Si baja de ~10 el ahorro de ADR-0001 se está perdiendo
            # y hay que subir `tick_s`.
            "tracking_curvas_por_lote": (
                round((self._checkpoints_hechos + self._checkpoints_fallidos) / self._lotes, 1)
                if self._lotes
                else 0.0
            ),
        }


__all__ = ["PriceTracker"]
