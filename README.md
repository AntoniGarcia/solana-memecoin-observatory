# Sistema de trading de memecoins en Solana

Implementación del diseño de [ARQUITECTURA.md](ARQUITECTURA.md), con las revisiones registradas
en [docs/adr/](docs/adr/README.md).

**Estado: Sprint 1 ("el oído") completo + Sprint 2 ("el juicio") en marcha.** Escucha lanzamientos,
los deriva, los filtra, hace el screening on-chain y lo registra todo. No hay wallet, no se firma
nada, no se ejecuta ninguna operación. La regla de §4 se mantiene: hasta la semana 8 no hay una sola
transacción firmada.

> **Para que el FILTRO 1 funcione hace falta una API key de Helius (tier gratuito).** El endpoint
> público de Solana devuelve 429 en `getTokenLargestAccounts` de forma sistemática — no es cuestión
> de caudal, no sirve ese método. Sin key, el listener sigue capturando y el screening se registra
> como fallido; con key, arranca solo:
>
> ```bash
> MEMECOIN__RPC__URL="https://mainnet.helius-rpc.com/?api-key=TU_KEY" docker compose up -d listener
> ```

## Arranque

```bash
docker compose build
docker compose up -d listener
docker compose logs -f listener
```

Sin Docker (entorno local):

```bash
python -m venv .venv && ./.venv/Scripts/python.exe -m pip install -e ".[dev,analysis]"
./.venv/Scripts/python.exe -m memecoin.runner_live --config config/default.toml
```

## Qué mirar cada día

```bash
python scripts/analyze_sprint1.py --raw-dir data/raw
```

Y una vez haya screenings, qué reglas duras informan de algo (ADR-0002):

```bash
python scripts/measure_rule_variance.py --raw-dir data/raw
```

Cuatro salidas, en orden de importancia:

1. **Volumen** — lanzamientos/día. Insumo del presupuesto de créditos (ADR-0001).
2. **Socials** — cobertura de resolución (ADR-0012).
3. **Lift de Telegram** — el análisis obligatorio de §4 Sprint 1, con intervalo de confianza.
4. **Salud de la captura** — huecos de reconexión (gate del sprint: cero > 30 s), lag del event
   loop, eventos descartados.

## Comprobaciones

```bash
pytest                                            # 111 tests
ruff check . && ruff format --check .
python -m memecoin.replay.runner --verify         # fidelidad del replay (ADR-0007)
bash scripts/check_supply_chain.sh                # checklist de §5.3 sobre este repo
```

## Estructura

| Ruta | Qué es |
|:---|:---|
| `src/memecoin/pipeline.py` | Derivación compartida por el runner en vivo y el de replay (ADR-0007) |
| `src/memecoin/events.py` | Esquema de eventos. **Sólo aditivo** |
| `src/memecoin/ingest/` | Cliente WebSocket, cola drop-oldest, resolución de metadata |
| `src/memecoin/filters/metadata.py` | Filtro 0. **Registra pero no descarta** |
| `src/memecoin/rpc/` | Cliente RPC con cuota, reintentos y contable de créditos (ADR-0001) |
| `src/memecoin/screening/` | Filtro 1 on-chain. Reglas duras como **hipótesis a medir** (ADR-0002) |
| `src/memecoin/stats.py` | Intervalos de confianza. Parte del sistema, no del informe |
| `src/memecoin/storage/` | JSONL append-only + compactación a Parquet |
| `src/memecoin/replay/` | Arnés de replay determinista |
| `docs/adr/` | Revisiones del diseño |
| `deploy/` | Unidades systemd y provisión del VPS (aún sin usar) |

## Reglas que no se rompen

- **El payload crudo se guarda íntegro.** Los campos derivados se recomputan; un campo crudo
  descartado se perdió para siempre.
