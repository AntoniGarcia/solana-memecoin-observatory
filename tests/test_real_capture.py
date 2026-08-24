"""Tests contra payloads REALES capturados de PumpPortal el 2026-08-21.

Un fixture sintético prueba que el código hace lo que yo creo que hace. Éste prueba que hace lo
correcto sobre lo que el proveedor manda de verdad, que no es lo mismo. Si PumpPortal cambia sus
claves, estos tests fallan — y eso es exactamente lo que queremos que pase, en vez de descubrirlo
en la semana 8 con un dataset de `mint = null`.
"""

import json
from pathlib import Path

import pytest

from memecoin import pipeline as P
from memecoin.events import EV_TOKEN_LAUNCH
from memecoin.filters import metadata as mf

FIXTURE = Path(__file__).parent / "fixtures" / "pumpportal_real_capture.jsonl"

# Claves observadas realmente en un payload `create` el 2026-08-21. Si esto cambia, hay que
# revisar la extracción de `events.py` antes de seguir capturando.
CLAVES_REALES = {
    "bondingCurveKey",
    "initialBuy",
    "is_mayhem_mode",
    "marketCapSol",
    "mint",
    "name",
    "pool",
    "signature",
    "solAmount",
    "symbol",
    "traderPublicKey",
    "txType",
    "uri",
    "vSolInBondingCurve",
    "vTokensInBondingCurve",
}


@pytest.fixture
def reales() -> list:
    lines = FIXTURE.read_text(encoding="utf-8").splitlines()
    return [json.loads(x) for x in lines if x.strip()]


@pytest.fixture
def lanzamientos(reales) -> list:
    return [r for r in reales if r.get("txType") == "create"]


def test_el_payload_real_conserva_sus_claves(lanzamientos):
    """Canario de cambio de API. Si falla, `raw` sigue intacto: se rederiva y no se pierde nada."""
    assert set(lanzamientos[0].keys()) == CLAVES_REALES


def test_extraccion_funciona_sobre_payload_real(lanzamientos, clock_reading):
    pipe = P.Pipeline(run_id="real")
    for raw in lanzamientos:
        ev = pipe.process_message(raw, clock_reading)[0]
        assert ev["event_type"] == EV_TOKEN_LAUNCH
        assert ev["extraction_ok"] is True
        # Base58 de una pubkey de Solana: 32-44 caracteres. El sufijo "pump" es habitual pero
        # NO universal, así que no sirve como invariante.
        assert ev["mint"] and 32 <= len(ev["mint"]) <= 44
        assert ev["creator"] == raw["traderPublicKey"]
        assert ev["uri"] == raw["uri"]
        # Los campos derivados van normalizados (`strip`). En la captura real apareció el
        # símbolo "two cats " con espacio final, que sin normalizar se agruparía aparte de
        # "two cats" en cualquier análisis. El original sobrevive intacto en `raw`, que es
        # justo por lo que se guarda: el relleno con espacios es un vector de suplantación
        # conocido y queremos poder detectarlo después sin haber perdido el dato.
        assert ev["symbol"] == raw["symbol"].strip()
    assert pipe.counts["extraction_failed"] == 0


def test_la_normalizacion_no_destruye_el_original(lanzamientos, clock_reading):
    """Caso real: símbolo con espacio final. Derivado normalizado, `raw` verbatim."""
    con_espacio = [r for r in lanzamientos if r["symbol"] != r["symbol"].strip()]
    if not con_espacio:
        pytest.skip("esta captura no contiene símbolos con espacios sobrantes")
    pipe = P.Pipeline(run_id="real")
    ev = pipe.process_message(con_espacio[0], clock_reading)[0]
    assert ev["symbol"] == con_espacio[0]["symbol"].strip()
    assert ev["raw"]["symbol"] == con_espacio[0]["symbol"]  # sin tocar


def test_el_payload_real_NO_trae_socials(lanzamientos):
    """ADR-0012 confirmado con datos: §2.1 da el Filtro 0 por gratis y no lo es.

    Ninguno de los tres campos sociales aparece en el evento de creación. La señal más fuerte
    del sistema (Telegram, HR 5,40) vive en el JSON del `uri` y cuesta una petición de red.
    """
    for raw in lanzamientos:
        assert "telegram" not in raw
        assert "twitter" not in raw
        assert "website" not in raw


def test_lanzamiento_real_queda_pendiente_de_uri(lanzamientos, clock_reading):
    pipe = P.Pipeline(run_id="real")
    ev = pipe.process_message(lanzamientos[0], clock_reading)[0]
    assert ev["socials_source"] == "pending_uri"
    assert ev["socials_resolved"] is False
    # UNKNOWN, no REJECT: sin resolver el uri no se sabe si tiene Telegram (ADR-0012).
    assert ev["metadata_decision"] == mf.DECISION_UNKNOWN
    assert ev["has_telegram"] is None


def test_acuses_de_suscripcion_reales_se_clasifican(reales):
    """Los dos canales confirman por separado: es la prueba de que la suscripción se rehízo."""
    acks = [r for r in reales if "message" in r]
    assert len(acks) == 2
    assert all(P.classify(a)[0] == P.KIND_ACK for a in acks)
    textos = " ".join(a["message"] for a in acks).lower()
    assert "token creation" in textos and "migration" in textos


def test_uri_real_es_gateway_ipfs_directo(lanzamientos):
    """Vienen ya como https de gateway, no como `ipfs://`: no hay que normalizar en este caso."""
    assert all(r["uri"].startswith("https://") for r in lanzamientos)
