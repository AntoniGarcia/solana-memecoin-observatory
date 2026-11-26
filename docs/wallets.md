# Experimento de wallets con RPC gratuito

Para el inicio, la revisión diaria y la recuperación tras una interrupción, seguir la
[guía de operaciones](operaciones.md).

Se conserva la captura de lanzamientos. Este experimento añade descubrimiento, historial
público de wallets, selección congelada y simulación de tres alternativas. Ningún comando
firma transacciones, solicita claves privadas ni contrata un servicio. Los candidatos no se
etiquetan como rentables hasta superar los criterios; no se completa una lista con wallets
que no califican.

## Empezar en Windows

Desde la raíz del proyecto, con el entorno Python existente:

```powershell
# Descubrir hasta 10 candidatos; máximo 150 intentos RPC, reintentos incluidos.
.\.venv\Scripts\python.exe -m memecoin.wallets.runner --env-file .env discover

# Recoger un lote de historial; cada ejecución reanuda los cursores guardados.
.\.venv\Scripts\python.exe -m memecoin.wallets.runner --env-file .env collect

# Mantener el proceso abierto: un ciclo cada 15 minutos, más su tiempo de trabajo.
.\.venv\Scripts\python.exe -m memecoin.wallets.runner --env-file .env watch

# Consultas locales, sin solicitudes de red.
.\.venv\Scripts\python.exe -m memecoin.wallets.runner status
.\.venv\Scripts\python.exe -m memecoin.wallets.runner rank
```

La captura principal debe seguir activa para obtener precios y filtros de los tokens nuevos.
Si Docker no está disponible, se puede ejecutar en otra terminal con la configuración explícita:

```powershell
.\.venv\Scripts\python.exe -m memecoin.runner_live --env-file .env
```

Usar una sola instancia del listener: nunca arrancarlo localmente si ya está corriendo en Docker.
El recolector de wallets usa HTTP y no abre otra conexión WebSocket.

El 8 de septiembre de 2026 se iniciaron ambos procesos locales en segundo plano. Sus PID
quedan en `data/research-listener.pid` y `data/wallets/watch.pid`; los registros están en
`data/research-listener.log`, `data/research-listener.err.log`, `data/wallets/watch.log` y
`data/wallets/watch.err.log`. Son procesos de esta sesión de Windows, sin reinicio automático:
al apagar o reiniciar la computadora hay que iniciarlos de nuevo. El historial y las cuotas
persisten en disco. Para revisar el último ciclo terminado:

```powershell
Get-Content data/wallets/watch.log -Tail 1
```

Ese registro describe la modalidad inicial. Desde el 17 de septiembre, la modalidad recomendada
es el supervisor de [operaciones](operaciones.md), con rutas y estado en `data/operations`.

`--env-file` es explícito: solo lee variables `MEMECOIN__`, no ejecuta código y respeta las
variables ya presentes en el entorno. No imprime credenciales. El listener y el CLI deben
usar el mismo `rpc.credit_state_path` para compartir el límite. Si se ejecutan en distintos
contenedores, hay que montar el mismo directorio `data`.

`watch --cycles 1` hace una comprobación acotada. `collect --force` permite adelantar un ciclo
sin eludir las cuotas. Cerrar la terminal termina la captura; para continuidad usar el servicio
Docker y mantener encendidos la computadora y el motor Docker. El bloqueo del SO evita dos
capturas simultáneas sobre la misma base de wallets y se libera incluso tras un crash.

## Docker

```bash
docker compose build
docker compose --profile research run --rm wallets python -m memecoin.wallets.runner discover
docker compose --profile research up -d listener wallets
docker compose logs --tail 50 wallets
```

El perfil `research` es opt-in. Reconstruir también el listener actualizado antes de ejecutarlo
junto al recolector: versiones antiguas usan contadores en memoria y no comparten el libro RPC.
Las claves entran mediante `.env` en Compose. No ejecutar otro recolector local contra ese volumen.

## Qué se captura y qué puede faltar

