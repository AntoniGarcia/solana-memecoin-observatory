"""Cola drop-oldest (§2.2). La política importa: descartar lo NUEVO sería lo contrario."""

import asyncio

import pytest

from memecoin.ingest.queue import DropOldestQueue, QueueClosed


async def test_descarta_el_mas_antiguo_no_el_nuevo():
    q = DropOldestQueue(maxsize=3, name="t")
    for i in range(5):
        q.put(i)
    # Entraron 0..4 con capacidad 3: sobreviven los tres ÚLTIMOS.
    assert [await q.get() for _ in range(3)] == [2, 3, 4]
    assert q.dropped_total == 2


async def test_put_devuelve_false_al_descartar():
    q = DropOldestQueue(maxsize=2)
    assert q.put("a") is True
    assert q.put("b") is True
    assert q.put("c") is False  # hubo que tirar "a"


async def test_get_espera_hasta_que_haya_elemento():
    q = DropOldestQueue(maxsize=4)
    task = asyncio.create_task(q.get())
    await asyncio.sleep(0.01)
    assert not task.done()
    q.put("x")
    assert await asyncio.wait_for(task, timeout=1.0) == "x"


async def test_close_despierta_al_consumidor():
    """Sin esto, el apagado ordenado se cuelga esperando un evento que no va a llegar."""
    q = DropOldestQueue(maxsize=2)
    task = asyncio.create_task(q.get())
    await asyncio.sleep(0.01)
    q.close()
    with pytest.raises(QueueClosed):
        await asyncio.wait_for(task, timeout=1.0)


async def test_contador_de_descartes_es_visible_y_se_vacia():
    """Un evento descartado es pérdida de datos: nunca puede desaparecer callado."""
    q = DropOldestQueue(maxsize=1)
    for i in range(4):
        q.put(i)
    assert q.dropped_total == 3
    assert q.drain_drop_report() == 3
    assert q.drain_drop_report() == 0  # ya informado
    assert q.dropped_total == 3  # el acumulado no se pierde
    assert q.stats()["queue_maxsize"] == 1


async def test_maxsize_invalido():
    with pytest.raises(ValueError):
        DropOldestQueue(maxsize=0)
