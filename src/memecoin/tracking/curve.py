"""Estado de la bonding curve de pump.fun: parseo y cotización. FUNCIONES PURAS.

El precio de un token de pump.fun no está en ningún libro de órdenes: está **implícito en una
cuenta**, la PDA de su bonding curve, cuyo `bondingCurveKey` ya viene en el payload de creación.
Leer esa cuenta es leer el precio.

Formato verificado contra la cadena el 2026-08-24 (no copiado de un IDL):

    owner  6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P   (programa pump.fun)
    115 bytes, discriminador 17b7f83760d8ac60
    offset  8  u64  virtualTokenReserves   1.073.000.000.000.000
    offset 16  u64  virtualSolReserves            30.000.000.001
    offset 24  u64  realTokenReserves        793.100.000.000.000
    offset 32  u64  realSolReserves                           1
    offset 40  u64  tokenTotalSupply       1.000.000.000.000.000
    offset 48  u8   complete

Los 66 bytes que sobran son campos que pump.fun fue añadiendo después (el `creator`, entre otros).
Por eso se parsea por **offsets fijos desde el principio** y se exige un mínimo de longitud, en
vez de asumir un tamaño exacto: cuando el programa añada otro campo al final, esto seguirá
funcionando en vez de romperse en silencio.

Dos precios distintos, y confundirlos cuesta dinero:

- `spot_price_sol`: la razón de reservas. Sirve para series temporales y para comparar tokens.
- `quote_buy`: lo que **de verdad** recibes al comprar, por producto constante y con la comisión.
  Sobre una curva poco profunda —y las de pump.fun nacen poco profundas— la diferencia entre
  ambos es enorme, y va toda en tu contra. §8 identifica el slippage como lo que mata el edge,
  así que el registro contrafactual guarda la cotización real, no la razón de reservas.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

# Programa de pump.fun: el `owner` de toda cuenta de bonding curve. Verificado en cadena.
PUMP_FUN_PROGRAM = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"

# Discriminador Anchor de la cuenta `BondingCurve`. Verificado en cadena.
BONDING_CURVE_DISCRIMINATOR = bytes.fromhex("17b7f83760d8ac60")

# Mínimo para que los campos que nos importan estén completos: 8 de discriminador + 5 u64 + 1 flag.
MIN_CURVE_LEN = 49

LAMPORTS_PER_SOL = 1_000_000_000
TOKEN_DECIMALS = 6  # constante en pump.fun; se verifica contra el mint en el screening

# Comisión de pump.fun sobre el SOL de entrada. Es un parámetro del protocolo, no una constante
# del universo: si cambia y no lo actualizamos, el EV simulado sale optimista.
DEFAULT_FEE_BPS = 100  # 1%


@dataclass(frozen=True, slots=True)
class CurveState:
    """Reservas de la curva en un instante. Cantidades en unidades base."""

    virtual_token_reserves: int
    virtual_sol_reserves: int
    real_token_reserves: int
    real_sol_reserves: int
    token_total_supply: int
    complete: bool

    @property
    def spot_price_sol(self) -> float | None:
        """SOL por token, por razón de reservas virtuales. `None` si la curva está vacía.

        NO es lo que pagarías: para eso está `quote_buy`. Sirve para la serie temporal.
        """
        if self.virtual_token_reserves <= 0:
            return None
        sol = self.virtual_sol_reserves / LAMPORTS_PER_SOL
        tokens = self.virtual_token_reserves / (10**TOKEN_DECIMALS)
        return sol / tokens if tokens else None

    @property
    def market_cap_sol(self) -> float | None:
        p = self.spot_price_sol
        if p is None:
            return None
        return p * (self.token_total_supply / (10**TOKEN_DECIMALS))

    @property
    def sol_recaudado(self) -> float:
        """SOL real que ha entrado en la curva. Con 0, nadie ha comprado nunca."""
        return self.real_sol_reserves / LAMPORTS_PER_SOL

    def to_dict(self) -> dict:
        return {
            "curve_virtual_token_reserves": self.virtual_token_reserves,
            "curve_virtual_sol_reserves": self.virtual_sol_reserves,
            "curve_real_token_reserves": self.real_token_reserves,
            "curve_real_sol_reserves": self.real_sol_reserves,
            "curve_token_total_supply": self.token_total_supply,
            "curve_complete": self.complete,
            "price_sol": self.spot_price_sol,
            "market_cap_sol": self.market_cap_sol,
            "sol_recaudado": self.sol_recaudado,
        }


def parse_curve_account(value: dict | None) -> tuple[CurveState | None, str | None]:
    """Parsea la cuenta de bonding curve. Devuelve `(estado, error)`; nunca lanza.

    Un fallo aquí es un dato del registro contrafactual —"no se pudo leer el precio"— y no una
    excepción que tumbe el seguimiento de los otros 99 tokens del lote.
    """
    if not value:
        return None, "curva_no_encontrada"

    datos = value.get("data")
    if isinstance(datos, list) and datos:
        import base64

        try:
            crudo = base64.b64decode(datos[0])
        except Exception:
            return None, "base64_ilegible"
    elif isinstance(datos, (bytes, bytearray)):
        crudo = bytes(datos)
    else:
        # `jsonParsed` no sabe descodificar esta cuenta y devuelve un dict; hay que pedir base64.
        return None, "encoding_inesperado"

    if len(crudo) < MIN_CURVE_LEN:
        return None, f"cuenta_corta_{len(crudo)}b"
    if crudo[:8] != BONDING_CURVE_DISCRIMINATOR:
        # Otra cuenta, u otra versión del programa. Mejor negarse que devolver números inventados.
        return None, f"discriminador_inesperado_{crudo[:8].hex()}"

    v_tok, v_sol, r_tok, r_sol, supply = struct.unpack_from("<QQQQQ", crudo, 8)
    return (
        CurveState(
            virtual_token_reserves=v_tok,
            virtual_sol_reserves=v_sol,
            real_token_reserves=r_tok,
            real_sol_reserves=r_sol,
            token_total_supply=supply,
            complete=bool(crudo[48]),
        ),
        None,
    )


def quote_buy(state: CurveState, sol_in: float, fee_bps: int = DEFAULT_FEE_BPS) -> dict:
    """Cuántos tokens recibes al meter `sol_in` SOL. Producto constante, con comisión.

    Ésta es la función que hace honesto el paper trading de [ADR-0005]. Rellenar al precio spot
    supone profundidad infinita, que es justo lo contrario de lo que es una curva recién nacida:
    con 30 SOL virtuales, una compra de 1 SOL mueve el precio un 3%. Ese margen es del orden del
    edge entero, así que usar el spot convierte una estrategia perdedora en una ganadora **sobre
    el papel**, y sólo sobre el papel.

    Devuelve el precio efectivo y el slippage contra el spot, para poder medir §8.3 criterio 6.
    """
    spot = state.spot_price_sol
    if sol_in <= 0 or spot is None or state.virtual_sol_reserves <= 0:
        return {"tokens_out": 0.0, "precio_efectivo_sol": None, "slippage_pct": None}

    lamports_in = int(sol_in * LAMPORTS_PER_SOL)
    comision = lamports_in * fee_bps // 10_000
    neto = lamports_in - comision

    # k = vSol * vTok se conserva; al añadir SOL, salen tokens.
    k = state.virtual_sol_reserves * state.virtual_token_reserves
    nuevas_sol = state.virtual_sol_reserves + neto
    nuevas_tok = k // nuevas_sol
    tokens_base = state.virtual_token_reserves - nuevas_tok

    # No puedes comprar más tokens de los que la curva tiene realmente disponibles.
    limitado = min(tokens_base, state.real_token_reserves)
    tokens = limitado / (10**TOKEN_DECIMALS)
    if tokens <= 0:
        return {"tokens_out": 0.0, "precio_efectivo_sol": None, "slippage_pct": None}

    efectivo = sol_in / tokens  # incluye la comisión: es lo que te cuesta cada token de verdad
    return {
        "tokens_out": tokens,
        "precio_efectivo_sol": efectivo,
        "slippage_pct": round(100 * (efectivo - spot) / spot, 4) if spot else None,
        "limitado_por_reservas": bool(limitado < tokens_base),
    }


def quote_sell(state: CurveState, tokens_in: float, fee_bps: int = DEFAULT_FEE_BPS) -> dict:
    """SOL neto recibido al vender `tokens_in` en el estado contrafactual de la curva.

    En simulación contrafactual nuestros tokens comprados previamente reducían
    `virtual_token_reserves` a `(vTok - tokens_base)` sobre el piso virtual de 30 SOL;
    al venderlos, la curva regresa al estado observado `vTok`.
    """
    spot = state.spot_price_sol
    tokens_base = int(tokens_in * (10**TOKEN_DECIMALS))
    if (
        tokens_base <= 0
        or spot is None
        or state.complete
        or state.virtual_sol_reserves <= 0
        or state.virtual_token_reserves <= tokens_base
    ):
        return {"sol_out": 0.0, "precio_efectivo_sol": None, "slippage_pct": None}

    bruto_lamports = (state.virtual_sol_reserves * tokens_base) // (
        state.virtual_token_reserves - tokens_base
    )
    comision = (bruto_lamports * fee_bps + 9999) // 10_000
    neto_lamports = max(0, bruto_lamports - comision)
    sol_out = neto_lamports / LAMPORTS_PER_SOL
    efectivo = sol_out / tokens_in if tokens_in > 0 else None
    return {
        "sol_out": sol_out,
        "precio_efectivo_sol": efectivo,
        "slippage_pct": round(100 * (spot - efectivo) / spot, 4) if (spot and efectivo) else None,
    }


__all__ = [
    "BONDING_CURVE_DISCRIMINATOR",
    "DEFAULT_FEE_BPS",
    "LAMPORTS_PER_SOL",
    "MIN_CURVE_LEN",
    "PUMP_FUN_PROGRAM",
    "TOKEN_DECIMALS",
    "CurveState",
    "parse_curve_account",
    "quote_buy",
    "quote_sell",
]


KNOWN_CURVE_LENGTHS = frozenset({115, 124, 125, 141, 151, 166, 206})


def curve_provenance(account: dict | None) -> dict:
    """Verifica layout Anchor de Pump.fun (115..206 bytes) y quote_mint en 83:115.

    Cero en `raw[83:115]` certifica par denominado en SOL; `raw[81]` refleja `is_mayhem_mode`
    en cuentas con ese flag, y `raw[115:123]` contiene `creator_fee_bps` cuando existe.
    El 2026-11-27 Pump.fun añadió 40 bytes finales (`u64` slot + `Pubkey` 32B -> 206 bytes).
    """
    import base64

    account = account or {}
    currency = "UNKNOWN"
    fee = None
    try:
        raw = base64.b64decode(account["data"][0], validate=True)
        n = len(raw)
        valid_tail = (
            True
            if n == 115
            else (raw[123] in (0, 1) if n == 124 else all(raw[i] in (0, 1) for i in (123, 124)))
        )
        if (
            n in KNOWN_CURVE_LENGTHS
            and raw[:8] == BONDING_CURVE_DISCRIMINATOR
            and account.get("owner") == PUMP_FUN_PROGRAM
            and account["data"][1] == "base64"
            and all(raw[i] in (0, 1) for i in (48, 81, 82))
            and valid_tail
        ):
            currency = "SOL" if raw[83:115] == bytes(32) else "NON_SOL"
            if n >= 124:
                parsed_fee = int.from_bytes(raw[115:123], "little")
                fee = parsed_fee if parsed_fee < 10_000 else None
    except (KeyError, TypeError, ValueError, IndexError):
        pass
    return {
        "curve_quote_currency": currency,
        "curve_owner": account.get("owner"),
        "curve_decoder_version": "pump-layout-115-166-v2",
        "curve_creator_fee_bps": fee,
    }