1. `discover` toma una muestra determinista de los tokens en `data/raw`, sin seleccionar por
   graduación. Consulta hasta 20 firmas por curva y cinco transacciones por token. Extrae
   participantes de swaps reconocidos y excluye al creador conocido de ese token. Son
   participantes recientes en esas curvas, no necesariamente sus primeros compradores.
2. `collect/watch` usa `getSignaturesForAddress` y `getTransaction` estándar, con compromiso
   `finalized`. Pagina hasta cubrir los 30 días anteriores al registro de la wallet y después
   continúa hacia adelante. Una página llena conserva un cursor pendiente; no se declara
   cubierta hasta terminar el tramo. Las transacciones null se reintentan de forma acotada;
   si siguen inaccesibles, permanecen registradas como ausencias.
3. SQLite conserva firmas, transacciones crudas, `slot`, tiempo de bloque, instante de
   descubrimiento e instante real de descarga. La clave `(wallet, signature)` evita duplicados.
La captura recuperada del historial no se convierte retroactivamente en una señal en vivo.
4. El decodificador reconoce instrucciones Pump/PumpSwap conocidas y cruza balances propios de
   tokens y SOL/WSOL. Distingue compras, ventas, transferencias, fallos y desconocidos. Las rentas
   de cuentas SPL propias se neutralizan; las comisiones pagadas se conservan en el flujo neto.
   Rutas de varios tokens, versiones o protocolos no soportados quedan UNKNOWN. Esto limita
   cobertura y evita atribuir rentabilidad a movimientos ambiguos.

Las consultas a una dirección solo recuperan transacciones que la referencian en `accountKeys`.
No garantizan detectar transferencias a cualquier token account suyo cuando el owner no aparece.
Un inventario incongruente se marca como desconocido. No es una auditoría exhaustiva de todas
las direcciones controladas por una persona ni un ranking mundial de traders.

Si la cola de transacciones pendientes supera dos lotes de trabajo, se pausa la búsqueda de
nuevas firmas hasta descargar el atraso. Los cupos de descarga se reparten entre wallets;
una cuenta muy activa no ocupa por sí sola todo el lote. La captura pendiente conserva sus
cursores, pero mientras se recupera el historial no debe interpretarse como monitoreo instantáneo.

## Límites de recursos

- Cuota global: `rpc.monthly_credit_limit`, menos su reserva, persistida por mes calendario UTC.
- Subcuota de wallets: **100,000 créditos/mes y 3,000/día** por defecto. Incluye descubrimiento.
- `discover` y `collect`: máximo **150 créditos por ejecución**, configurable con `--max-credits`.
- `watch`: máximo **150 por ciclo**, siempre sujeto a las dos cuotas persistentes anteriores.
- Un recolector: **1 solicitud/segundo**; listener configurado a 8 RPS. No aumentar ambos sin
  verificar el límite agregado del proveedor. El libro SQLite controla créditos, no RPS globales.

Los reintentos se contabilizan antes de salir. Alcanzar una cuota conserva pendientes y no impide
que el listener utilice su presupuesto restante. El consumo de otras aplicaciones, o el realizado
antes de crear el libro local, no se conoce: contrastar con el panel del proveedor. El ciclo UTC
local tampoco implica que la renovación contractual ocurra ese día. El historial de wallets muy
activas puede tardar varios días en completarse; 15 minutos de polling no garantizan esa latencia
de señal si hay cola pendiente.

No se usa `subscribeAccountTrade`, que PumpPortal factura por evento. Una muestra de wallets y
consultas periódicas permite investigar bajo la cuota gratuita, pero no replicar bots de segundos.

## Selección antes de evaluar

`rank` reconstruye ciclos completos de compra y venta por mint, contabiliza costes de red y
penaliza inventario abierto valorándolo a cero como cota conservadora. Un ingreso de tokens por
transferencia no tiene coste cero conocido: contamina la base de coste y evita aprobar esa wallet.

La política inicial exige al menos 20 ciclos completos, dos semanas con resultados positivos,
mediana de tenencia de al menos cinco minutos, resultado positivo incluso quitando la mejor
operación y restando el inventario abierto, y ausencia de huecos/ambigüedades detectados.
Estos umbrales son una política de investigación versionada, no prueba estadística de ventaja.

