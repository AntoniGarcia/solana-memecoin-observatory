"""Cola acotada con política drop-oldest — ARQUITECTURA.md §2.2.

Justificación del documento: *"en una avalancha de lanzamientos, procesar un token de hace 30
segundos no vale nada — la mediana de tiempo hasta graduación es 1,66 minutos. Un token viejo en
la cola es basura que retrasa a uno fresco."*

De ahí salen dos requisitos que esta clase cumple:

- **Descartar lo viejo, no lo nuevo.** Al revés (rechazar el que llega) es lo que hace por
  defecto `asyncio.Queue`, y es exactamente la política equivocada aquí.
- **Contar lo descartado y hacerlo visible.** Un evento descartado es pérdida de datos y tiene
  que aparecer en los logs y en el informe. Una cola que descarta en silencio convierte un
  problema de capacidad en un sesgo invisible del dataset.
"""

from __future__ import annotations

import asyncio
from collections import deque
from typing import Any


class DropOldestQueue:
    """Cola asíncrona acotada que descarta el elemento **más antiguo** cuando se llena.

    Se usa `deque(maxlen=...)`, que descarta por la izquierda al insertar por la derecha, más un
    `asyncio.Event` para despertar a los consumidores. `put()` es síncrono y **nunca bloquea**:
    ninguna ruta de este objeto puede parar el event loop (§2.1).
    """

    def __init__(self, maxsize: int, name: str = "queue") -> None:
        if maxsize <= 0:
            raise ValueError("maxsize debe ser > 0")
        self._dq: deque = deque(maxlen=maxsize)
        self._name = name
        self._maxsize = maxsize
        self._not_empty = asyncio.Event()
        self._dropped_total = 0
        self._dropped_since_report = 0
        self._enqueued_total = 0
        self._closed = False

    @property
    def name(self) -> str:
        return self._name

    @property
    def maxsize(self) -> int:
        return self._maxsize

    @property
    def dropped_total(self) -> int:
        return self._dropped_total

    @property
    def enqueued_total(self) -> int:
        return self._enqueued_total

    def __len__(self) -> int:
        return len(self._dq)

    def put(self, item: Any) -> bool:
        """Encola. Devuelve `False` si hubo que descartar el elemento más antiguo.

        Síncrono y sin bloqueo, a propósito: se llama desde el lector del WebSocket, que no
        puede permitirse esperar a nadie.
        """
        dropped = len(self._dq) == self._maxsize
        if dropped:
            self._dropped_total += 1
            self._dropped_since_report += 1
        self._dq.append(item)
        self._enqueued_total += 1
        self._not_empty.set()
        return not dropped

    async def get(self) -> Any:
        """Extrae el elemento más antiguo, esperando si hace falta."""
        while True:
            if self._dq:
                item = self._dq.popleft()
                if not self._dq:
                    self._not_empty.clear()
                return item
            if self._closed:
                raise QueueClosed(self._name)
            self._not_empty.clear()
            await self._not_empty.wait()

    def get_nowait(self) -> Any:
        """Extrae sin esperar. `None` si está vacía (los eventos nunca son `None`)."""
        if not self._dq:
            return None
        item = self._dq.popleft()
        if not self._dq:
            self._not_empty.clear()
        return item

    def close(self) -> None:
        """Cierra la cola y despierta a los consumidores para que puedan terminar."""
        self._closed = True
        self._not_empty.set()

    def drain_drop_report(self) -> int:
        """Descartes desde el último informe, y pone el contador a cero.

        Lo consume el informe periódico, que emite un evento `queue_drop` si es > 0.
        """
        n = self._dropped_since_report
        self._dropped_since_report = 0
        return n

    def stats(self) -> dict:
        return {
            "queue_name": self._name,
            "queue_size": len(self._dq),
            "queue_maxsize": self._maxsize,
            "enqueued_total": self._enqueued_total,
            "dropped_total": self._dropped_total,
        }


class QueueClosed(Exception):
    """La cola se cerró y no queda nada por consumir."""
