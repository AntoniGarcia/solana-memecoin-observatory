# Guía de operaciones

Objetivo: mantener la captura gratuita, completar el historial de las wallets candidatas y
evaluar las estrategias con dinero simulado. Los comandos se ejecutan en PowerShell, desde
`C:\Users\Luis\Documents\1_Sistema_memecoin`.

## Operación recomendada desde el 17 de septiembre

El supervisor inicia cuatro componentes: lanzamientos, wallets, noticias y revisión. Reinicia un proceso
que termina y solicita una parada/reinicio si deja de escribir registros durante un plazo
amplio (15 minutos listener, 40 wallets, 20 noticias y 10 revisión). El listener también termina con error
si una tarea principal se detiene, para que el supervisor pueda recuperarlo.

```powershell
# Primera instalación, o activar el inicio al iniciar sesión de este usuario:
.\scripts\start-research.ps1 -InstallStartup

# Estado local; comprobar que 'at' es reciente y que hay progreso de cada componente:
.\.venv\Scripts\python.exe -m memecoin.operations.supervisor status
.\.venv\Scripts\python.exe -m memecoin.news.runner status
.\.venv\Scripts\python.exe -m memecoin.wallets.runner diagnose
.\.venv\Scripts\python.exe -m memecoin.operations.review status

# Parada ordenada de todos los componentes (puede tardar hasta tres minutos):
.\.venv\Scripts\python.exe -m memecoin.operations.supervisor stop
```

La tarea de Windows usa permisos normales del usuario, sin contraseña guardada. Arranca al
iniciar sesión, no mientras la computadora está apagada ni antes de entrar a Windows. No cambia
la política de suspensión. Una parada explícita crea `data/operations/supervisor.stop` y se
mantiene detenida tras reiniciar; `start-research.ps1` retira esa señal cuando se inicia otra vez.
No correr servicios Docker a la vez que el supervisor local.

El 2 de octubre se encontró también `memecoin-listener` activo en Docker, escribiendo en
el mismo directorio que Windows. Se detuvo ese contenedor y se desactivó su reinicio
automático, tanto en el contenedor como en Compose. Los bloqueos de archivos de Windows
y Linux no deben considerarse una exclusión mutua fiable entre estas dos modalidades.
Una captura Docker sólo se inicia expresamente después de detener el supervisor local.

Instalación verificada el 17 de septiembre: tarea Windows
`MemecoinResearch-1_Sistema_memecoin` en estado Running, tres componentes activos, parada
ordenada del listener y recuperación del recolector de noticias comprobadas. Es una comprobación
de ese instante: consultar siempre el estado reciente, no tomar esta nota como estado en vivo.

El historial de wallets es reanudable. Desde el 3 de octubre, el calendario de precios guarda
una copia atómica antes y después de cada ciclo y en la parada ordenada, en
`data/state/tracking-pending.json`. Al reiniciar recupera los checkpoints futuros y los que
tengan hasta 120 segundos de atraso, conservando la edad real del token. Los más antiguos
se cuentan como vencidos: un precio actual no reconstruye un precio histórico. Un cierre
brusco puede perder lo incorporado desde la última copia (normalmente un tick de 30 segundos,
más el trabajo en curso). Una copia corrupta se conserva como `tracking-pending-corrupt-*.json`
y se registra el fallo de recuperación; la captura nueva puede continuar.

El 2 de octubre se detectó que `status.json` contenía bytes nulos y bloqueaba el arranque.
El supervisor conserva ahora una copia `status-corrupt-*.json`, verifica los bloqueos de los
componentes incluso si el estado falta o está dañado y reconstruye su estado al arrancar.
Las escrituras de estado se sincronizan a disco antes del reemplazo. Las tres bases SQLite
pasaron `PRAGMA quick_check`; esto no recupera los precios ausentes entre el 18 de septiembre
y el reinicio del 2 de octubre. Ese intervalo no debe tratarse como captura continua.

Los registros nuevos están en `data/operations/logs`, con una ruta por arranque. Los registros
anteriores se conservan. `data/operations/status.json` indica PID, ruta y última actividad; no
confiar solo en que el archivo exista. No hay todavía rotación automática de los JSONL crudos:
revisar espacio libre. Las cuotas limitan red/RPC, no garantizan almacenamiento ilimitado.

El recolector actualiza `data/wallets/diagnostics.json` en el primer ciclo y cada seis ciclos.
Este informe separa historial pendiente de movimientos no soportados; no relaja los criterios
ni convierte UNKNOWN en una compra/venta supuesta. La simulación independiente y sus límites
se explican en [noticias y prueba de filtros](noticias.md).

