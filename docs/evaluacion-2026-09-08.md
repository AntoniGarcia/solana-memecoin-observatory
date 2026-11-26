# Evaluación del sistema — 8 de septiembre de 2026

La base es adecuada para un laboratorio gratuito de observación y validación. Todavía no hay evidencia suficiente para considerarlo un sistema de trading listo para dinero real. La inversión prioritaria es mejorar continuidad, integridad de datos y simulación de ejecución. Añadir modelos más complejos no resuelve esas limitaciones.

## Alcance y verificación

Revisión de código, configuración versionada, opciones no secretas del `.env`, datos JSONL, pruebas y documentación actual de proveedores. No se cambió la configuración ni se arrancó el listener. El cambio preexistente en `config/default.toml` se conservó. No se consultó el saldo real de créditos del proveedor ni se ejecutaron operaciones.

- `pytest`: **147 pruebas aprobadas**, 8.19 segundos.
- Replay histórico: **88,774 eventos de lanzamiento/migración idénticos**, cero discrepancias. Los otros 524,135 eventos quedan fuera de esa comprobación; no valida el screening, las cotizaciones ni un backtest completo.
- Archivos locales: del **21 al 29 de agosto de 2026 UTC**; último evento: 29 de agosto, 15:22:25 UTC. No encontré captura local posterior.
- Docker no respondió: no estaba disponible la tubería de su motor. Esto no descarta que exista otra ejecución fuera de este despliegue.
- Datos: **86,393 filas de lanzamiento**, **86,184 mints distintos**, **209 filas repetidas por mint**, 2,381 eventos de migración y 431,900 observaciones de precio. Cero líneas JSON ilegibles.
- El análisis existente marca **ocho huecos mayores de 30 segundos**: cuatro reconexiones y cuatro cortes entre sesiones; su criterio operativo falla. Sus estimaciones de horas observadas usan el intervalo entre primer y último evento de cada sesión, y pueden contar tiempo sin recepción efectiva.
- Hay 75,220 filas del checkpoint de un minuto y 7,457 de 24 horas. Son conteos de filas, no porcentajes de cobertura de cohortes elegibles; hace falta calcular el denominador correcto.
- **Ninguna de las 431,900 filas de precio conserva un slot RPC.**
- Screening: 5,861 filas; 4,690 con consulta satisfactoria; 3,096 UNKNOWN, 2,760 FAIL y cinco PASS. Mezclan sesiones/configuraciones y no representan una tasa validada de seguridad o rentabilidad.

## Lo que conservaría

Python asíncrono, una conexión WebSocket, separación de ingesta y consultas lentas, datos crudos append-only, Parquet/DuckDB, consultas por lotes, muestreo determinista, registro de desconocidos y reglas tratadas como hipótesis. La suite de pruebas y el replay aportan una base real de mantenimiento.

El `.env` revisado activa screening al **5%**, tracking y ticks de **30 segundos**. Es una configuración razonable como punto de partida económico. Los valores del TOML por sí solos no describen ese despliegue. El runner local no carga `.env` automáticamente; Docker Compose sí lo incorpora. Conviene imprimir una configuración efectiva saneada al arrancar y documentar ambos caminos.

## Prioridad inmediata: funcionamiento e integridad

### 1. Persistir créditos y seguimientos

`src/memecoin/rpc/credits.py:64` inicializa el gasto en cero en cada proceso. Reiniciar borra el límite acumulado y puede consumir la cuota mensual antes de lo previsto. La reserva se descuenta globalmente: actualmente el tracking tampoco puede utilizarla cuando se alcanza el corte.

`src/memecoin/tracking/tracker.py:62` guarda todos los checkpoints pendientes en memoria. Un reinicio pierde los vencimientos de seis y 24 horas. En fallos de lote se incrementa un contador pero no se emite una fila de ausencia por token/checkpoint.

**Mejora gratuita:** SQLite para el libro de créditos y la agenda pendiente, con operaciones atómicas, recuperación al iniciar y presupuesto separado para terminar seguimientos abiertos. Conservar vencimiento UTC, instante de observación y motivo de ausencia. Si un checkpoint venció durante una caída, marcarlo como perdido o tardío: consultar ahora no reconstruye el precio de entonces. Ajustar el periodo contable al ciclo real del proveedor.

**Aceptación:** un reinicio mantiene gasto y pendientes; no duplica lecturas completadas; los huecos son consultables por token.

### 2. Detectar si el sistema trabaja, además de si sigue vivo

`src/memecoin/runner_live.py:299` espera una señal de parada sin supervisar la terminación de las tareas esenciales. `src/memecoin/health.py:87` sigue haciendo ping aunque la ingesta o el procesamiento dejen de progresar. El escritor registra errores de disco, pero no los refleja en un estado de salud ni en el contador de descartes de cola.

