"""Screening on-chain y reglas duras — ADR-0002, ADR-0003, ADR-0004.

Los payloads de ejemplo reproducen la forma REAL que devolvió `getAccountInfo` sobre un mint de
pump.fun capturado el 2026-08-21: Token-2022, autoridades nulas, extensiones metadataPointer y
tokenMetadata.
"""

import asyncio
import time

import pytest

from memecoin.screening import rules as R
from memecoin.screening.onchain import OnchainScreener, ScreeningRequest, _parse_mint_account
from memecoin.screening.worker import inclusion_probability

CURVA = "CurvePDAaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
SUPPLY = 1_000_000_000_000_000


def _mint_account(
    mint_auth=None, freeze_auth=None, extensions=("metadataPointer", "tokenMetadata")
):
    """Forma real devuelta por el nodo para un mint de pump.fun."""
    return {
        "owner": R.TOKEN_2022_PROGRAM,
        "data": {
            "parsed": {
                "info": {
                    "mintAuthority": mint_auth,
                    "freezeAuthority": freeze_auth,
                    "supply": str(SUPPLY),
                    "decimals": 6,
                    "extensions": [{"extension": e} for e in extensions],
                }
            }
        },
    }


# --- Parseo ---------------------------------------------------------------------------------


def test_parsea_el_mint_real_de_pumpfun():
    r = _parse_mint_account(_mint_account())
    assert r["screening_ok"] is True
    assert r["mint_authority"] is None and r["freeze_authority"] is None
    assert r["supply"] == SUPPLY and r["decimals"] == 6
    # pump.fun usa Token-2022, no el SPL Token clásico. Importa para la regla de extensiones.
    assert r["is_token_2022"] is True
    assert r["extensions"] == ["metadataPointer", "tokenMetadata"]


def test_mint_inexistente_o_ilegible_no_revienta():
    assert _parse_mint_account(None)["screening_ok"] is False
    assert _parse_mint_account({"data": "opaco"})["screening_ok"] is False


# --- Extensiones (el hallazgo de ADR-0002) ---------------------------------------------------


def test_las_extensiones_normales_de_pumpfun_no_son_peligrosas():
    """Todo token de pump.fun lleva extensiones Token-2022.

    Una regla del tipo "rechaza si tiene extensiones" rechazaría el 100% de la población.
    """
    peligrosas, desconocidas = R.classify_extensions(["metadataPointer", "tokenMetadata"])
    assert peligrosas == [] and desconocidas == []


def test_detecta_permanent_delegate():
    """§7.2: permanentDelegate deja al creador moverte los tokens ya comprados."""
    peligrosas, _ = R.classify_extensions(["metadataPointer", "permanentDelegate"])
    assert peligrosas == ["permanentDelegate"]


def test_extension_nueva_se_marca_como_desconocida_no_como_benigna():
    """Lista de permitidas, no de prohibidas: lo nuevo se revisa, no se cuela."""
    _, desconocidas = R.classify_extensions(["metadataPointer", "algoQueNoExistiaAyer"])
    assert desconocidas == ["algoQueNoExistiaAyer"]


# --- Concentración por owner (§2.2) ----------------------------------------------------------


def test_agrupa_por_owner_no_por_token_account():
    """Un owner con varias ATAs, agrupado mal, SUBESTIMA la concentración.

    El error va justo en la dirección que te haría aceptar un token concentrado.
    """
    cuentas = [
        {"address": "ata1", "amount": "300"},
        {"address": "ata2", "amount": "300"},
        {"address": "ata3", "amount": "100"},
    ]
    owners = {"ata1": "ballena", "ata2": "ballena", "ata3": "otro"}
    top, detalle = R.concentration_by_owner(cuentas, owners, set(), top_n=1)
    assert top == 600  # 300+300 de la misma ballena, no 300
    assert detalle["owners_distintos"] == 2


def test_excluye_la_bonding_curve():
    """§2.2: sin excluirla verías concentración donde en realidad hay liquidez."""
    cuentas = [
        {"address": "ata_curva", "amount": "900"},
        {"address": "ata_dev", "amount": "100"},
    ]
    owners = {"ata_curva": CURVA, "ata_dev": "dev"}
    top, detalle = R.concentration_by_owner(cuentas, owners, {CURVA}, top_n=10)
    assert top == 100
    assert detalle["excluido_curva_y_vaults"] == 900


def test_cuenta_lo_que_no_pudo_resolver_owner():
    cuentas = [{"address": "huerfana", "amount": "500"}]
    top, detalle = R.concentration_by_owner(cuentas, {}, set())
    assert top == 0 and detalle["sin_owner_resuelto"] == 500


# --- Reglas como hipótesis (ADR-0002) --------------------------------------------------------


