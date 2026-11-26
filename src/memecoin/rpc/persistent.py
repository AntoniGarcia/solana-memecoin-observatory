"""Cuota local compartida por procesos. SQLite se consulta fuera del event loop.

Cuenta intentos HTTP, no el consumo de otras aplicaciones en la cuenta del proveedor.
"""

from __future__ import annotations

import asyncio
import calendar
import math
import sqlite3
import time
from pathlib import Path

from .credits import BudgetExceeded, CreditAccountant


class PersistentCreditAccountant(CreditAccountant):
    def __init__(
        self,
        path: str | Path,
        monthly_limit: int = 1_000_000,
        reserve_pct: float = 0.05,
        wallet_monthly_limit: int = 100_000,
        wallet_daily_limit: int = 3_000,
    ) -> None:
        super().__init__(monthly_limit=monthly_limit, reserve_pct=reserve_pct)
        if monthly_limit < 1 or not 0 <= reserve_pct < 1:
            raise ValueError("presupuesto RPC inválido")
        if min(wallet_monthly_limit, wallet_daily_limit) < 1:
            raise ValueError("presupuesto wallets inválido")
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.wallet_monthly_limit = wallet_monthly_limit
        self.wallet_daily_limit = wallet_daily_limit
        self._session_spent = 0
        with self._connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS rpc_credits (
                day TEXT, category TEXT, method TEXT, spent INTEGER NOT NULL,
                PRIMARY KEY(day, category, method))""")
            self._refresh(db)

    def _connect(self):
        # Autocommit connections are closed by callers, including exception paths.
        from contextlib import closing

        return closing(sqlite3.connect(self.path, timeout=10, isolation_level=None))

    def _refresh(self, db) -> None:
        self._period = self._current_period()
        rows = db.execute(
            "SELECT category, sum(spent) FROM rpc_credits WHERE day LIKE ? GROUP BY category",
            (self._period + "%",),
        ).fetchall()
        self._by_category = dict(rows)
        self._spent = sum(self._by_category.values())

    def charge(self, method: str, n: int = 1, category: str = "otros") -> int:
        cost = self.cost_of(method) * n
        if n < 1 or cost < 1:
            raise ValueError("el cargo debe ser positivo")
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                self._refresh(db)
                day = time.strftime("%Y-%m-%d", time.gmtime())
                daily = db.execute(
                    "SELECT coalesce(sum(spent),0) FROM rpc_credits WHERE day=? AND category=?",
                    (day, category),
                ).fetchone()[0]
                if self._spent + cost > self._limit - self._reserve or (
                    category == "wallets"
                    and (
                        self._by_category.get(category, 0) + cost > self.wallet_monthly_limit
                        or daily + cost > self.wallet_daily_limit
                    )
                ):
                    self._rejected += 1
                    raise BudgetExceeded("cuota local global o de wallets agotada")
                db.execute(
                    """INSERT INTO rpc_credits VALUES (?, ?, ?, ?)
                    ON CONFLICT(day,category,method) DO UPDATE SET spent=spent+excluded.spent""",
                    (day, category, method, cost),
                )
                db.execute("COMMIT")
                self._refresh(db)
                self._session_spent += cost
                return cost
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    async def charge_async(self, method: str, category: str = "otros") -> int:
        return await asyncio.to_thread(self.charge, method, category=category)

    def wallet_cycle_budget(self, interval_s: float, maximum: int, now=None) -> dict:
        """Spread the remaining daily/monthly allowance across future UTC cycles.

        This is scheduling only. charge() remains the atomic hard limit per HTTP attempt.
        """
        now = time.time() if now is None else now
        date = time.gmtime(now)
        day = time.strftime("%Y-%m-%d", date)
        with self._lock, self._connect() as db:
            daily = db.execute(
                "SELECT coalesce(sum(spent),0) FROM rpc_credits WHERE day=? AND category='wallets'",
                (day,),
            ).fetchone()[0]
            monthly = db.execute(
                "SELECT coalesce(sum(spent),0) FROM rpc_credits "
                "WHERE day LIKE ? AND category='wallets'",
                (day[:7] + "%",),
            ).fetchone()[0]
        days = calendar.monthrange(date.tm_year, date.tm_mon)[1] - date.tm_mday + 1
        remaining_day = max(0, self.wallet_daily_limit - daily)
        remaining_month = max(0, self.wallet_monthly_limit - monthly)
        today = min(remaining_day, remaining_month // days)
        cycles = max(1, math.ceil((86400 - now % 86400) / interval_s))
        return {
            "cycle_credit_limit": min(maximum, today // cycles),
            "daily_remaining": remaining_day,
            "monthly_remaining": remaining_month,
            "budget_policy": "paced_utc_day_and_month",
        }

    @property
    def available(self) -> int:
        with self._lock, self._connect() as db:
            self._refresh(db)
            return max(0, self._limit - self._reserve - self._spent)

    def refund(self, method: str, n: int = 1) -> None:
        raise NotImplementedError("el libro persistente conserva cargos de forma conservadora")

    def project_monthly(self, elapsed_s: float) -> float | None:
        return self._session_spent * 30 * 86400 / elapsed_s if elapsed_s > 0 else None


def accountant_from_config(cfg):
    return PersistentCreditAccountant(
        cfg.credit_state_path,
        monthly_limit=cfg.monthly_credit_limit,
        reserve_pct=cfg.credit_reserve_pct,
        wallet_monthly_limit=cfg.wallet_monthly_credit_limit,
        wallet_daily_limit=cfg.wallet_daily_credit_limit,
    )
