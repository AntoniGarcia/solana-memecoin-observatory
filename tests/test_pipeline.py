"""Clasificación y derivación de eventos sobre el fixture de mensajes crudos."""

from memecoin import pipeline as P
from memecoin.events import EV_TOKEN_LAUNCH, EV_TOKEN_MIGRATION, EV_UNPARSED
from memecoin.filters import metadata as mf


def test_clasificacion_del_fixture(raw_messages):
    kinds = [P.classify(m)[0] for m in raw_messages]
    assert kinds == [
        P.KIND_ACK,  # acuse de suscripcion
        P.KIND_LAUNCH,  # socials en el payload
        P.KIND_LAUNCH,  # uri ipfs pendiente
        P.KIND_LAUNCH,  # socials anidados en "metadata"
        P.KIND_LAUNCH,  # sin mint
        P.KIND_MIGRATION,
        P.KIND_UNKNOWN,  # mensaje desconocido
    ]


def test_clasificacion_por_forma_sin_txtype():
    """Si su API deja de mandar `txType`, seguimos clasificando por la forma del payload."""
    assert P.classify({"mint": "M", "name": "N", "uri": "u"})[0] == P.KIND_LAUNCH
    assert P.classify({"mint": "M", "pool": "pump-amm"})[0] == P.KIND_MIGRATION
    assert P.classify({"mint": "M"})[0] == P.KIND_UNKNOWN
    assert P.classify("no soy un dict")[0] == P.KIND_UNKNOWN


def test_socials_del_payload_se_resuelven(raw_messages, clock_reading):
    pipe = P.Pipeline(run_id="test")
    ev = pipe.process_message(raw_messages[1], clock_reading)[0]
    assert ev["event_type"] == EV_TOKEN_LAUNCH
    assert ev["socials_resolved"] is True
    assert ev["socials_source"] == "ws_payload"
    assert ev["telegram"] == "https://t.me/payloadsocials"
    assert ev["metadata_decision"] == mf.DECISION_PASS


def test_uri_sin_socials_queda_pendiente(raw_messages, clock_reading):
    """ADR-0012: sin socials en el payload, hay que ir a por el `uri` en etapa templada."""
    pipe = P.Pipeline(run_id="test")
    ev = pipe.process_message(raw_messages[2], clock_reading)[0]
    assert ev["socials_resolved"] is False
    assert ev["socials_source"] == "pending_uri"
    assert ev["uri"] == "ipfs://QmPendingUriResolution"
    assert ev["metadata_decision"] == mf.DECISION_UNKNOWN
    assert pipe.counts["socials_pending"] == 1


def test_socials_anidados_se_encuentran(raw_messages, clock_reading):
    pipe = P.Pipeline(run_id="test")
    ev = pipe.process_message(raw_messages[3], clock_reading)[0]
    assert ev["telegram"] == "https://t.me/nestedcoin"
    assert ev["website"] is None  # cadena vacia -> None, no ""
    assert ev["socials_resolved"] is True


def test_mint_ausente_se_marca_y_se_cuenta(raw_messages, clock_reading):
    """Si sus claves cambian queremos enterarnos el dia 1, no en la semana 8."""
    pipe = P.Pipeline(run_id="test")
    ev = pipe.process_message(raw_messages[4], clock_reading)[0]
    assert ev["extraction_ok"] is False
    assert ev["mint"] is None
    assert pipe.counts["extraction_failed"] == 1
    # Pero el payload crudo sigue intacto: es recuperable.
    assert ev["raw"] == raw_messages[4]


def test_migracion_es_la_etiqueta_de_graduacion(raw_messages, clock_reading):
    pipe = P.Pipeline(run_id="test")
    ev = pipe.process_message(raw_messages[5], clock_reading)[0]
    assert ev["event_type"] == EV_TOKEN_MIGRATION
    assert ev["mint"] == "8kJ1mintWithSocialsInPayload00000000000000"


def test_mensaje_desconocido_se_guarda_igual(raw_messages, clock_reading):
    """Un cambio de su API no puede traducirse en datos perdidos."""
    pipe = P.Pipeline(run_id="test")
    ev = pipe.process_message(raw_messages[6], clock_reading)[0]
    assert ev["event_type"] == EV_UNPARSED
    assert ev["raw"] == raw_messages[6]


def test_seq_es_monotono_y_todos_llevan_version(raw_messages, clock_reading):
    pipe = P.Pipeline(run_id="test")
    evs = [e for m in raw_messages for e in pipe.process_message(m, clock_reading)]
    assert [e["seq"] for e in evs] == list(range(len(evs)))
    assert all(e["schema_version"] == 1 for e in evs)
    assert all(e["policy_version"] == "metadata-v1" for e in evs)
    assert all(e["run_id"] == "test" for e in evs)


def test_el_reloj_entra_como_parametro(raw_messages, clock_reading):
    """La pureza de ADR-0007: el evento usa el reloj que se le pasa, no el del sistema."""
    pipe = P.Pipeline(run_id="test")
    ev = pipe.process_message(raw_messages[1], clock_reading)[0]
    assert ev["t_mono_ns"] == clock_reading.t_mono_ns
    assert ev["t_wall_ns"] == clock_reading.t_wall_ns
    assert ev["clock_offset_ms"] == 1.25
