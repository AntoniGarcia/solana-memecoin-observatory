"""Escritor JSONL append-only, fuera del event loop.

El requisito duro de ARQUITECTURA.md §2.1 es que el plano rápido **nunca se bloquee**. Escribir
a disco es I/O bloqueante, así que no puede ocurrir en el event loop: un `write()` que tropieza
con un fsync del sistema operativo puede parar el bucle decenas de milisegundos, y ese es todo
el presupuesto de decisión.

Diseño: el lado asíncrono sólo hace `queue.put_nowait()` sobre una `queue.Queue` de stdlib
—operación no bloqueante— y un **hilo dedicado** consume, formatea y escribe. El event loop
nunca toca el disco.

Rotación diaria por fecha UTC del reloj de pared del evento, para que la partición del fichero
coincida con la partición de Parquet y la compactación sea trivial.

Si la cola se llena se descarta y **se cuenta**: perder un evento es malo, bloquear la ingesta
es peor. Lo que no se hace nunca es descartar en silencio.
"""

from __future__ import annotations

import os
import queue
import threading
import time
from pathlib import Path

from ..events import to_json_line
from ..logging_setup import get_logger

log = get_logger(__name__)

_SENTINEL = object()


class JsonlWriter:
    """Escritor asíncrono-seguro con un hilo de escritura por instancia."""

    def __init__(
        self,
        raw_dir: str | Path,
        queue_maxsize: int = 50_000,
        fsync_every_n: int = 0,
        flush_interval_s: float = 2.0,
    ) -> None:
        self._dir = Path(raw_dir)
        self._dir.mkdir(parents=True, exist_ok=True)
        self._q: queue.Queue = queue.Queue(maxsize=queue_maxsize)
        self._fsync_every_n = fsync_every_n
        self._flush_interval_s = flush_interval_s
        self._thread: threading.Thread | None = None
        self._fh = None
        self._current_date: str | None = None
        self._written = 0
        self._dropped = 0
        self._since_fsync = 0
        self._lock = threading.Lock()

    # --- API del lado asíncrono (no bloqueante) ------------------------------------------

    def write(self, event: dict) -> bool:
        """Encola un evento. Devuelve `False` si se descartó por cola llena.

        NO BLOQUEA. Es la única función de este módulo que llama el event loop.
        """
        try:
            self._q.put_nowait(event)
            return True
        except queue.Full:
            with self._lock:
                self._dropped += 1
            return False

    @property
    def dropped(self) -> int:
        with self._lock:
            return self._dropped

    @property
    def written(self) -> int:
        with self._lock:
            return self._written

    def stats(self) -> dict:
        with self._lock:
            return {
                "writer_written_total": self._written,
                "writer_dropped_total": self._dropped,
                "writer_queue_size": self._q.qsize(),
                "writer_current_file": self._current_date,
            }

    # --- Hilo de escritura -----------------------------------------------------------------

    def _path_for(self, date_str: str) -> Path:
        return self._dir / f"{date_str}.jsonl"

    @staticmethod
    def _date_of(event: dict) -> str:
        """Fecha UTC del evento, tomada de su reloj de pared.

        Se usa el reloj del **evento** y no el de la escritura para que un evento nunca acabe en
        la partición del día equivocado por culpa de un retraso de la cola.
        """
        t_wall_ns = event.get("t_wall_ns")
        secs = (t_wall_ns / 1e9) if t_wall_ns else time.time()
        return time.strftime("%Y-%m-%d", time.gmtime(secs))

    def _ensure_file(self, date_str: str) -> None:
        if self._current_date == date_str and self._fh is not None:
            return
        if self._fh is not None:
            self._fh.flush()
            self._fh.close()
        self._fh = self._path_for(date_str).open("a", encoding="utf-8", buffering=1024 * 64)
        self._current_date = date_str
        log.info("writer_rotated", extra={"file": str(self._path_for(date_str))})

    def _run(self) -> None:
        last_flush = time.monotonic()
        while True:
            try:
                item = self._q.get(timeout=self._flush_interval_s)
            except queue.Empty:
                item = None

            if item is _SENTINEL:
                break

            if item is not None:
                try:
                    self._ensure_file(self._date_of(item))
                    self._fh.write(to_json_line(item) + "\n")  # type: ignore[union-attr]
                    with self._lock:
                        self._written += 1
                    self._since_fsync += 1
                except Exception as exc:  # el hilo de escritura no puede morir
                    log.error("writer_error", extra={"error": str(exc)[:300]})

            now = time.monotonic()
            need_fsync = self._fsync_every_n > 0 and self._since_fsync >= self._fsync_every_n
            if self._fh is not None and (need_fsync or now - last_flush >= self._flush_interval_s):
                try:
                    self._fh.flush()
                    if need_fsync:
                        os.fsync(self._fh.fileno())
                        self._since_fsync = 0
                except Exception as exc:
                    log.error("writer_flush_error", extra={"error": str(exc)[:300]})
                last_flush = now

        if self._fh is not None:
            self._fh.flush()
            self._fh.close()
            self._fh = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="jsonl-writer", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 10.0) -> None:
        """Vacía la cola y cierra el fichero. Se llama en el apagado ordenado."""
        if self._thread is None:
            return
        self._q.put(_SENTINEL)
        self._thread.join(timeout=timeout)
        self._thread = None