Cuando haya candidatos que superen esos controles, elegir una fecha de corte de entrenamiento:

```powershell
.\.venv\Scripts\python.exe -m memecoin.wallets.runner freeze --name cohorte-01 --train-until 2026-09-15T00:00:00Z
```

La fecha es ilustrativa: usar un corte pasado con historial disponible. El comando rechaza fechas
futuras y cohortes vacías. La cohorte es inmutable; nunca sobrescribirla ni seleccionar ganadores
con datos del mismo periodo usado para evaluar. La prueba empieza como mínimo en el instante
real de creación de la cohorte, aunque el historial se hubiera descargado retrospectivamente.

## Comparar las tres alternativas

Tras capturar un periodo NUEVO, posterior a `freeze`:

```powershell
.\.venv\Scripts\python.exe -m memecoin.wallets.runner compare --cohort cohorte-01 --end 2026-09-22T00:00:00Z
```

El ejemplo requiere que esas fechas ya hayan ocurrido y existan datos. Resultado completo en
`data/wallets/comparison.json`; todas las ejecuciones se registran en SQLite, con política y hash
de los datos procesados para no ocultar variantes probadas.

- **Filtros:** metadata PASS y screening PASS conocidos antes de emitir la señal.
- **Wallets:** compra reconocida de una wallet de la cohorte congelada, usando su instante real
  de observación; descarta señales anteriores a la evaluación o demasiado antiguas.
- **Combinación:** ambas condiciones, desde el momento en que se conocen las dos.

Todos tienen un SOL de capital ficticio, 0.01 SOL por posición, máximo cinco posiciones, una
entrada por token y salida tras 15 minutos desde el fill modelado. Son parámetros experimentales,
no recomendaciones de inversión. La selección 5% del screening limita también los brazos con
filtros: no comparar sus números brutos de operaciones como si tuvieran la misma cobertura.

La entrada usa la primera observación posterior a señal + latencia; la salida usa la primera
observación posterior al horizonte + latencia. Espera máxima de cotización: 120 segundos.
Las filas nuevas de precio guardan slot, owner, unidad de cotización y cuenta cruda. Solo se
cotiza la curva SOL verificada según el IDL compatible; los datos antiguos sin procedencia
suficiente no se rellenan por suposición. Migraciones, falta de reservas y salidas ilegibles
permanecen como posiciones abiertas no observables, con cota de pérdida del coste comprometido.

Se modelan 125 bps por lado, 5,000 lamports de red por lado y 100 bps adicionales de ejecución
adversa por lado; se pueden variar por CLI y quedan registrados. Son supuestos, no slippage
medido, ni todos los costes posibles de creación de cuentas, tips o ejecución fallida. La fórmula
es una aproximación conservadora de producto constante, no una reproducción certificada del
contrato. No hay fills de PumpSwap, stops intrabar ni certificación de rentabilidad estadística.
Un resultado positivo aquí autoriza investigar más; no es un criterio suficiente para dinero real.

## Verificación y fuentes

```powershell
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\ruff.exe format --check .
```

Fuentes técnicas consultadas el 8 de septiembre de 2026:

- [RPC getSignaturesForAddress](https://solana.com/docs/rpc/http/getsignaturesforaddress).
- [Estructuras de transacciones RPC](https://solana.com/docs/rpc/json-structures).
- [IDL Pump](https://github.com/pump-fun/pump-public-docs/blob/main/idl/pump.json) e
  [IDL PumpSwap](https://github.com/pump-fun/pump-public-docs/blob/main/idl/pump_amm.json).
- [Quote mint al crear monedas](https://github.com/pump-fun/pump-public-docs/blob/main/docs/instructions/COIN_CREATION.md).
- [Créditos Helius](https://www.helius.dev/docs/billing/credits),
  [feeds PumpPortal](https://pumpportal.fun/data-api/real-time/) y
  [comisiones Pump](https://pump.fun/docs/fees).