def test_token_normal_de_pumpfun_pasa_las_reglas():
    s = dict(_parse_mint_account(_mint_account()), top10_pct_by_owner=0.12)
    v = R.evaluate(s)
    assert v.decision == R.DECISION_PASS
    assert v.reasons == ()


def test_autoridades_activas_se_anotan():
    s = dict(
        _parse_mint_account(_mint_account(mint_auth="X", freeze_auth="Y")), top10_pct_by_owner=0.1
    )
    v = R.evaluate(s)
    assert v.decision == R.DECISION_FAIL
    assert R.R_MINT_AUTH in v.reasons and R.R_FREEZE_AUTH in v.reasons


def test_float_insuficiente_da_unknown_no_fail():
    """ADR-0003: en t=0 no hay nada que medir. UNKNOWN ≠ rechazado."""
    s = dict(_parse_mint_account(_mint_account()), top10_pct_by_owner=None)
    v = R.evaluate(s)
    assert v.decision == R.DECISION_UNKNOWN
    assert R.R_INSUFFICIENT_FLOAT in v.reasons


def test_concentracion_alta_se_anota():
    s = dict(_parse_mint_account(_mint_account()), top10_pct_by_owner=0.85)
    assert R.R_CONCENTRATION in R.evaluate(s).reasons


def test_screening_fallido_da_unknown():
    v = R.evaluate({"screening_ok": False})
    assert v.decision == R.DECISION_UNKNOWN


def test_todas_las_reglas_empiezan_en_measure():
    """ADR-0002: la promoción a asercion de sanidad la decide la MEDICIÓN, no una suposición."""
    assert set(R.RULE_CLASS.values()) == {R.MEASURE}


# --- Medición de varianza (ADR-0002) ---------------------------------------------------------


def test_feature_constante_se_detecta():
    """El caso que teme ADR-0002: F1 altísimo en otra población, cero varianza en la nuestra."""
    f = R.FeatureStats("freeze_authority_activa")
    for _ in range(500):
        f.add(False)
    assert f.is_constant
    assert f.minority_pct == 0.0
    assert "CONSTANTE" in f.verdict()


def test_feature_con_varianza_se_marca_para_medir():
    f = R.FeatureStats("concentracion_alta")
    for i in range(100):
        f.add(i % 4 == 0)
    assert not f.is_constant
    assert f.minority_pct == 25.0
    assert "varianza" in f.verdict()


def test_feature_casi_constante_se_degrada():
    f = R.FeatureStats("rara")
    for i in range(1000):
        f.add(i < 3)  # 0,3% de clase minoritaria
    assert f.minority_pct == pytest.approx(0.3)
    assert "degradar" in f.verdict()


# --- Muestreo determinista (ADR-0001 punto 4) -------------------------------------------------


def test_muestreo_completo_incluye_todo():
    incluido, prob = inclusion_probability("MintX", 1.0)
    assert incluido is True and prob == 1.0


def test_muestreo_es_determinista():
    """Con `random()` el replay analizaría otro subconjunto y rompería ADR-0007 y ADR-0010."""
    a = [inclusion_probability(f"Mint{i}", 0.5, "s") for i in range(200)]
    b = [inclusion_probability(f"Mint{i}", 0.5, "s") for i in range(200)]
    assert a == b


def test_muestreo_acierta_la_tasa_aproximada():
    incluidos = sum(inclusion_probability(f"Mint{i}", 0.25, "s")[0] for i in range(4000))
    assert 850 < incluidos < 1150  # ~25% de 4000


def test_la_semilla_cambia_la_muestra():
    a = {i for i in range(400) if inclusion_probability(f"M{i}", 0.5, "a")[0]}
    b = {i for i in range(400) if inclusion_probability(f"M{i}", 0.5, "b")[0]}
    assert a != b


def test_probabilidad_se_devuelve_para_reponderar():
    """Sin la probabilidad guardada EN LA FILA no se puede reponderar sin sesgo (ADR-0001)."""
    _, prob = inclusion_probability("MintX", 0.3, "s")
    assert prob == 0.3


# --- Screener contra un RPC falso ------------------------------------------------------------


class FakeRpc:
    def __init__(self, largest=None, owners=None, mint_account=None, fail=None):
        self._largest = largest if largest is not None else []
        self._owners = owners or {}
        self._mint = mint_account if mint_account is not None else _mint_account()
        self._fail = fail
        self.calls = []

    async def get_account_info(self, pubkey, encoding="jsonParsed"):
        self.calls.append("getAccountInfo")
        if self._fail:
            raise self._fail
        return self._mint

    async def get_token_largest_accounts(self, mint):
        self.calls.append("getTokenLargestAccounts")
        return self._largest

    async def get_multiple_accounts(self, pubkeys, encoding="jsonParsed", category="screening"):
        self.calls.append("getMultipleAccounts")
        return [
            {"data": {"parsed": {"info": {"owner": self._owners[p]}}}}
            if p in self._owners
            else None
            for p in pubkeys
        ]