Las instrucciones siguientes para dos terminales son una alternativa manual de diagnóstico.
Detener primero el supervisor; no mezclarlas con los procesos supervisados.

## Revisión automática desde el 2 de octubre

El cuarto componente revisa el estado cada minuto y compara **filtros / filtros con noticias**
por horas UTC, con dos minutos de margen para vaciar los búferes. Empieza con la hora de su
primera activación; al reiniciar continúa desde el periodo pendiente guardado en SQLite.
Procesa una hora pendiente por ciclo. No descarga datos ni consume créditos RPC adicionales.

Los resultados quedan en `data/operations/reports/filters-news-*.json`. El comando
`memecoin.operations.review status` muestra las alertas activas y la ruta del último informe;
`stale: true` indica que ese estado ya no está actualizado. Los diagnósticos cuentan el último
veredicto por token, los motivos de rechazo, la falta de screening y las noticias excluidas.
No se confunde publicidad de DEX Screener con una noticia válida.

Los periodos con reinicios, posibles capturas duplicadas, pérdida de cola, líneas inválidas o silencios mayores de diez
minutos llevan `automatic_review.status: excluded_coverage`. Sus cálculos se conservan para
diagnóstico, pero se excluyen de conclusiones comparativas. No detectar huecos tampoco prueba
una captura completa. Se leen los archivos diarios UTC del periodo y el día previo; no se
arrastra el estado anterior de filtros ni noticias. Cada hora reinicia el capital simulado:
**no sumar sus ganancias como si fueran una cartera continua**. Las señales del final de la
hora pueden quedar sin salida observable y conservan la valoración conservadora de su coste.

Los avisos cubren falta de progreso, estado atrasado del supervisor, errores de fuentes,
datos crudos sin escritura, errores de evaluación y menos de 1 GiB de disco libre. Se guardan
en `data/operations/review.sqlite3`, tablas `alerts` y `alert_history`: apertura, cambio y
resolución, sin repetir el mismo aviso cada minuto. Son avisos consultables localmente,
con envío opcional a Telegram siguiendo [el asistente de configuración](telegram.md).
Sin esa configuración no se envían mensajes al teléfono. Si toda la computadora está apagada,
este monitor tampoco puede avisar; consultar la antigüedad del estado al volver.

Desde el 3 de octubre, la revisión v2 excluye del experimento los tokens que aparecen en varios
lanzamientos. Si todos esos registros pertenecen a una misma captura conocida, no descarta
automáticamente toda la hora: puede haber cambios de pool u otros eventos ambiguos. Si un
token repetido procede de varias capturas o no se conoce su origen, mantiene la exclusión del
periodo. Los informes v1 se conservan; las reevaluaciones v2 se guardan por separado.

El ranking de wallets se actualiza cada hora en `data/operations/research-status.json`, con
los motivos exactos de no elegibilidad. Completar software no implica completar el historial
ni demostrar rentabilidad: sólo se puede congelar una cohorte cuando haya wallets elegibles.
La metadata usa ahora un máximo configurado de una petición por segundo y una pausa compartida
al recibir 429, respetando `Retry-After`. El estado sigue siendo UNKNOWN si no se pudo resolver.

Una evaluación fallida conserva su hora pendiente y se reintenta; una base de noticias
ausente no se interpreta como cero noticias. Los informes manuales usan un nombre distinto
y no adelantan el calendario automático:

```powershell
# Fechas expresadas en segundos Unix; usar siempre un periodo pasado:
.\.venv\Scripts\python.exe -m memecoin.operations.review evaluate --start 1790955834 --end 1790957000
```

## 1. Comprobar si está funcionando

```powershell
Set-Location 'C:\Users\Luis\Documents\1_Sistema_memecoin'

# Ver procesos por su comando; un PID guardado puede pertenecer a otro proceso tras reiniciar.
Get-CimInstance Win32_Process |
  Where-Object { $_.Name -like 'python*' -and
    ($_.CommandLine -like '*memecoin.runner_live*' -or
     $_.CommandLine -like '*memecoin.wallets.runner*') } |
  Select-Object ProcessId, ParentProcessId, Name

# Si usas Docker, comprobar también los contenedores antes de iniciar procesos locales.
docker ps --format '{{.Names}}'
```

Un error de conexión de Docker indica que su motor no está disponible. La ejecución local
funciona sin Docker. En Windows, un mismo lanzamiento de Python puede mostrar un proceso
padre y un hijo: eso por sí solo no implica dos recolectores.

Para los procesos iniciados en segundo plano el 15 de septiembre, las rutas de sus registros
están en un archivo local. Estos comandos solo consultan archivos:

