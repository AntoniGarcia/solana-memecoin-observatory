"""Decodificación conservadora de swaps SOL <-> SPL en Pump, PumpSwap y routers DEX canónicos.

Usa discriminadores verificados e invariantes de balance propio (`preBalances`/`postBalances` y
`preTokenBalances`/`postTokenBalances`), nunca mensajes de log ni programas desconocidos.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict

ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
WSOL = "So11111111111111111111111111111111111111112"
PUMP = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
PUMPSWAP = "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA"
PROGRAMS = {PUMP, PUMPSWAP}

# Routers y AMMs canónicos de Solana usados al vender tokens graduados o rutear hacia Pump/PumpSwap.
KNOWN_DEX_PROGRAMS = {
    PUMP,
    PUMPSWAP,
    "JUP6LkbZbjS1jKKwapdHNy74zcZ3tLUZoi5QNyVTaV4",  # Jupiter v6
    "675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8",  # Raydium AMM v4
    "CPMMoo8L3F4NbTegBCKVNunggL7H1ZpdTHKxQB5qKP1C",  # Raydium CPMM
    "CAMMCzo5YL8w4VFF8KVHrK22GGUsp5VTaW7grrKgrWqK",  # Raydium CLMM
    "LBUZKhRxPF3XUpBCjp4YzTKgLccjZhTSDM9YuVaPwxo",  # Meteora DLMM
    "Eo7WjKq67rjJQSZxS6z3YkapzY3eMj6Xy8X5EQVn5UaB",  # Meteora Dynamic AMM
    "6m2CDdhRgxpH4WjvdzxAYbGxwdGUz5MziiL5jek2kBma",  # OKX DEX Router
}

BUY_NAMES = ("buy", "buy_exact_sol_in", "buy_exact_quote_in", "buy_v2", "buy_exact_quote_in_v2")
SELL_NAMES = ("sell", "sell_v2")
DISCRIMINATORS = {
    hashlib.sha256(f"global:{name}".encode()).digest()[:8]: side
    for side, names in (("BUY", BUY_NAMES), ("SELL", SELL_NAMES))
    for name in names
}


def decode_base58(value: str) -> bytes:
    if not value or len(value) > 4096:
        raise ValueError("base58 vacío o demasiado largo")
    number = 0
    for char in value:
        number = number * 58 + ALPHABET.index(char)
    return b"\0" * (len(value) - len(value.lstrip("1"))) + number.to_bytes(
        (number.bit_length() + 7) // 8, "big"
    )


def valid_address(value: str) -> bool:
    try:
        return 32 <= len(value) <= 44 and len(decode_base58(value)) == 32
    except (ValueError, TypeError):
        return False


def account_keys(tx: dict) -> list[str]:
    return [
        k["pubkey"] if isinstance(k, dict) else k
        for k in tx["transaction"]["message"]["accountKeys"]
    ]


def signers(tx: dict) -> list[str]:
    message = tx["transaction"]["message"]
    keys = message["accountKeys"]
    if keys and isinstance(keys[0], dict):
        return [k["pubkey"] for k in keys if k.get("signer")]
    return keys[: message.get("header", {}).get("numRequiredSignatures", 0)]


def _all_instructions(tx: dict) -> list[dict]:
    message = tx["transaction"]["message"]
    instructions = list(message.get("instructions", []))
    for group in (tx.get("meta") or {}).get("innerInstructions") or []:
        instructions.extend(group.get("instructions", []))
    return instructions


def _swap_sides(tx: dict, wallet: str) -> tuple[set[str], bool]:
    """Devuelve `(lados_pump_por_discriminador, hubo_programa_dex_canonico)`."""
    instructions = _all_instructions(tx)
    sides = set()
    has_known_dex = False
    for ix in instructions:
        prog = ix.get("programId")
        if prog in KNOWN_DEX_PROGRAMS:
            has_known_dex = True
        if prog not in PROGRAMS:
            continue
        try:
            discriminator = decode_base58(ix.get("data", ""))[:8]
        except (ValueError, TypeError):
            continue
        if discriminator in DISCRIMINATORS:
            sides.add(DISCRIMINATORS[discriminator])
    return sides, has_known_dex


def decode_transaction(tx: dict, wallet: str, signature: str, observed_at: float) -> dict:
    result = {
        "event_type": "wallet_transaction",
        "decoder_version": "pump-dex-balances-v2",
        "wallet": wallet,
        "signature": signature,
        "observed_at": observed_at,
        "block_time": tx.get("blockTime"),
        "slot": tx.get("slot"),
        "action": "UNKNOWN",
        "mint": None,
        "token_delta_raw": 0,
        "quote_delta_lamports": None,
        "fee_lamports": 0,
        "deltas": [],
    }
    try:
        meta = tx.get("meta")
        if meta is None:
            result["reason"] = "metadata_missing"
            return result
        keys = account_keys(tx)
        if wallet not in keys:
            result["reason"] = "wallet_not_in_transaction"
            return result
        index = keys.index(wallet)
        result["fee_lamports"] = int(meta.get("fee", 0)) if index == 0 else 0
        if meta.get("err") is not None:
            result["action"] = "FAILED"
            result["quote_delta_lamports"] = -result["fee_lamports"]
            return result
        if "preTokenBalances" not in meta or "postTokenBalances" not in meta:
            result["reason"] = "token_balances_missing"
            return result
        totals = defaultdict(int)
        decimals = {}
        owned_indices = set()
        for name, direction in (("preTokenBalances", -1), ("postTokenBalances", 1)):
            for balance in meta[name] or []:
                if not balance.get("owner"):
                    result["reason"] = "token_owner_missing"
                    return result
                if balance["owner"] != wallet:
                    continue
                mint = balance["mint"]
                owned_indices.add(balance["accountIndex"])
                amount = balance["uiTokenAmount"]
                totals[mint] += direction * int(amount["amount"])
                if mint in decimals and decimals[mint] != amount["decimals"]:
                    raise ValueError("decimals changed")
                decimals[mint] = amount["decimals"]
        # Incluye WSOL y rent de las cuentas SPL propias. Crear/cerrar una ATA no
        # se convierte en una compra/ganancia; la comisión de red sí queda pagada.
        indices = owned_indices | {index}
        quote_delta = sum(
            int(meta["postBalances"][i]) - int(meta["preBalances"][i]) for i in indices
        )
        result["quote_delta_lamports"] = quote_delta
        changes = [(mint, delta) for mint, delta in totals.items() if delta and mint != WSOL]
        result["deltas"] = [
            {"mint": mint, "raw": delta, "decimals": decimals[mint]} for mint, delta in changes
        ]
        if not changes:
            result["action"] = "OTHER"
            return result
        if len(changes) != 1:
            result["reason"] = "multiple_tokens_or_non_SOL_quote"
            return result
        mint, delta = changes[0]
        result.update(mint=mint, token_delta_raw=delta, decimals=decimals[mint])
        sides, has_known_dex = _swap_sides(tx, wallet)
        gross = quote_delta + result["fee_lamports"]
        is_signer = wallet in signers(tx)
        if is_signer and len(sides) == 1:
            side = next(iter(sides))
            if (side == "BUY" and delta > 0 and gross < 0) or (
                side == "SELL" and delta < 0 and gross > 0
            ):
                result["action"] = side
                return result
        if is_signer and not sides and has_known_dex:
            if delta > 0 and gross < 0:
                result["action"] = "BUY"
                return result
            if delta < 0 and gross > 0:
                result["action"] = "SELL"
                return result
        if not sides and not has_known_dex and gross == 0:
            result["action"] = "TRANSFER_IN" if delta > 0 else "TRANSFER_OUT"
            return result
        result["reason"] = "unsupported_or_ambiguous_swap"
    except (KeyError, TypeError, ValueError, IndexError):
        result["reason"] = "malformed_transaction"
    return result
