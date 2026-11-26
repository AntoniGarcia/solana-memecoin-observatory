"""Contable de créditos RPC — implementa el punto 3 de ADR-0001.

El problema que resuelve: la medición del día 1 dio **~38.700 lanzamientos/día**, que a 11
créditos por token son **~12,8 millones al mes** contra el millón del tier gratuito de Helius.
Sin un techo explícito, ese exceso se descubre por un 429 a mitad de mes o por una factura.

Y el modo de fallo importa más que el dinero: si el screening empieza a fallar cuando se agota
la cuota, los huecos del dataset se concentran en los días de más actividad —los informativos—,
y un dataset con ausencias correlacionadas con el mercado no es un dataset con menos filas, es
un dataset sesgado.

Así que el límite se hace **explícito y accionable**: el contable rechaza antes de gastar, y el
rechazo se cuenta y se registra. Quedarse sin presupuesto pasa a ser una decisión visible en vez de
un deterioro silencioso.

Los costes por método son **configurables y hay que verificarlos contra la facturación real de
Helius**. El valor por defecto (1 crédito) sale de la aritmética de §6.1 —"4 créditos por
token" para 4 llamadas— y es una suposición, no un dato medido.
"""

from __future__ import annotations

import threading
import time

from ..logging_setup import get_logger

log = get_logger(__name__)

# Coste por llamada, en créditos. VERIFICAR contra la documentación de facturación de Helius:
# esta tabla sale de dividir "4 créditos por token" de §6.1 entre las 4 llamadas del screening.
DEFAULT_COSTS: dict[str, int] = {
    "getAccountInfo": 1,
    "getTokenLargestAccounts": 1,
    "getMultipleAccounts": 1,
    "getTokenSupply": 1,
    "getBalance": 1,
    "getSlot": 1,
    "getProgramAccounts": 10,  # mucho más caro en todos los proveedores
}


class BudgetExceeded(Exception):
    """No queda presupuesto de créditos. No es un error de red: es una decisión del contable."""


class CreditAccountant:
    """Lleva la cuenta del consumo mensual y rechaza al llegar al techo.

    Thread-safe: lo consultan la etapa templada y el hilo de informes.
    """

    def __init__(
        self,
        monthly_limit: int = 1_000_000,
        costs: dict[str, int] | None = None,
        reserve_pct: float = 0.05,
    ) -> None:
        self._limit = monthly_limit
        self._costs = dict(costs or DEFAULT_COSTS)
        # Reserva: se corta antes del 100% para dejar margen a lo que sí es imprescindible
        # (p. ej. cerrar el seguimiento de tokens ya empezados) en vez de quedarse a cero de golpe.
        self._reserve = int(monthly_limit * reserve_pct)
        self._spent = 0
        self._by_method: dict[str, int] = {}
        self._by_category: dict[str, int] = {}
        self._rejected = 0
        self._period = self._current_period()
        self._lock = threading.Lock()

    @staticmethod
    def _current_period() -> str:
        return time.strftime("%Y-%m", time.gmtime())

    def cost_of(self, method: str) -> int:
        return self._costs.get(method, 1)

    def _roll_period_if_needed(self) -> None:
        """Reinicia el contador al cambiar de mes. Se llama con el lock tomado."""
        ahora = self._current_period()
        if ahora != self._period:
            log.info(
                "credit_period_rollover",
                extra={"periodo_anterior": self._period, "gastado": self._spent},
            )
            self._period = ahora
            self._spent = 0
            self._by_method = {}
            self._by_category = {}

    @property
    def available(self) -> int:
        with self._lock:
            self._roll_period_if_needed()
            return max(0, self._limit - self._reserve - self._spent)

    def can_afford(self, method: str, n: int = 1) -> bool:
        return self.available >= self.cost_of(method) * n

    def charge(self, method: str, n: int = 1, category: str = "otros") -> int:
        """Cobra el coste. Lanza `BudgetExceeded` si no cabe, **sin cobrar nada**.

        Se cobra por adelantado a propósito: si cobráramos después, una ráfaga concurrente
        podría pasarse del techo entre la comprobación y el cargo.
        """
        coste = self.cost_of(method) * n
        if n < 1 or coste < 1:
            raise ValueError("el cargo debe ser positivo")
        with self._lock:
            self._roll_period_if_needed()
            if self._spent + coste > self._limit - self._reserve:
                self._rejected += 1
                raise BudgetExceeded(
                    f"presupuesto agotado: {self._spent}/{self._limit} créditos "
                    f"en {self._period}; {method} necesita {coste}"
                )
            self._spent += coste
            self._by_method[method] = self._by_method.get(method, 0) + coste
            self._by_category[category] = self._by_category.get(category, 0) + coste
            return coste

    async def charge_async(self, method: str, category: str = "otros") -> int:
        return self.charge(method, category=category)

    def refund(self, method: str, n: int = 1) -> None:
        """Devuelve créditos de una llamada que nunca llegó a salir a la red."""
        coste = self.cost_of(method) * n
        with self._lock:
            self._spent = max(0, self._spent - coste)
            if method in self._by_method:
                self._by_method[method] = max(0, self._by_method[method] - coste)

    def project_monthly(self, elapsed_s: float) -> float | None:
        """Extrapola el consumo mensual a partir de lo gastado en `elapsed_s`.

        Sirve para avisar **antes** de agotar: si la proyección supera el techo, hay que activar el
        muestreo de ADR-0001 ya, no cuando salte el primer rechazo.
        """
        if elapsed_s <= 0:
            return None
        with self._lock:
            return self._spent * (30 * 86400) / elapsed_s

    def stats(self) -> dict:
        with self._lock:
            return {
                "credits_period": self._period,
                "credits_spent": self._spent,
                "credits_limit": self._limit,
                "credits_available": max(0, self._limit - self._reserve - self._spent),
                "credits_pct_used": round(100 * self._spent / self._limit, 2) if self._limit else 0,
                "credits_rejected_calls": self._rejected,
                "credits_by_category": dict(self._by_category),
            }
