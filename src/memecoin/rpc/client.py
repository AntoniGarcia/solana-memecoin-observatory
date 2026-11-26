"""Cliente JSON-RPC de Solana con cuota y contabilidad.

Tres cosas que un `httpx.post` suelto no hace y aquí son obligatorias:

1. **Cuota** (ADR-0004): token-bucket dimensionado a los RPS del proveedor. El endpoint público
   devuelve 429 en `getTokenLargestAccounts` prácticamente a la primera —comprobado— y Helius Free
   son 10 RPS.
2. **Contabilidad de créditos** (ADR-0001): cada llamada se cobra antes de salir y se rechaza si no
   cabe en el presupuesto del mes.
3. **`get_multiple_accounts` por lotes de 100**: es la palanca que divide entre ~100 el coste del
   seguimiento de precios del Sprint 3. El troceado va aquí para que quien lo use no tenga que
   acordarse del límite del protocolo.

Reintentos: sólo ante 429 y 5xx, con backoff y jitter, y con un tope bajo. Reintentar mucho contra
un proveedor que ya nos está limitando es la forma de convertir un rate limit en un ban.
"""

from __future__ import annotations

import asyncio
import contextlib
import random
import time
from typing import Any

import httpx

from ..logging_setup import get_logger
from .credits import BudgetExceeded, CreditAccountant
from .ratelimit import TokenBucket

log = get_logger(__name__)

# Límite del protocolo: `getMultipleAccounts` acepta como máximo 100 cuentas por llamada.
MAX_ACCOUNTS_PER_CALL = 100


class RpcError(Exception):
    """Error devuelto por el nodo (campo `error` del JSON-RPC)."""

    def __init__(self, code: int, message: str, method: str = "") -> None:
        super().__init__(f"{method}: [{code}] {message}")
        self.code = code
        self.message = message
        self.method = method