async def test_screening_completo_hace_tres_llamadas():
    """Exactamente las tres de §4 Sprint 2, ni una más."""
    rpc = FakeRpc(
        largest=[
            {"address": "ata_curva", "amount": str(SUPPLY - 50_000_000_000_000)},
            {"address": "ata_dev", "amount": "50000000000000"},
        ],
        owners={"ata_curva": CURVA, "ata_dev": "dev"},
    )
    s = OnchainScreener(rpc)
    r = await s.screen(ScreeningRequest("MintA", CURVA))
    assert rpc.calls == ["getAccountInfo", "getTokenLargestAccounts", "getMultipleAccounts"]
    assert r["screening_ok"] is True
    assert r["curve_balance"] == SUPPLY - 50_000_000_000_000
    assert r["circulating_supply"] == 50_000_000_000_000
    # El dev tiene el 100% del float circulante.
    assert r["top10_pct_by_owner"] == pytest.approx(1.0)
    assert r["concentration_status"] == "medida"
    assert "screening_ms" in r


async def test_float_minimo_bloquea_la_medicion_en_t0():
    """ADR-0003: casi todo el supply en la curva ⇒ `None` explícito, no un número inventado."""
    rpc = FakeRpc(
        largest=[
            {"address": "ata_curva", "amount": str(SUPPLY - 1000)},
            {"address": "ata_dev", "amount": "1000"},
        ],
        owners={"ata_curva": CURVA, "ata_dev": "dev"},
    )
    r = await OnchainScreener(rpc).screen(ScreeningRequest("MintB", CURVA))
    assert r["top10_pct_by_owner"] is None
    assert r["concentration_status"] == R.R_INSUFFICIENT_FLOAT
    assert r["rules_decision"] == R.DECISION_UNKNOWN


async def test_la_cache_evita_repetir_llamadas():
    rpc = FakeRpc(largest=[], owners={})
    s = OnchainScreener(rpc)
    await s.screen(ScreeningRequest("MintC", CURVA))
    n = len(rpc.calls)
    await s.screen(ScreeningRequest("MintC", CURVA))
    assert len(rpc.calls) == n
    assert s.stats()["screening_cache_hits"] == 1


async def test_un_fallo_de_rpc_no_lanza_sino_que_se_registra():
    """Un screening fallido es un dato del registro contrafactual, no una excepción perdida."""
    r = await OnchainScreener(FakeRpc(fail=RuntimeError("nodo caido"))).screen(
        ScreeningRequest("MintD", CURVA)
    )
    assert r["screening_ok"] is False
    assert "nodo caido" in r["screening_error"]
    assert r["rules_decision"] == R.DECISION_UNKNOWN


# --- Screening diferido (carrera WebSocket vs RPC, medida el 2026-08-24) ----------------------


class _FakeClock:
    def read(self):
        from memecoin.clock import ClockReading

        return ClockReading(t_mono_ns=1, t_wall_ns=2, clock_offset_ms=0.0)


def _pool(monkeypatch, delay_s, concurrency=4, screen_impl=None):
    """Pool con un screener sustituido, para medir el planificador y no la red."""
    from memecoin.config import ScreeningConfig
    from memecoin.screening.worker import ScreeningWorkerPool

    cfg = ScreeningConfig(enabled=True, concurrency=concurrency, delay_s=delay_s)
    emitidos: list[dict] = []
    contador = iter(range(1, 10_000))
    pool = ScreeningWorkerPool(
        cfg,
        rpc=None,
        clock=_FakeClock(),
        run_id="r",
        emit=emitidos.append,
        next_seq=lambda: next(contador),
    )
    if screen_impl is not None:
        monkeypatch.setattr(pool._screener, "screen", screen_impl)
    return pool, emitidos


async def test_no_se_consulta_al_nodo_antes_de_cumplir_la_espera(monkeypatch):
    """El fallo real: preguntar a t=0 por una cuenta que el nodo aún no tiene.

    El WebSocket va por delante del estado RPC. Consultar sin esperar devolvió
    "mint_no_encontrado" sobre mints que segundos después se leen sin problema.
    """
    visto: list[float] = []

    async def screen(req):
        visto.append(time.monotonic())
        return {"mint": req.mint, "screening_ok": True}

    pool, emitidos = _pool(monkeypatch, delay_s=0.20, screen_impl=screen)
    async with pool:
        t0 = time.monotonic()
        assert pool.submit("MintA", CURVA) is True
        await asyncio.sleep(0.05)
        assert visto == [], "consultó antes de tiempo: la carrera sigue ahí"
        await asyncio.sleep(0.30)
        assert len(visto) == 1
        assert visto[0] - t0 >= 0.20
    assert emitidos and emitidos[0]["screening_waited_ms"] >= 200