**Mejora gratuita:** supervisar tareas con propagación de errores, usar contadores de progreso y antigüedad del último evento/escritura, medir espacio libre, propagar errores de escritura y activar el monitor externo ya previsto. En los campos reconocidos del `.env` revisado no aparecieron opciones de healthchecks o Telegram; podrían venir de otro entorno, por lo que su activación no está demostrada.

En una computadora propia, habilitar arranque supervisado, evitar suspensión durante la captura y registrar cada interrupción. Docker `restart` ayuda mientras el motor está activo; no mantiene una PC encendida.

**Aceptación:** fallos simulados de tarea y disco generan estado degradado; un apagado completo se detecta externamente. Medir tanto disponibilidad como minutos realmente observables.

### 3. Proteger la descarga de metadata

`src/memecoin/ingest/metadata_fetcher.py` acepta URLs HTTP/HTTPS del token y sigue redirecciones sin limitar destinos. Esto permite peticiones hacia direcciones locales o privadas. Además, `resp.content[:max_bytes]` recorta después de descargar el contenido entero, de modo que no limita realmente el uso de memoria.

**Mejora gratuita:** preferir gateways permitidos; bloquear destinos privados, loopback y link-local en la resolución y en cada redirección; descargar en streaming con límite real de bytes descomprimidos y tiempo total. Añadir pruebas de redirección y respuestas sobredimensionadas. Son problemas concretos del camino actual de captura.

### 4. Hacer explícita la validez del precio y la concentración

El cliente RPC descarta `context.slot`; el tracker solo conserva la hora de recepción. Guardar slot, commitment y versión del decodificador permite distinguir observación reciente de respuesta atrasada. La concentración se arma con varias llamadas sucesivas: no asumir que todas describen exactamente el mismo instante.

La concentración usa los 20 mayores token accounts. Agruparlos por owner no garantiza recuperar el top de propietarios de todo el token; faltan cuentas fuera de ese conjunto. Además, cuentas sin owner resuelto se omiten del numerador. Registrar cobertura y usar UNKNOWN ante información insuficiente, evitando presentar una cota parcial como concentración exacta. Una dirección tampoco equivale necesariamente a una persona.

