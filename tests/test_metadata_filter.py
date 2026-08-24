"""Filtro 0. Lo importante aquí es el estado ternario de ADR-0012."""

from memecoin.filters import metadata as mf


def _ev(**kw) -> dict:
    base = {
        "mint": "MintAAA",
        "name": "Coin",
        "symbol": "CN",
        "socials_resolved": True,
        "telegram": None,
        "twitter": None,
        "website": None,
    }
    base.update(kw)
    return base


def test_pass_con_telegram():
    v = mf.evaluate(_ev(telegram="https://t.me/x"))
    assert v.decision == mf.DECISION_PASS
    assert v.reasons == ()
    assert v.has_telegram is True


def test_reject_sin_telegram_pero_resuelto():
    v = mf.evaluate(_ev(twitter="https://x.com/x"))
    assert v.decision == mf.DECISION_REJECT
    assert mf.REASON_NO_TELEGRAM in v.reasons
    # Resuelto y sin Telegram: es un hecho, no una incógnita.
    assert v.has_telegram is False


def test_socials_sin_resolver_es_unknown_no_reject():
    """ADR-0012: "no lo sabemos" NO es "no tiene".

    Si esto se rompe, el análisis del lift de Telegram del Sprint 1 queda sesgado: los tokens
    sin resolver contarían como tokens sin Telegram y el lift saldría hacia 1,0.
    """
    v = mf.evaluate(_ev(socials_resolved=False))
    assert v.decision == mf.DECISION_UNKNOWN
    assert v.has_telegram is None
    assert mf.REASON_SOCIALS_UNRESOLVED in v.reasons
    assert mf.REASON_NO_TELEGRAM not in v.reasons


def test_reject_sin_mint():
    v = mf.evaluate(_ev(mint=None, telegram="https://t.me/x"))
    assert v.decision == mf.DECISION_REJECT
    assert mf.REASON_NO_MINT in v.reasons


def test_reject_nombre_vacio_y_simbolo_largo():
    v = mf.evaluate(_ev(name="   ", symbol="X" * 40, telegram="https://t.me/x"))
    assert mf.REASON_EMPTY_NAME in v.reasons
    assert mf.REASON_SYMBOL_TOO_LONG in v.reasons


def test_sin_ningun_social_acumula_dos_motivos():
    v = mf.evaluate(_ev())
    assert mf.REASON_NO_TELEGRAM in v.reasons
    assert mf.REASON_NO_SOCIALS_AT_ALL in v.reasons


def test_umbral_configurable_no_exige_telegram():
    th = mf.MetadataThresholds(require_telegram=False)
    v = mf.evaluate(_ev(website="https://a.example"), th)
    assert v.decision == mf.DECISION_PASS


def test_apply_no_muta_la_entrada():
    """La pureza de ADR-0007 se rompe en cuanto una función modifica su entrada."""
    ev = _ev(telegram="https://t.me/x")
    original = dict(ev)
    out = mf.apply(ev)
    assert ev == original
    assert out["metadata_decision"] == mf.DECISION_PASS
    assert out is not ev


# --- El veredicto DEFINITIVO vive en el evento de metadata (ADR-0012) -------------------------


def _clock():
    from memecoin.clock import ClockReading

    return ClockReading(t_mono_ns=1, t_wall_ns=2, clock_offset_ms=0.0)


def test_el_evento_de_metadata_lleva_el_veredicto_final():
    """Sin esto, la decision real del FILTRO 0 no queda escrita en ninguna parte.

    El evento de lanzamiento solo puede grabar UNKNOWN/socials_unresolved, porque en t=0 los
    socials todavia no existen. Si al resolverlos no se reevalua, la tabla de rechazos solo sabe
    decir "pendiente" para el 100% de la poblacion.
    """
    from memecoin.events import build_metadata_event

    ev = build_metadata_event(
        mint="MintA",
        uri="ipfs://x",
        metadata={"telegram": "https://t.me/x", "name": "Buen Token"},
        clock=_clock(),
        run_id="r",
        seq=1,
        name="Buen Token",
        symbol="BT",
    )
    assert ev["socials_resolved"] is True
    assert ev["metadata_decision"] == mf.DECISION_PASS
    assert ev["has_telegram"] is True


def test_sin_name_no_se_inventa_un_rechazo_por_nombre_vacio():
    """`name` viaja con la peticion justamente para que evaluar aqui no marque nombre vacio."""
    from memecoin.events import build_metadata_event

    con_nombre = build_metadata_event(
        mint="M",
        uri="ipfs://x",
        metadata={"telegram": "https://t.me/x"},
        clock=_clock(),
        run_id="r",
        seq=1,
        name="Token",
        symbol="TK",
    )
    assert mf.REASON_EMPTY_NAME not in con_nombre["metadata_reasons"]


def test_un_fetch_fallido_sigue_siendo_unknown_no_rechazo():
    """ADR-0012: "no lo sabemos" no es "no tiene", ni cuando la red falla."""
    from memecoin.events import build_metadata_event

    ev = build_metadata_event(
        mint="M",
        uri="ipfs://x",
        metadata={},
        clock=_clock(),
        run_id="r",
        seq=1,
        error="timeout",
        name="Token",
        symbol="TK",
    )
    assert ev["socials_resolved"] is False
    assert ev["metadata_decision"] == mf.DECISION_UNKNOWN
