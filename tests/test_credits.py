"""Contable de créditos y limitador de caudal — ADR-0001 punto 3, ADR-0004."""

import asyncio

import pytest

from memecoin.rpc.credits import BudgetExceeded, CreditAccountant
from memecoin.rpc.ratelimit import TokenBucket


def test_cobra_y_descuenta():
    c = CreditAccountant(monthly_limit=1000, reserve_pct=0.0)
    assert c.charge("getAccountInfo") == 1
    assert c.charge("getProgramAccounts") == 10
    assert c.stats()["credits_spent"] == 11
    assert c.available == 989


def test_rechaza_al_llegar_al_techo_sin_cobrar_nada():
    """Se cobra por adelantado: si cobráramos después, una ráfaga se pasaría del techo."""
    c = CreditAccountant(monthly_limit=10, reserve_pct=0.0)
    c.charge("getAccountInfo", n=10)
    gastado = c.stats()["credits_spent"]
    with pytest.raises(BudgetExceeded):
        c.charge("getAccountInfo")
    # El intento fallido no debe haber movido el contador.
    assert c.stats()["credits_spent"] == gastado
    assert c.stats()["credits_rejected_calls"] == 1


def test_la_reserva_corta_antes_del_100_por_ciento():
    """Quedarse a cero de golpe deja a medias los seguimientos ya empezados."""
    c = CreditAccountant(monthly_limit=1000, reserve_pct=0.10)
    assert c.available == 900
    c.charge("getAccountInfo", n=900)
    with pytest.raises(BudgetExceeded):
        c.charge("getAccountInfo")


def test_contabilidad_por_categoria():
    """Sin desglose no se sabe qué se comió el presupuesto: screening o seguimiento."""
    c = CreditAccountant(monthly_limit=1000, reserve_pct=0.0)
    c.charge("getAccountInfo", n=5, category="screening")
    c.charge("getMultipleAccounts", n=3, category="tracking")
    assert c.stats()["credits_by_category"] == {"screening": 5, "tracking": 3}


def test_proyeccion_mensual_detecta_el_exceso_de_adr_0001():
    """Con ~38.700 lanzamientos/día el presupuesto no da. Hay que avisar ANTES del primer 429."""
    c = CreditAccountant(monthly_limit=1_000_000, reserve_pct=0.0)
    # 1.000 créditos en 60 s ⇒ 1.000 × (30×86400/60) = 43,2 M al mes.
    c.charge("getAccountInfo", n=1000)
    proyeccion = c.project_monthly(elapsed_s=60)
    assert proyeccion == pytest.approx(43_200_000, rel=0.01)
    assert proyeccion > c.stats()["credits_limit"]


def test_can_afford_y_refund():
    c = CreditAccountant(monthly_limit=10, reserve_pct=0.0)
    assert c.can_afford("getAccountInfo")
    c.charge("getAccountInfo", n=10)
    assert not c.can_afford("getAccountInfo")
    c.refund("getAccountInfo", n=5)
    assert c.can_afford("getAccountInfo")


def test_coste_por_metodo_configurable():
    c = CreditAccountant(monthly_limit=100, costs={"caro": 50}, reserve_pct=0.0)
    assert c.cost_of("caro") == 50
    assert c.cost_of("desconocido") == 1  # por defecto, 1


# --- Token bucket -------------------------------------------------------------------------


async def test_bucket_permite_la_rafaga_inicial():
    """Los lanzamientos llegan a ráfagas; el bucket las absorbe hasta `capacity`."""
    b = TokenBucket(rate_rps=10, capacity=5)
    t0 = asyncio.get_running_loop().time()
    for _ in range(5):
        await b.acquire()
    assert asyncio.get_running_loop().time() - t0 < 0.05


async def test_bucket_frena_al_pasarse_de_cuota():
    """Sin esto, el endpoint público devuelve 429 y el screening no funciona."""
    b = TokenBucket(rate_rps=20, capacity=1)
    t0 = asyncio.get_running_loop().time()
    for _ in range(5):
        await b.acquire()
    transcurrido = asyncio.get_running_loop().time() - t0
    # 1 gratis + 4 a 20/s = ~0,2 s como mínimo.
    assert transcurrido >= 0.15
    assert b.stats()["bucket_waits"] >= 4


async def test_try_acquire_no_espera():
    b = TokenBucket(rate_rps=1, capacity=1)
    assert b.try_acquire() is True
    assert b.try_acquire() is False


async def test_rate_invalido():
    with pytest.raises(ValueError):
        TokenBucket(rate_rps=0)


# --- Cobro por intento, no por llamada lógica ------------------------------------------------


async def test_los_reintentos_se_cobran():
    """Los proveedores facturan por petición HTTP. Si un reintento saliera gratis en nuestra
    contabilidad, el consumo real se dispararía justo cuando algo va mal — que es cuando más
    reintentos hay — y el techo de ADR-0001 no protegería nada.

    Observado en real contra el endpoint público: 15 peticiones para 6 llamadas lógicas.
    """
    import httpx

    from memecoin.rpc.client import RpcError, SolanaRpcClient

    intentos = {"n": 0}

    def handler(request):
        intentos["n"] += 1
        return httpx.Response(429, json={"error": "slow down"})

    acc = CreditAccountant(monthly_limit=1000, reserve_pct=0.0)
    cli = SolanaRpcClient("http://test", rate_rps=1000, accountant=acc, max_retries=2)
    cli._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(RpcError):
            await cli.call("getAccountInfo", ["x"])
    finally:
        await cli._client.aclose()

    assert intentos["n"] == 3  # 1 original + 2 reintentos
    assert acc.stats()["credits_spent"] == 3  # y los 3 se cobran


async def test_sin_presupuesto_no_se_reintenta():
    """El presupuesto agotado corta también los reintentos: es una decisión, no un error de red."""
    import httpx

    from memecoin.rpc.client import SolanaRpcClient

    def handler(request):
        return httpx.Response(429, json={"error": "slow down"})

    acc = CreditAccountant(monthly_limit=2, reserve_pct=0.0)
    cli = SolanaRpcClient("http://test", rate_rps=1000, accountant=acc, max_retries=5)
    cli._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(BudgetExceeded):
            await cli.call("getAccountInfo", ["x"])
    finally:
        await cli._client.aclose()
    assert acc.stats()["credits_spent"] == 2
