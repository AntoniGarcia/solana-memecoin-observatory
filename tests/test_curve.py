"""Bonding curve de pump.fun — Sprint 3.

Los valores NO son inventados: salen de leer una cuenta real de la cadena el 2026-08-24. Un
fixture inventado sólo prueba que el código es consistente consigo mismo.
"""

import base64
import struct

import pytest

from memecoin.tracking.curve import (
    BONDING_CURVE_DISCRIMINATOR,
    CurveState,
    parse_curve_account,
    quote_buy,
)

# Estado REAL leído de la cadena: curva recién nacida, sin una sola compra.
V_TOK = 1_073_000_000_000_000
V_SOL = 30_000_000_001
R_TOK = 793_100_000_000_000
R_SOL = 1
SUPPLY = 1_000_000_000_000_000
PRECIO_REAL = 0.000000027959  # comprobado contra el nodo


def _cuenta(
    v_tok=V_TOK,
    v_sol=V_SOL,
    r_tok=R_TOK,
    r_sol=R_SOL,
    supply=SUPPLY,
    completa=False,
    discr=BONDING_CURVE_DISCRIMINATOR,
    extra=b"",
):
    crudo = discr + struct.pack("<QQQQQ", v_tok, v_sol, r_tok, r_sol, supply)
    crudo += b"\x01" if completa else b"\x00"
    return {"data": [base64.b64encode(crudo + extra).decode(), "base64"]}


# --- Parseo ----------------------------------------------------------------------------------


def test_reproduce_el_precio_leido_de_la_cadena():
    st, err = parse_curve_account(_cuenta())
    assert err is None
    assert st.spot_price_sol == pytest.approx(PRECIO_REAL, rel=1e-6)
    assert st.complete is False


def test_campos_extra_al_final_no_rompen_el_parseo():
    """pump.fun ha ido añadiendo campos (el `creator`). Parsear por offsets fijos lo aguanta.

    Si asumiéramos un tamaño exacto, el día que el programa crezca dejaríamos de leer precios
    sin que nada fallara de forma visible.
    """
    st, err = parse_curve_account(_cuenta(extra=b"\xab" * 66))
    assert err is None and st.virtual_sol_reserves == V_SOL


def test_discriminador_distinto_se_rechaza_en_vez_de_inventar_numeros():
    _, err = parse_curve_account(_cuenta(discr=bytes.fromhex("0011223344556677")))
    assert err is not None and "discriminador" in err


def test_cuenta_inexistente_o_corta_devuelve_error_no_excepcion():
    """Un fallo es un dato del registro, no algo que tumbe el lote de otros 99 tokens."""
    assert parse_curve_account(None)[1] == "curva_no_encontrada"
    assert "corta" in parse_curve_account({"data": [base64.b64encode(b"xx").decode(), "base64"]})[1]


def test_jsonparsed_se_detecta_como_encoding_inesperado():
    """El nodo no sabe descodificar esta cuenta: hay que pedirla en base64."""
    _, err = parse_curve_account({"data": {"parsed": {}}})
    assert err == "encoding_inesperado"


def test_curva_vacia_no_divide_por_cero():
    st, _ = parse_curve_account(_cuenta(v_tok=0))
    assert st.spot_price_sol is None and st.market_cap_sol is None


def test_sol_recaudado_delata_un_token_sin_una_sola_compra():
    """El caso observado en cadena: 2 h de vida, `realSolReserves` = 1 lamport."""
    st, _ = parse_curve_account(_cuenta())
    assert st.sol_recaudado < 1e-6


# --- Cotización (ADR-0005) -------------------------------------------------------------------


def test_el_precio_efectivo_siempre_es_PEOR_que_el_spot():
    """Si alguna vez sale mejor, hay un signo cambiado y el EV simulado saldrá inflado."""
    st, _ = parse_curve_account(_cuenta())
    for sol in (0.05, 0.1, 1.0, 5.0):
        q = quote_buy(st, sol)
        assert q["precio_efectivo_sol"] > st.spot_price_sol
        assert q["slippage_pct"] > 0


def test_el_slippage_crece_con_el_tamano():
    """Medido sobre la curva real: 1,34% a 0,1 SOL y 17,68% a 5 SOL.

    §8.3 criterio 6 pide slippage < 25%. El tamaño de posición decide si el edge sobrevive, y
    esto es lo que lo hace visible en vez de dejarlo como intuición.
    """
    st, _ = parse_curve_account(_cuenta())
    s = [quote_buy(st, x)["slippage_pct"] for x in (0.1, 0.5, 1.0, 5.0)]
    assert s == sorted(s)
    assert s[0] == pytest.approx(1.34, abs=0.1)
    assert s[-1] == pytest.approx(17.68, abs=0.2)


def test_no_puedes_comprar_mas_de_lo_que_la_curva_tiene():
    st, _ = parse_curve_account(_cuenta(r_tok=1_000_000))  # 1 token disponible
    q = quote_buy(st, 10.0)
    assert q["limitado_por_reservas"] is True
    assert q["tokens_out"] == pytest.approx(1.0)


def test_la_comision_encarece_cada_token():
    st, _ = parse_curve_account(_cuenta())
    con = quote_buy(st, 1.0, fee_bps=100)
    sin = quote_buy(st, 1.0, fee_bps=0)
    assert con["tokens_out"] < sin["tokens_out"]


def test_importe_no_positivo_no_revienta():
    st, _ = parse_curve_account(_cuenta())
    assert quote_buy(st, 0.0)["tokens_out"] == 0.0
    assert quote_buy(st, -1.0)["tokens_out"] == 0.0


def test_to_dict_lleva_lo_que_necesita_el_registro():
    st = CurveState(V_TOK, V_SOL, R_TOK, R_SOL, SUPPLY, False)
    d = st.to_dict()
    assert d["price_sol"] == pytest.approx(PRECIO_REAL, rel=1e-6)
    assert d["curve_complete"] is False
    assert "market_cap_sol" in d and "sol_recaudado" in d
