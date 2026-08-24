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