class SolanaRpcClient:
    """Cliente asíncrono. Usar como context manager."""

    def __init__(
        self,
        url: str,
        rate_rps: float = 8.0,
        accountant: CreditAccountant | None = None,
        timeout_s: float = 15.0,
        max_retries: int = 2,
        commitment: str = "confirmed",
    ) -> None:
        self._url = url
        self._bucket = TokenBucket(rate_rps)
        self._accountant = accountant or CreditAccountant()
        self._timeout = timeout_s
        self._max_retries = max_retries
        self._commitment = commitment
        self._client: httpx.AsyncClient | None = None
        self._id = 0
        self._calls = 0
        self._errors = 0
        self._rate_limited = 0
        self._latency_ms: list[float] = []

    async def __aenter__(self) -> SolanaRpcClient:
        self._client = httpx.AsyncClient(
            timeout=self._timeout,
            headers={"content-type": "application/json"},
            limits=httpx.Limits(max_connections=16, max_keepalive_connections=8),
        )
        return self

    async def __aexit__(self, *exc_info) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    @property
    def accountant(self) -> CreditAccountant:
        return self._accountant

    def _next_id(self) -> int:
        self._id += 1
        return self._id

    async def call(self, method: str, params: list, category: str = "screening") -> Any:
        """Una llamada JSON-RPC. Lanza `BudgetExceeded`, `RpcError` o `httpx.HTTPError`."""
        if self._client is None:
            raise RuntimeError("usa SolanaRpcClient como context manager")

        intento = 0
        while True:
            # Se cobra POR INTENTO, no por llamada lógica. Los proveedores facturan por petición
            # HTTP: si un reintento cuenta gratis en nuestra contabilidad, el consumo real se
            # dispara justo cuando algo va mal —que es cuando más reintentos hay— y el techo de
            # ADR-0001 deja de proteger nada. Medido: 15 peticiones para 6 llamadas lógicas.
            # Cobrar antes de la cuota: sin presupuesto no tiene sentido esperar al bucket.
            await self._accountant.charge_async(method, category=category)
            await self._bucket.acquire()
            t0 = time.perf_counter()
            try:
                resp = await self._client.post(
                    self._url,
                    json={
                        "jsonrpc": "2.0",
                        "id": self._next_id(),
                        "method": method,
                        "params": params,
                    },
                )
            except httpx.HTTPError:
                self._errors += 1
                if intento >= self._max_retries:
                    raise
                intento += 1
                await asyncio.sleep(self._backoff(intento))
                continue

            self._calls += 1
            self._latency_ms.append((time.perf_counter() - t0) * 1000)
            if len(self._latency_ms) > 5000:
                del self._latency_ms[:2500]

            if resp.status_code == 429 or resp.status_code >= 500:
                self._rate_limited += resp.status_code == 429
                if intento >= self._max_retries:
                    self._errors += 1
                    raise RpcError(resp.status_code, "rate limited o error del servidor", method)
                intento += 1
                # Respetar Retry-After si lo mandan: discutirlo con el proveedor es mala idea.
                espera = self._backoff(intento)
                with contextlib.suppress(ValueError, TypeError):
                    if (ra := resp.headers.get("retry-after")) is not None:
                        espera = max(espera, float(ra))
                log.warning(
                    "rpc_retry",
                    extra={
                        "method": method,
                        "status": resp.status_code,
                        "espera_s": round(espera, 2),
                    },
                )
                await asyncio.sleep(espera)
                continue

            resp.raise_for_status()
            payload = resp.json()
            if not isinstance(payload, dict):
                raise RpcError(-1, "respuesta JSON-RPC no es objeto", method)
            if "error" in payload:
                self._errors += 1
                err = payload["error"]
                # 429 dentro de un 200: el endpoint público de Solana lo hace.
                if err.get("code") == 429 and intento < self._max_retries:
                    self._rate_limited += 1
                    intento += 1
                    await asyncio.sleep(self._backoff(intento))
                    continue
                raise RpcError(err.get("code", -1), str(err.get("message", ""))[:200], method)
            if "result" not in payload:
                raise RpcError(-1, "respuesta JSON-RPC sin result", method)
            return payload["result"]

    def _backoff(self, intento: int) -> float:
        # Jitter completo, igual que en el cliente WebSocket y por la misma razón.
        return random.uniform(0, min(8.0, 0.5 * 2**intento))  # noqa: S311

    # --- Métodos de conveniencia -----------------------------------------------------------

    async def get_account_info(self, pubkey: str, encoding: str = "jsonParsed") -> dict | None:
        r = await self.call(
            "getAccountInfo", [pubkey, {"encoding": encoding, "commitment": self._commitment}]
        )
        return (r or {}).get("value")

    async def get_signatures_for_address(
        self,
        address: str,
        *,
        limit: int = 100,
        before: str | None = None,
        until: str | None = None,
    ) -> list[dict]:
        options: dict[str, Any] = {"commitment": "finalized", "limit": limit}
        if before:
            options["before"] = before
        if until:
            options["until"] = until
        result = await self.call("getSignaturesForAddress", [address, options], category="wallets")
        if not isinstance(result, list):
            raise RpcError(-1, "lista de firmas inválida", "getSignaturesForAddress")
        return result

    async def get_transaction(self, signature: str) -> dict | None:
        return await self.call(
            "getTransaction",
            [
                signature,
                {
                    "encoding": "jsonParsed",
                    "commitment": "finalized",
                    # jsonParsed keeps account keys and balance metadata usable for v1.
                    "maxSupportedTransactionVersion": 1,
                },
            ],
            category="wallets",
        )

    async def get_token_largest_accounts(self, mint: str) -> list[dict]:
        r = await self.call("getTokenLargestAccounts", [mint, {"commitment": self._commitment}])
        return (r or {}).get("value") or []

    async def get_multiple_accounts(
        self, pubkeys: list[str], encoding: str = "jsonParsed", category: str = "screening"
    ) -> list[dict | None]:
        """Lee N cuentas troceando en lotes de 100 (límite del protocolo).

        Ésta es la palanca de ADR-0001: leer 100 curvas de bonding en una llamada en vez de 100.
        Beneficio secundario que no es menor — todas las cuentas de un lote se leen en el **mismo
        slot**, lo que elimina el sesgo de muestrear tokens en instantes distintos y compararlos
        como si fueran simultáneos.
        """
        if not pubkeys:
            return []
        salida: list[dict | None] = []
        for i in range(0, len(pubkeys), MAX_ACCOUNTS_PER_CALL):
            lote = pubkeys[i : i + MAX_ACCOUNTS_PER_CALL]
            r = await self.call(
                "getMultipleAccounts",
                [lote, {"encoding": encoding, "commitment": self._commitment}],
                category=category,
            )
            salida.extend((r or {}).get("value") or [None] * len(lote))
        return salida

    async def get_multiple_accounts_with_context(
        self,
        pubkeys: list[str],
        encoding: str = "base64",
        category: str = "tracking",
    ) -> tuple[list, list]:
        accounts, slots = [], []
        for i in range(0, len(pubkeys), MAX_ACCOUNTS_PER_CALL):
            batch = pubkeys[i : i + MAX_ACCOUNTS_PER_CALL]
            result = await self.call(
                "getMultipleAccounts",
                [batch, {"encoding": encoding, "commitment": self._commitment}],
                category=category,
            )
            values = (result or {}).get("value")
            slot = (result or {}).get("context", {}).get("slot")
            if not isinstance(values, list) or len(values) != len(batch) or slot is None:
                raise RpcError(-1, "lote o slot incompleto", "getMultipleAccounts")
            accounts.extend(values)
            slots.extend([slot] * len(values))
        return accounts, slots

    def stats(self) -> dict:
        lat = sorted(self._latency_ms)
        p = lambda q: (  # noqa: E731
            round(lat[min(len(lat) - 1, int(q * (len(lat) - 1)))], 1) if lat else 0.0
        )
        s = {
            "rpc_calls": self._calls,
            "rpc_errors": self._errors,
            "rpc_rate_limited": self._rate_limited,
            "rpc_latency_p50_ms": p(0.50),
            "rpc_latency_p95_ms": p(0.95),
        }
        s.update(self._accountant.stats())
        s.update(self._bucket.stats())
        return s


__all__ = [
    "MAX_ACCOUNTS_PER_CALL",
    "BudgetExceeded",
    "CreditAccountant",
    "RpcError",
    "SolanaRpcClient",
]