El parser de curvas no comprueba el owner del programa y supone reservas denominadas en SOL y seis decimales. Validar programa, unidad de cotización, mint y versión soportada. La documentación actual de Pump contempla pares SOL y USDC; no asumir que todos los payloads recibidos siguen el mismo caso. [Tarifas y pares oficiales de Pump](https://pump.fun/docs/fees).

## Prioridad siguiente: demostrar una estrategia sin dinero

### 5. Corregir los análisis antes de optimizar reglas

El script actual encuentra un lift de Telegram de **3.67**, con intervalo nominal 95% **[3.02, 4.461]**, sobre graduaciones. Es un resultado exploratorio del script, no una estimación validada de rendimiento económico.

`scripts/analyze_sprint1.py:250` exige antigüedad respecto al final global del dataset, no observación continua por token. La consulta de migraciones tampoco limita el resultado a un mismo horizonte desde cada lanzamiento. Además cuenta filas de lanzamiento repetidas y permite usar metadata resuelta después del momento en que habría que decidir. Los cortes dejan graduaciones sin observar. El intervalo nominal no corrige estos problemas.

**Mejora gratuita:** deduplicar la vista analítica por mint/firma conservando el crudo; comparar horizontes iguales y cohortes con cobertura conocida; conservar `available_at` para cada dato; separar datos desconocidos de resultados negativos; reservar fechas futuras para validación. Comparar una regla sencilla con un control aleatorio de igual exposición y presupuesto, registrar todas las variantes y evaluar resultados por bloques temporales. No reproducir la cifra de un paper no prueba por sí solo un bug: puede cambiar la población o el régimen de mercado.

### 6. Completar el simulador de compra y venta

Existe `quote_buy`, pero no un motor completo de posiciones, ventas, cartera y resultados netos. Su comisión por defecto es **100 bps (1%)**, frente al **1.25% total** publicado para la bonding curve. No basta con cambiar ese número: las tarifas efectivas deben consultarse/versionarse y reproducir el contrato. [Pump: tarifas oficiales](https://pump.fun/docs/fees).

También falta continuar el precio en PumpSwap después de graduación. Hay filas con `curve_complete=True` que se etiquetan como precio válido de la curva; no deben confundirse con cotizaciones ejecutables posteriores a migración. `quote_buy` tampoco excluye explícitamente una curva completa.

**Añadir:** cotización de venta, inventario y saldo simulado, redondeos del protocolo, liquidez disponible, entrada posterior a la señal, comisiones de ambos lados, costes de red y ejecución aplicables, operaciones fallidas y transición de mercado. Comparar las cotizaciones con casos de referencia del protocolo.

Los checkpoints a 1, 5, 15 minutos y posteriores sirven para resultados a esos horizontes. No permiten reconstruir qué stop o take profit se tocó primero entre muestras. Para seguir gratis, empezar por decisiones a horizontes compatibles con esos datos; observar más frecuentemente una muestra pequeña si se necesita evaluar salidas rápidas. No interpolar una ejecución favorable ni llamar slippage real a una simulación.

### 7. Reproducibilidad y mantenimiento

Añadir un lockfile auditado, versiones reproducibles de imagen y dependencias, identificador de commit/configuración en cada sesión y pruebas offline de reinicios, cuotas, escritura y migración. Guardar una copia en otro disco disponible y comprobar una restauración. La compactación local solo tiene un Parquet del 21 de agosto: automatizarla y medir su memoria al procesar días grandes.

Validar tipos y rangos de configuración al inicio. Por ejemplo, `_coerce` convierte overrides de tuplas en cadenas, pero `TrackingConfig.checkpoints()` compara sus elementos con números: un override de checkpoints por entorno puede fallar. Usar una lista de campos permitidos para registrar configuración y ocultar tokens y parámetros secretos de URLs.

## Viabilidad con recursos gratuitos

PumpPortal mantiene gratuitos los eventos de creación y migración; los feeds de trades cuestan **0.01 SOL por 10,000 eventos**. Mantener una sola conexión y no basar el MVP gratuito en un feed de operaciones ilimitado. [PumpPortal: datos en tiempo real](https://pumpportal.fun/data-api/real-time/).

Helius publica **1 millón de créditos/mes y 10 solicitudes/segundo** para Free. Las llamadas RPC estándar usadas aquí cuestan un crédito, con excepciones documentadas para otros métodos. La restricción mensual importa aunque se respete el límite por segundo. [Planes de Helius](https://www.helius.dev/pricing), [contabilidad de créditos](https://www.helius.dev/docs/billing/credits).

Escenario de planificación, no factura ni proyección garantizada:

- 56,400 lanzamientos/día como referencia de la mediana horaria del script; la captura discontinua limita su representatividad.
- 30 días, screening de tres consultas por token y muestra del 5%: **253,800 créditos**.
- Siete checkpoints de todos los tokens, suponiendo 75 curvas de media por lote: **157,920 créditos**.
- Total **411,720**; con margen operativo del 20%: **494,064 créditos/mes**.

Por tanto, el 5% actual puede caber holgadamente si el tamaño real de lote y el consumo medido acompañan. Mantendría ese porcentaje inicialmente, un objetivo de gasto ordinario inferior a 700,000–800,000 créditos y el resto para incidencias y completar observaciones. No subiría cobertura sin presupuesto persistente y varios días de medición. Con los mismos supuestos, analizar el 100% supera cinco millones antes del margen.

Python, SQLite, JSONL, Parquet y DuckDB cubren esta etapa sin nuevas licencias. Usar hardware ya disponible evita alquilar servidor, aunque electricidad, conexión y continuidad no son gratuitas en sentido estricto.

## Orden de trabajo y momento para invertir

1. **Fiabilidad:** persistencia, supervisión, protección de metadata y arranque reproducible. Después, obtener una semana completa de cobertura instrumentada; no declarar aprobada la continuidad mirando solo la reconexión.
2. **Calidad de datos:** deduplicación, slots, cohortes, ausencias y métricas de cobertura a 24 horas. Revisar el valor de las reglas con esos datos.
3. **Simulación:** una estrategia sencilla, un control y resultados netos en fechas no usadas para ajustar. Incluir escenarios adversos de liquidez/ejecución y comprobar que la conclusión no depende de unas pocas operaciones.

El primer presupuesto debe atacar un límite medido: continuidad y respaldo si la PC causa cortes; datos de mayor frecuencia o cuota RPC si la observación impide validar la estrategia. Una pequeña inversión de investigación puede justificarse para resolver esa incertidumbre, sin confundirla con autorización para operar.

El capital de trading requiere después resultados netos fuera de muestra suficientemente precisos, riesgo de cartera definido, custodia aislada, límites de pérdida y apagado de emergencia probados. Ni 2,000 operaciones ni ocho semanas garantizan por sí solas una ventaja. El tamaño de muestra depende de variabilidad, dependencia entre operaciones y número de estrategias probadas. No priorizaría LSTM, múltiples agentes LLM, n8n o reescritura en Rust mientras las limitaciones observadas sean de datos y operación.