async def test_la_espera_no_estrangula_el_caudal(monkeypatch):
    """Dormir DENTRO del worker limitaría a `concurrency/delay_s` tokens por segundo.

    Con 4 workers y 30 s serían 0,13/s contra los ~0,45/s que llegan: la cola crecería sin
    límite y el descarte se comería justo los datos de las ráfagas. Por eso la espera va en
    una etapa aparte, y 40 tokens salen en poco más de UNA espera, no en diez.
    """

    async def screen(req):
        return {"mint": req.mint, "screening_ok": True}

    pool, emitidos = _pool(monkeypatch, delay_s=0.20, concurrency=4, screen_impl=screen)
    async with pool:
        t0 = time.monotonic()
        for i in range(40):
            pool.submit(f"Mint{i}", CURVA)
        while len(emitidos) < 40 and time.monotonic() - t0 < 3.0:
            await asyncio.sleep(0.01)
    transcurrido = time.monotonic() - t0
    assert len(emitidos) == 40, f"sólo salieron {len(emitidos)}"
    assert transcurrido < 0.6, f"la espera está serializándose: {transcurrido:.2f}s"


async def test_cada_fila_guarda_lo_que_espero_de_verdad(monkeypatch):
    """`delay_s` se recalibra con la tabla, no con la intuición: hace falta el dato medido."""

    async def screen(req):
        return {"mint": req.mint, "screening_ok": True}

    pool, emitidos = _pool(monkeypatch, delay_s=0.15, screen_impl=screen)
    async with pool:
        pool.submit("MintA", CURVA)
        await asyncio.sleep(0.35)
    assert emitidos[0]["screening_delay_s"] == 0.15
    assert emitidos[0]["screening_waited_ms"] >= 150


# --- Saturación del top-N (medido el 2026-08-24) ----------------------------------------------


def test_top_n_saturado_se_marca_como_tal():
    """Con menos owners que `top_n`, "el top-10 tiene el 100%" es tautología, no medición.

    `getTokenLargestAccounts` devuelve el top-20. En un token recién nacido esas cuentas son
    TODOS los tenedores, así que la razón top_n/float sale 1,0 por construcción — medido: 1,000
    clavado en los 10 tokens medibles. Sin esta marca, el análisis confunde "concentrado" con
    "no había nada más que mirar".
    """
    cuentas = [{"address": f"a{i}", "amount": "100"} for i in range(3)]
    owners = {f"a{i}": f"o{i}" for i in range(3)}
    top, detalle = R.concentration_by_owner(cuentas, owners, set(), top_n=10)
    assert detalle["saturado"] is True
    assert top == 300  # los 3 owners son el "top-10" entero


def test_top_n_no_saturado_cuando_hay_owners_de_sobra():
    cuentas = [{"address": f"a{i}", "amount": "100"} for i in range(15)]
    owners = {f"a{i}": f"o{i}" for i in range(15)}
    _, detalle = R.concentration_by_owner(cuentas, owners, set(), top_n=10)
    assert detalle["saturado"] is False


def test_top1_conserva_varianza_donde_el_top_n_la_pierde():
    """Con 3 owners el top-10 es 100% en ambos casos; el top-1 distingue 90% de 40%."""
    concentrado = [
        {"address": "a", "amount": "900"},
        {"address": "b", "amount": "50"},
        {"address": "c", "amount": "50"},
    ]
    repartido = [
        {"address": "a", "amount": "400"},
        {"address": "b", "amount": "300"},
        {"address": "c", "amount": "300"},
    ]
    owners = {"a": "o1", "b": "o2", "c": "o3"}
    tc, dc = R.concentration_by_owner(concentrado, owners, set(), top_n=10)
    tr, dr = R.concentration_by_owner(repartido, owners, set(), top_n=10)
    assert tc == tr == 1000  # el top-10 no distingue nada
    assert dc["top1"] == 900 and dr["top1"] == 400  # el top-1 sí


async def test_el_screening_registra_el_top1():
    rpc = FakeRpc(
        largest=[
            {"address": "ata_curva", "amount": str(SUPPLY // 2)},
            {"address": "ata_dev", "amount": str(SUPPLY // 4)},
            {"address": "ata_otro", "amount": str(SUPPLY // 4)},
        ],
        owners={"ata_curva": CURVA, "ata_dev": "dev", "ata_otro": "otro"},
    )
    r = await OnchainScreener(rpc).screen(ScreeningRequest("MintE", CURVA))
    assert r["top10_pct_by_owner"] == pytest.approx(1.0)  # saturado, como en producción
    assert r["top1_pct_by_owner"] == pytest.approx(0.5)  # y aquí sí hay información
    assert r["conc_saturado"] is True