- **El esquema es sólo aditivo.** Se añaden campos, nunca se renombran ni se eliminan.
- **Nada bloqueante en el event loop.** Disco y NTP viven en hilos; la red no crítica, en etapa
  templada con cuota.
- **Un evento descartado se cuenta y se registra.** Nunca desaparece callado.
- **Los secretos sólo entran por entorno.** `config/default.toml` se versiona.
- **Una sola conexión WebSocket.** Varias = ban de una hora (§4 Sprint 1).
- **Ninguna regla decide sin lift medido** sobre nuestros propios datos (ADR-0002).
- **El muestreo es determinista por hash**, nunca `random()`: si no, el replay analiza otro
  subconjunto en cada ejecución y se rompen ADR-0007 y ADR-0010.
- **Los créditos se cobran por petición HTTP**, reintentos incluidos.

## Experimento de wallets (observación y simulación)

Se mantiene la captura de lanzamientos. El módulo `memecoin.wallets.runner` descubre
candidatos entre participantes de una muestra de nuestros tokens, captura su historial
mediante RPC estándar y compara **filtros / wallets / combinación** en fechas posteriores
a una selección congelada. No firma operaciones ni usa el feed de trades de pago.

```powershell
.\.venv\Scripts\python.exe -m memecoin.wallets.runner --env-file .env discover
.\.venv\Scripts\python.exe -m memecoin.wallets.runner --env-file .env collect
.\.venv\Scripts\python.exe -m memecoin.wallets.runner status
.\.venv\Scripts\python.exe -m memecoin.wallets.runner rank
```

Guía de ejecución, límites gratuitos y criterios de selección: [docs/wallets.md](docs/wallets.md).
El contador RPC ahora persiste en `data/state/rpc_credits.sqlite3` y se comparte entre
listener y CLI cuando usan el mismo volumen/configuración. Wallets tiene subcuotas de
100,000 créditos mensuales y 3,000 diarios, además del límite global y por ejecución.

## Operación supervisada y noticias

La captura principal está desplegada en Oracle, región Querétaro. La [guía del VPS](docs/oracle.md)
incluye acceso, estado del servicio, respaldo del corte y recuperación. Mantener detenida la
captura de Windows mientras Oracle esté activo para evitar duplicados y consumo doble de cuotas.

La [guía de operaciones](docs/operaciones.md) describe el supervisor para Windows, el arranque
al iniciar sesión y la parada ordenada. `scripts/start-research.ps1 -InstallStartup` prepara
listener, wallets, noticias y revisión horaria con recuperación de procesos; usar una sola
modalidad local o Docker. `memecoin.operations.review status` muestra los avisos locales y
el último informe de filtros/noticias. Los periodos con cobertura incompleta se marcan excluidos.

`memecoin.wallets.runner compare-filters --start ... --end ...` ejecuta la prueba de filtros
sin esperar una cohorte de wallets. `--news` añade un brazo experimental con noticias que
contienen un contrato explícito, desde su hora real de detección. Son resultados exploratorios.
El [recolector de noticias](docs/noticias.md) conserva fuentes, respuestas crudas, fechas y
promociones identificadas. No envía alertas externas, no firma transacciones y no decide compras.

El monitor puede enviar avisos operativos a tu chat privado de Telegram mediante el
[asistente local](docs/telegram.md): `scripts/configure-telegram.ps1`. Está desactivado hasta
configurarlo y probarlo. El token se introduce con entrada oculta. El calendario de precios
guarda sus pendientes en disco; los checkpoints vencidos durante una interrupción se cuentan
como perdidos y no se rellenan con precios actuales.

## Seguridad

Antes de añadir cualquier dependencia, lee §5.3 de ARQUITECTURA.md y ejecuta
`scripts/check_supply_chain.sh`. El árbol de dependencias es deliberadamente mínimo —tres
paquetes de runtime— porque cada uno es superficie de ataque. El desarrollo va en contenedor sin
credenciales del host montadas (ADR-0011).
