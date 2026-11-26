"""FILTRO 1 — screening on-chain. Etapa templada (ADR-0004).

Tres llamadas RPC por token, exactamente las de §4 Sprint 2:

    getAccountInfo(mint, jsonParsed)   -> mintAuthority, freezeAuthority, supply, extensiones
    getTokenLargestAccounts(mint)      -> top-20 token accounts
    getMultipleAccounts([top20])       -> owners reales, para agrupar

Y después la parte que §2.2 subraya y que es fácil hacer mal: **agrupar por owner, no por token
account**, y **excluir la cuenta de la bonding curve**. Lo segundo lo tenemos regalado — el payload
de creación trae `bondingCurveKey`, así que sabemos exactamente qué owner excluir sin heurísticas.

Nada de esto está en el camino crítico: se ejecuta en un pool acotado detrás de la cuota RPS y del
contable de créditos, y su latencia se **mide y registra** en vez de presupuestarse.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from ..logging_setup import get_logger
from ..rpc.client import BudgetExceeded, RpcError, SolanaRpcClient
from . import rules as R

log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class ScreeningRequest:
    mint: str
    bonding_curve_key: str | None = None


def _parse_mint_account(value: dict | None) -> dict:
    """Extrae los campos del mint. Defensivo: la forma exacta la fija el nodo, no nosotros."""
    if not value:
        return {"screening_ok": False, "screening_error": "mint_no_encontrado"}
    data = value.get("data") or {}
    parsed = data.get("parsed") if isinstance(data, dict) else None
    info = (parsed or {}).get("info") if isinstance(parsed, dict) else None
    if not isinstance(info, dict):
        return {"screening_ok": False, "screening_error": "mint_no_parseable"}

    extensiones = [
        e.get("extension")
        for e in (info.get("extensions") or [])
        if isinstance(e, dict) and e.get("extension")
    ]
    supply = info.get("supply")
    return {
        "screening_ok": True,
        "mint_authority": info.get("mintAuthority"),
        "freeze_authority": info.get("freezeAuthority"),
        "supply": int(supply) if supply is not None else None,
        "decimals": info.get("decimals"),
        "token_program": value.get("owner"),
        "is_token_2022": value.get("owner") == R.TOKEN_2022_PROGRAM,
        "extensions": extensiones,
    }


def _owners_from_accounts(addresses: list[str], accounts: list[dict | None]) -> dict[str, str]:
    """Empareja direcciones con el owner de cada token account."""
    salida: dict[str, str] = {}
    for addr, acc in zip(addresses, accounts, strict=False):
        if not acc:
            continue
        info = ((acc.get("data") or {}).get("parsed") or {}).get("info") or {}
        owner = info.get("owner")
        if owner:
            salida[addr] = owner
    return salida


class OnchainScreener:
    """Ejecuta el screening de un token. Sin estado entre tokens salvo la caché."""

    def __init__(
        self,
        client: SolanaRpcClient,
        thresholds: R.ConcentrationThresholds | None = None,
        cache_size: int = 20_000,
    ) -> None:
        self._rpc = client
        self._th = thresholds or R.ConcentrationThresholds()
        # Caché LRU sencilla (§4 Sprint 2). Un mismo mint puede llegar por varios caminos.
        self._cache: dict[str, dict] = {}
        self._cache_size = cache_size
        self._hits = 0
        self._misses = 0
        self._budget_rejects = 0
        self._errors = 0

    async def screen(self, req: ScreeningRequest) -> dict:
        """Devuelve el resultado del screening. Nunca lanza: los fallos van en el propio dict.

        Que no lance es deliberado — un fallo de RPC no puede tumbar la etapa templada, y un
        screening fallido es un dato del registro contrafactual, no una excepción que se pierde.
        """
        if req.mint in self._cache:
            self._hits += 1
            return dict(self._cache[req.mint])
        self._misses += 1

        t0 = time.perf_counter()
        resultado: dict = {"mint": req.mint, "screening_ok": False}
        try:
            # 1) Datos del mint.
            valor = await self._rpc.get_account_info(req.mint)
            resultado.update(_parse_mint_account(valor))
            if not resultado.get("screening_ok"):
                return self._finish(req.mint, resultado, t0)

            # 2) Mayores tenedores (token accounts, no owners).
            largest = await self._rpc.get_token_largest_accounts(req.mint)
            direcciones = [a["address"] for a in largest if a.get("address")]
            resultado["n_largest_accounts"] = len(direcciones)

            # 3) Owners reales de esas token accounts.
            owners: dict[str, str] = {}
            if direcciones:
                cuentas = await self._rpc.get_multiple_accounts(direcciones)
                owners = _owners_from_accounts(direcciones, cuentas)
            resultado["n_owners_resueltos"] = len(owners)

            # 4) Concentración por owner, excluyendo la curva (§2.2).
            excluidos: set[str] = set()
            if req.bonding_curve_key:
                excluidos.add(req.bonding_curve_key)
            saldo_curva = sum(
                int(a.get("amount") or 0)
                for a in largest
                if owners.get(a.get("address")) in excluidos
            )
            top_cantidad, detalle = R.concentration_by_owner(
                largest, owners, excluidos, top_n=self._th.top_n
            )
            resultado.update({f"conc_{k}": v for k, v in detalle.items()})
            resultado["curve_balance"] = saldo_curva

            supply = resultado.get("supply") or 0
            circulante = max(0, supply - saldo_curva)
            resultado["circulating_supply"] = circulante
            resultado["circulating_pct"] = round(circulante / supply, 6) if supply else None

            # ADR-0003: sin float suficiente, la concentración es ruido. `None` explícito con
            # motivo, nunca un número que finja ser una medición.
            if supply and circulante / supply >= self._th.min_float_pct and circulante > 0:
                resultado["top10_pct_by_owner"] = round(top_cantidad / circulante, 6)
                # El top-1 es la parte que SÍ varía cuando el top-N está saturado: con 3 owners,
                # "el top-10 tiene el 100%" no dice nada, pero que el mayor tenga el 90% o el 40%
                # dice mucho. Se registra sin que decida nada todavía (ADR-0002).
                resultado["top1_pct_by_owner"] = round(detalle["top1"] / circulante, 6)
                resultado["top10_pct_total_supply"] = round(top_cantidad / supply, 6)
                resultado["top1_pct_total_supply"] = round(detalle["top1"] / supply, 6)
                resultado["concentration_status"] = "medida"
            else:
                resultado["top10_pct_by_owner"] = None
                resultado["top10_pct_total_supply"] = None
                resultado["top1_pct_total_supply"] = None
                resultado["concentration_status"] = R.R_INSUFFICIENT_FLOAT

        except BudgetExceeded as exc:
            self._budget_rejects += 1
            resultado.update({"screening_ok": False, "screening_error": f"presupuesto: {exc}"})
        except RpcError as exc:
            self._errors += 1
            resultado.update({"screening_ok": False, "screening_error": f"rpc: {exc}"})
        except Exception as exc:
            self._errors += 1
            resultado.update(
                {"screening_ok": False, "screening_error": f"{type(exc).__name__}: {exc}"[:200]}
            )

        return self._finish(req.mint, resultado, t0)

    def _finish(self, mint: str, resultado: dict, t0: float) -> dict:
        resultado["screening_ms"] = round((time.perf_counter() - t0) * 1000, 2)
        # Las reglas se evalúan siempre, incluso si el screening falló: el veredicto UNKNOWN
        # también es información para el registro contrafactual.
        resultado.update(R.evaluate(resultado, self._th).to_dict())
        if len(self._cache) >= self._cache_size:
            # LRU pobre pero suficiente: tira la mitad más antigua por orden de inserción.
            for k in list(self._cache)[: self._cache_size // 2]:
                del self._cache[k]
        self._cache[mint] = dict(resultado)
        return resultado

    def stats(self) -> dict:
        total = self._hits + self._misses
        return {
            "screening_cache_hits": self._hits,
            "screening_cache_misses": self._misses,
            "screening_cache_hit_pct": round(100 * self._hits / total, 2) if total else 0.0,
            "screening_budget_rejects": self._budget_rejects,
            "screening_errors": self._errors,
        }