```powershell
$researchRuntime = Get-Content data/research-runtime.json -Raw | ConvertFrom-Json
Get-Content -LiteralPath $researchRuntime.wallets_log -Tail 1
Get-Content -LiteralPath $researchRuntime.listener_log -Tail 10
Get-ChildItem data/raw -Filter '*.jsonl' |
  Sort-Object Name -Descending | Select-Object -First 3 Name, Length, LastWriteTime
```

El registro de wallets se actualiza al terminar cada ciclo: el intervalo es de 15 minutos
más el tiempo de trabajo. `completed` cuenta las transacciones del ciclo; `transactions.complete`
es el total guardado y `pending` es el atraso conocido. Los archivos de precios se escriben
con búfer, así que su tamaño no cambia con cada evento. Un proceso existente no basta:
comprobar que aparecen eventos o ciclos recientes y que siguen entrando datos.

## 2. Reanudar después de apagar o reiniciar

Solo si no hay otra instancia local ni un contenedor equivalente activo, abrir dos terminales
PowerShell en la carpeta del proyecto. En la primera:

```powershell
.\.venv\Scripts\python.exe -m memecoin.runner_live --env-file .env
```

En la segunda:

```powershell
.\.venv\Scripts\python.exe -m memecoin.wallets.runner --env-file .env watch
```

Mantener ambas terminales abiertas y la computadora despierta. Para detener las instancias
ejecutadas en esas terminales, usar Ctrl+C. El historial y las cuotas se conservan en SQLite.
No volver a ejecutar `discover` en cada inicio: las 10 candidatas ya están registradas.
Esta alternativa manual no tiene supervisor de reinicios. Preferir la modalidad supervisada.

## 3. Revisar el progreso cada día

```powershell
$researchStatus = .\.venv\Scripts\python.exe -m memecoin.wallets.runner status |
  ConvertFrom-Json
$researchStatus | Select-Object wallets, transactions, actions | ConvertTo-Json -Depth 4

$researchRanking = .\.venv\Scripts\python.exe -m memecoin.wallets.runner rank |
  ConvertFrom-Json
$researchRanking.ranking | Select-Object wallet, eligible, reasons
```

- `history_scan_incomplete` o `missing_transactions`: todavía falta historial.
- `training_not_fully_scanned`: el corte solicitado no está cubierto por el escaneo.
- `ambiguous_inventory_or_history`: hay movimientos que no permiten reconstruir el coste
  con suficiente claridad; descargar más datos no garantiza resolverlos.
- `holding_too_short_or_unknown`: la duración de las operaciones no supera el criterio.
- `net_result_not_robust`: el resultado no supera la evaluación conservadora.

Un valor positivo de beneficio parcial no aprueba una wallet. La condición para seleccionarla
es `eligible: true`. No bajar los criterios solo para obtener candidatos aprobados.

## 4. Responder a problemas

- **Sin procesos o sin ciclos nuevos:** comprobar el estado y reanudar el componente detenido.
  Si el proceso sigue vivo pero no avanza, revisar su registro antes de crear otra instancia.
- **`budget_limit`:** respetar la cuota y esperar a su renovación. No aumentar límites para
  forzar la descarga. El libro local no incluye consumo de otras aplicaciones: contrastarlo
  con el panel del proveedor.
- **Errores de red repetidos:** comprobar conexión y acceso al RPC. No compartir `.env` ni
  pegar registros sin revisar si contienen credenciales.
- **Pendientes que aumentan:** la captura prioriza descargar la cola cuando alcanza dos lotes.
  El historial de wallets activas puede requerir varios días; el sistema no garantiza señales
  inmediatas mientras recupera ese atraso.
- **Interrupción de la captura:** el historial de wallets se reanuda, pero los lanzamientos y
  precios perdidos durante la interrupción no se recuperan con este procedimiento. Excluir
  ese hueco al elegir un periodo de evaluación.

## 5. Avanzar a la comparación

Cuando existan wallets aprobadas, congelar una cohorte con un corte pasado cubierto por los
datos, siguiendo [la guía técnica](wallets.md#selección-antes-de-evaluar). Después recoger un
periodo nuevo y ejecutar la comparación de filtros, wallets y combinación. Nunca usar los
resultados del periodo de prueba para decidir qué wallets incluir en esa misma prueba.

El 15 de septiembre se comprobó que ninguna candidata estaba aprobada, por lo que corresponde
continuar la captura y resolver la cobertura antes de congelar una cohorte. No se ha iniciado
ninguna compra ni asignado dinero real.
