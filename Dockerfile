# Entorno de ejecución — implementa ADR-0011.
#
# Dos objetivos, y el segundo importa tanto como el primero:
#   1. Paridad con producción: Linux, Python 3.12, mismo árbol de dependencias.
#   2. Cumplir §5.3 por construcción. El documento exige desarrollar en un entorno desechable
#      "sin acceso a tus claves SSH, ~/.aws, tokens de GitHub ni perfiles de navegador". La
#      máquina de desarrollo SÍ tiene todo eso, así que el aislamiento no puede depender de la
#      disciplina de quien teclea: lo da el contenedor.
#
# El `pip install` de cualquier dependencia ejecuta código de terceros. Que lo haga aquí dentro
# y como usuario sin privilegios es toda la diferencia.

FROM python:3.12-slim-bookworm AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    TZ=UTC

# tini como PID 1: reenvía SIGTERM correctamente, que es lo que dispara el apagado ordenado
# del runner (vaciar la cola del escritor antes de morir). Sin él, `docker stop` mata a lo bruto
# y se pierden los últimos eventos en cada reinicio.
RUN apt-get update \
 && apt-get install -y --no-install-recommends tini ca-certificates \
 && rm -rf /var/lib/apt/lists/*

# Usuario sin privilegios (§4 Sprint 0: "usuario sin root").
RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin memecoin

WORKDIR /app

# Capa de dependencias separada del código: cambiar una línea de Python no reinstala pyarrow.
COPY pyproject.toml README.md ./
COPY src/ ./src/
RUN pip install --no-cache-dir . \
 && python -c "import memecoin, websockets, pyarrow, httpx; print('deps ok')"

COPY config/ ./config/
COPY scripts/ ./scripts/

# `data` es el ÚNICO punto de escritura, y el único volumen que se monta desde el host.
RUN mkdir -p /app/data/raw /app/data/parquet && chown -R memecoin:memecoin /app/data

USER memecoin

# Los logs van a stdout en JSON; el supervisor decide (ADR-0011). Sin journald aquí dentro.
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["python", "-m", "memecoin.runner_live", "--config", "config/default.toml"]
