# Sistema de trading de memecoins en Solana — Arquitectura definitiva

**Autor del plan:** evaluación técnica encargada por Luis Antonio Serrano García
**Fecha:** 20 de agosto de 2026
**Estado:** diseño validado contra fuentes primarias — listo para empezar a codificar

> **Nota de método.** Todo dato numérico de este documento procede de fuentes verificadas en agosto de 2026 (documentación de proveedores, API de GitHub, papers de arXiv, mediciones directas). Lo que no pude verificar está marcado `[NO VERIFICADO]`. Lo que procede de simulación paramétrica y no de datos on-chain está marcado `[SIMULADO]`. Las fuentes completas están al final.

---

## 0. Corrección de mi propio informe anterior

Antes de nada, tres cifras que di mal en la evaluación crítica y que la investigación desmiente. Corregirlas cambia el modelo económico:

| Lo que dije | Lo verificado | Consecuencia |
|:---|:---|:---|
| "Coste de ida y vuelta 8-15%" | **2,5% ida y vuelta** en bonding curve (1,25% por lado); **0,60%** en PumpSwap maduro. Fees de red ≈ $0,002-0,20 por operación, irrelevantes | El edge bruto necesario baja de ~10% a **~3% + slippage**. El proyecto es menos inviable de lo que dije por el lado de comisiones |
| "$250-600/mes de infraestructura" | **~$13/mes** para el MVP completo, usando tiers gratuitos reales (PumpPortal, Helius free, RugCheck) + un VPS de €10,49 | Tu presupuesto de <$30/mes **es alcanzable**. El salto de precio solo llega si necesitas gRPC ($99-499/mes) |
| "El slippage no es el problema principal" | **Es EL problema principal.** El edge de cualquier estrategia de trailing stop muere entre 30% y 40% de slippage de salida `[SIMULADO]` | Medir tu slippage real de salida es más importante que optimizar cualquier parámetro del modelo |

Y una cifra que **subestimé**: el problema de validación estadística es peor de lo que dije. Con la distribución de retornos de memecoins, **10.000 operaciones pueden no bastar** para determinar el signo de tu edge. Detalle en §8.

---

## 1. Veredicto ejecutivo

### 1.1 La reorientación central

Tu diseño original apostaba el edge a tres cosas: **copy-trading de smart money**, **un modelo LSTM** y **un comité de agentes LLM**. La evidencia dice que las tres son las apuestas más débiles del sistema, y que el edge realmente demostrado está en un sitio mucho más aburrido: **filtros de reglas duras + disciplina de salida**.

El dato que lo decide: SolRugDetector, un sistema de **reglas heurísticas sin ML**, obtiene **precisión 100%, recall 93,16%, F1 96,46%** detectando rug pulls sobre 100.063 tokens — y **bate a todas las herramientas comerciales**, incluidas RugCheck (F1 84,62%) y Solsniffer (F1 79,72%). Mientras tanto, el mejor modelo de ML publicado sobre este problema (MELT, 122 features, 41.470 lanzamientos) alcanza **AUPRC 0,57**, y la diferencia entre una red neuronal y una regresión logística es de **~4 puntos de AUPRC**. La ganancia viene de las *features*, no del modelo.

**Traducción:** unas reglas bien escritas te dan el 95% del beneficio del filtro de seguridad. El ML sofisticado te da el 5% restante, a cambio de toda la complejidad.

### 1.2 Herramientas: qué se queda, qué cambia de rol, qué se elimina

| Herramienta | Veredicto | Justificación (con evidencia) |
|:---|:---|:---|
| **n8n** | ⚠️ **Fuera del camino crítico. Opcional y no recomendado en el resto** | Ver §1.3 — evaluación completa y neutral |
| **Comité de 5 agentes LLM** | ❌ **Eliminado** | Latencia de segundos en un presupuesto de <300 ms. Y no aportan: reciben 4 números y devuelven una función no lineal de ellos, que una regresión logística calcula en **1,9 µs** |
| **LSTM (TensorFlow)** | ❌ **Eliminado** | `Keras.predict()` = **67,9 ms** por inferencia; `sklearn.RandomForest` = **33,8 ms**; XGBoost exportado a **ONNX = 27,9 µs**. Es un factor **2.433×**. Además, `import tensorflow` tarda **4,56 s**. Y en MELT el ensemble MLP+LSTM solo ganó **+0,01 AUPRC** sobre el MLP solo |
| **Copy-trading de smart money** | ⚠️ **Degradado a hipótesis a medir, no a pilar** | Marino et al. (655.770 tokens) midieron directamente el efecto de la presencia de traders históricamente rentables: **"modesto y no monotónico"** — entran y **salen rápido**, así que su compra no predice supervivencia. Sigue siendo interesante, pero es una hipótesis del sprint 4, no un cimiento |
| **Sentimiento de X/Twitter con LLM en vivo** | ❌ **Eliminado de v1** | Trivialmente manipulable y caro. **Sustituido por algo mejor y gratis:** la presencia de **Telegram** en los metadatos del token tiene un Hazard Ratio de **5,40** (IC 4,73-6,17) sobre 832.941 lanzamientos — **8,94× más probabilidad de graduación**. Eso se lee del metadata JSON. Cero coste, cero latencia, evidencia mucho más sólida que un análisis de sentimiento |
| **Jupiter Ultra** | ❌ **Eliminado** | Cobra **50 bps sobre tokens de menos de 24 h** — exactamente tu caso de uso. Y está **deprecado** por el propio Jupiter |
| **TimescaleDB** | ⚠️ **Sustituido por Parquet + DuckDB** | Solo compensa si usas continuous aggregates + compresión. Tú vas a hacer escrituras append-only y lecturas por rango. Parquet+DuckDB consume **~0 MB en reposo**; TimescaleDB pide 512 MB-1 GB de `maintenance_work_mem` solo para comprimir |
| **RugCheck API** | ✅ **Se queda, gratis** | `GET /v1/tokens/{mint}/report` **sin autenticación**. Devuelve `lpLockedPct`, `topHolders` con flag **`insider`**, `insiderNetworks`, `score`. Es la mejor API gratuita del sector |
| **Jito** | ✅ **Se queda, y con DontFront** | Gratis, tip mínimo 1.000 lamports. **DontFront son 3 líneas de código y cuesta $0** — no hay razón para no activarlo |
| **PumpPortal** | ✅ **Núcleo del MVP** | `subscribeNewToken` y `subscribeMigration` son **gratis**; los feeds de trades cuestan **0,01 SOL / 10.000 eventos** (~$0,86). Latencia declarada: **<100 ms por detrás de gRPC** |
| **Helius** | ✅ **Tier gratuito, y rinde muchísimo** | 1M créditos/mes. El screening on-chain completo cuesta **4 créditos por token** → **~250.000 tokens analizados al mes, gratis** |

### 1.3 n8n: la evaluación neutral que pediste

Me pediste que no diera por sentado que hay que eliminarlo. Lo evalué con datos, y el resultado es más matizado que "sí/no":

**Para el camino crítico: NO, con evidencia dura.**

- Benchmark **del propio fabricante**: modo queue en una c5.4xlarge (16 vCPU / 32 GB) da **~1,2 s de latencia**. En modo single sobre c5.large, hasta **12 s y 1% de fallos**; con múltiples webhooks, **38% de fallos y 34 s**. No existe configuración de n8n que entre en 100-300 ms.
- Issue [#20931](https://github.com/n8n-io/n8n/issues/20931) (v1.115.2): nodos Set/Code/Merge tardan **~1 s por nodo** en producción.
- **El descalificante real** es el issue [#27571](https://github.com/n8n-io/n8n/issues/27571): n8n procesó **1 de 25 ítems y marcó el workflow como exitoso**. Cerrado como *not planned*. Un orquestador que reporta éxito tras una ejecución parcial no puede tocar nada que mueva dinero. Si eso ocurre en un flujo que cierra posiciones, cierras 1 de 25 y tu sistema cree que terminó.
- La documentación oficial **no especifica la semántica de reintentos ni de entrega** en modo queue. La pregunta directa en su foro sobre qué pasa si un worker muere a mitad de ejecución se cerró **sin respuesta** a los 7 días.

**Para procesos secundarios: funciona, pero es un mal negocio en tu contexto concreto.**

- Consumo real medido: **~860 MB en reposo**; modo queue **duplica** la RAM base; workflows complejos inflan un proceso a **2 GB+**. En un VPS de 4 GB que además corre tu bot y tu base de datos, es entre un cuarto y la mitad del presupuesto sin hacer nada.
- Issue [#28181](https://github.com/n8n-io/n8n/issues/28181) (v2.14.2, abril 2026): **OOM kill** con 11+ workflows activos; al caer, **la cola se congela** con jobs zombie.
- Todo eso para sustituir a un `systemd timer`, que consume **0 MB** y son dos ficheros de texto.
- n8n Cloud queda descartado por aritmética: cualquier bucle por minuto son 43.200 ejecuciones/mes → necesitarías el plan **Business a €667/mes**.

**Dónde sí tendría sentido:** si en el futuro quieres pegar el bot con 5 SaaS distintos (Notion, Google Sheets, Discord, un CRM), sus 400+ integraciones te ahorran código real. Ese día, móntalo en un VPS aparte de 8 GB, nunca en el mismo proceso ni en la misma máquina que la wallet.

**Licencia:** la Sustainable Use License permite uso interno de tu propio negocio sin problema. Solo mordería si vendieras el bot como servicio construido sobre n8n.

### 1.4 Sim y OpenClaw

Los dos existen. Ninguno sirve aquí.

- **Sim** ([simstudioai/sim](https://github.com/simstudioai/sim), 29,4k ★, Apache 2.0) es un constructor visual de **workflows de agentes LLM**, y su propio README pide **12 GB+ de RAM** para self-hosting — más que tu VPS entero. Categoría equivocada: nada de lo que necesitas (reentrenar, ETL, reportes) es un problema de LLM.
- **OpenClaw** ([openclaw/openclaw](https://github.com/openclaw/openclaw), MIT) hay que descartarlo con urgencia. **CVE-2026-25253: CVSS 8,8, RCE no autenticado de un clic** vía exfiltración de token por WebSocket. Su ecosistema de skills tenía un **26% con vulnerabilidades**, y se reportan **138 CVEs en 2026**. Es un agente autónomo con acceso a shell. Ponerlo en la misma máquina que tu clave privada es regalar los fondos. Además hay dominios de typosquatting (`openclawlab.com`, `openclaw.im`, `openclaws.io`) — el repo canónico es el de arriba.

### 1.5 Lo que sí es viable, en una frase

**Un solo proceso Python asíncrono que escucha lanzamientos gratis por WebSocket, los filtra con reglas duras verificadas contra la cadena, registra absolutamente todo lo que ve (opere o no), y solo después de miles de operaciones simuladas decide si tiene edge.** Cuesta ~$11/mes y se puede empezar el lunes.

---

## 2. Arquitectura revisada

### 2.1 El principio que lo gobierna todo

Dos planos con **presupuestos de latencia separados**, que nunca se bloquean mutuamente. El plano lento **precalcula** estado que el plano rápido consulta en memoria; el plano rápido **nunca** espera a nada del plano lento.

```
╔══════════════════════════════════════════════════════════════════════════════╗
║  PLANO RÁPIDO — presupuesto <300 ms — UN SOLO PROCESO PYTHON (asyncio)       ║
║  systemd: Restart=always, MemoryMax=1G                                       ║
╠══════════════════════════════════════════════════════════════════════════════╣
║                                                                              ║
║   PumpPortal WSS                 [opcional] gRPC Yellowstone                 ║
║   subscribeNewToken  ────┐       PublicNode / Subglow  ────┐                 ║
║   (GRATIS, <100ms)       │       (experimento sprint 4)    │                 ║
║                          ▼                                  ▼                ║
║              ┌───────────────────────────────────────────────┐               ║
║              │  COLA asyncio (maxsize acotado, drop-oldest)  │               ║
║              └───────────────────────┬───────────────────────┘               ║
║                                      ▼                                       ║
║              ┌───────────────────────────────────────────────┐               ║
║              │  FILTRO 0 — METADATA (0 ms, sin red)          │               ║
║              │  • ¿tiene Telegram? → HR 5,40, graduación 8,9×│               ║
║              │  • ¿tiene web/twitter?  • nombre/símbolo      │               ║
║              └───────────────────────┬───────────────────────┘               ║
║                                      ▼                                       ║
║              ┌───────────────────────────────────────────────┐               ║
║              │  FILTRO 1 — REGLAS DURAS ON-CHAIN (4 créditos)│               ║
║              │  getAccountInfo → mint auth NULL? freeze NULL?│               ║
║              │  getTokenLargestAccounts → top-20             │               ║
║              │  getMultipleAccounts → owners reales          │               ║
║              │  → concentración top-10 agrupada por OWNER    │               ║
║              │  → extensiones Token-2022 peligrosas          │               ║
║              │  Caché LRU en memoria. Base: SolRugDetector   │               ║
║              └───────────────────────┬───────────────────────┘               ║
║                                      ▼                                       ║
║              ┌───────────────────────────────────────────────┐               ║
║              │  ESTADO PRECALCULADO (dict en RAM, del lento) │               ║
║              │  • smart_wallets validadas out-of-sample      │               ║
║              │  • percentiles de tip de Jito                 │               ║
║              │  • parámetros del modelo del último retrain   │               ║
║              └───────────────────────┬───────────────────────┘               ║
║                                      ▼                                       ║
║              ┌───────────────────────────────────────────────┐               ║
║              │  DECISIÓN                                     │               ║
║              │  v1: regla determinista (if/and)     ~1 µs    │               ║
║              │  v2: LogReg en numpy crudo           ~2 µs    │               ║
║              │  v3: LightGBM → ONNX Runtime        ~28 µs    │               ║
║              │  NUNCA: sklearn RF (34 ms) ni LSTM (68 ms)    │               ║
║              └───────────────────────┬───────────────────────┘               ║
║                                      ▼                                       ║
║        ┌─────────────────────────────┴─────────────────────────┐             ║
║        ▼                                                        ▼            ║
║  ┌───────────────────┐                          ┌────────────────────────┐   ║
║  │ SEMANAS 1-8:      │                          │ SOLO TRAS PASAR §8:    │   ║
║  │ PAPER TRADE       │                          │ EJECUCIÓN REAL         │   ║
║  │ quote real de la  │                          │ pump-sdk → tx local    │   ║
║  │ curva vía RPC     │                          │ + DontFront (gratis)   │   ║
║  │ NO se envía nada  │                          │ → Jito block engine    │   ║
║  └─────────┬─────────┘                          └───────────┬────────────┘   ║
║            │                                                 │               ║
║            │        ┌────────────────────────────────────────┘               ║
║            ▼        ▼                                                        ║
║  ┌────────────────────────────────────────────────────────────┐              ║
║  │  GESTOR DE POSICIÓN (bucle 1 s, in-process)                │              ║
║  │  • TP parcial 50% @ 2×  (orden alcanzable, no trailing)    │              ║
║  │  • Trailing 20% sobre el pico para el resto                │              ║
║  │  • Stop duro −35%                                          │              ║
║  │  • TIMEOUT EN MINUTOS, no horas (mediana de vida de un     │              ║
║  │    rug pull: ~17 min; graduación p90: 2,80 min)            │              ║
║  └───────────────────────────┬────────────────────────────────┘              ║
╚══════════════════════════════┼═══════════════════════════════════════════════╝
                               │  escritura append-only, no bloqueante
                               ▼
              ┌────────────────────────────────────────┐
              │  REGISTRO CONTRAFACTUAL (JSONL→Parquet)│  ◄── EL ACTIVO REAL
              │  TODO candidato, se opere o no:        │
              │  scores, decisión, motivo del rechazo, │
              │  precio a 1/5/30 min, 1 h, 24 h        │
              └────────────────┬───────────────────────┘
                               │
╔══════════════════════════════┼═══════════════════════════════════════════════╗
║  PLANO LENTO — segundos a horas — PROCESOS AISLADOS                          ║
║  systemd timers, cada uno con su MemoryMax y OnFailure=telegram              ║
╠══════════════════════════════┼═══════════════════════════════════════════════╣
║                              ▼                                               ║
║   price-tracker.timer   (*/1 min) → precios de seguimiento de candidatos     ║
║   compact.timer         (03:00)   → JSONL → Parquet particionado por día     ║
║   retrain.timer         (dom 04:00, MemoryMax=2G)                            ║
║        └─ mlfinpy: triple barrera + meta-labeling                            ║
║        └─ skfolio: CombinatorialPurgedCV (purga + embargo)                   ║
║        └─ LightGBM → export ONNX → swap atómico del fichero de modelo        ║
║   wallet-audit.timer    (dom 05:00) → revalidar smart wallets OUT-OF-SAMPLE  ║
║   report.timer          (08:00)   → DuckDB sobre Parquet → Telegram          ║
║   deadman: healthchecks.io — "¿corrió el job de anoche?"                     ║
║                                                                              ║
║   [n8n NO aparece aquí. Si algún día lo quieres: VPS aparte, sin la wallet]  ║
╚══════════════════════════════════════════════════════════════════════════════╝
```

### 2.2 Justificación de cada decisión

**¿Por qué un solo proceso y no microservicios?** Cada salto HTTP entre servicios cuesta más que toda tu lógica de decisión junta. Tu presupuesto de decisión es ~20 ms sobre un slot de Solana de 400 ms; un round-trip HTTP local ya es 1-5 ms y uno remoto 50-200 ms. Un proceso `asyncio` con el estado en memoria elimina esa clase entera de coste.

**¿Por qué la cola tiene tamaño acotado y descarta lo viejo?** Porque en una avalancha de lanzamientos, procesar un token de hace 30 segundos no vale nada — la mediana de tiempo hasta graduación es **1,66 minutos**. Un token viejo en la cola es basura que retrasa a uno fresco.

**¿Por qué el filtro de metadata va antes que el on-chain?** Cuesta 0 ms y 0 créditos, y descarta la mayoría. El dato de Telegram (HR 5,40) es la señal individual más fuerte y barata que encontré en toda la literatura.

**¿Por qué agrupar holders por owner y no por token account?** `getTokenLargestAccounts` devuelve **token accounts, no propietarios**. Un mismo owner con varias ATAs aparece como entradas separadas, así que **subestimas la concentración real**. Hay que resolver los owners con `getMultipleAccounts` y agregar. Y hay que **excluir del cálculo** la cuenta de la bonding curve y los vaults de los pools, o verás falsos positivos de concentración que en realidad son liquidez.

**¿Por qué el timeout se mide en minutos?** Tres fuentes convergen: vida mediana de un rug pull **~17 minutos**; graduación mediana **1,66 min** y p90 **2,80 min**; hold time medio de memecoins en Solana en 2026 = **58 segundos**. Un timeout de 2 horas, como tenía tu diseño original, es una eternidad en este mercado.

**¿Por qué la salida es 50% @2× + trailing 20%, y no trailing puro?** El trailing puro parece dominante en simulación (EV +58%, PF 13,4) **pero asume que te llenan al precio de disparo**, lo cual es falso en un dump vertical. Con slippage de salida realista, el trailing puro cruza a EV negativo entre **30% y 40% de slippage**. El híbrido aguanta hasta **~30%** y, más importante, colapsa la kurtosis de la distribución de resultados de **56.841 a ~2.400** — y eso es lo que hace tu edge *medible*. Ver §8.2, es el argumento más importante del documento.

### 2.3 Dónde alojar: la tensión que nadie menciona

Hay un conflicto real entre dos hechos verificados:

- **Los validadores de Solana están en Europa.** 68,5% de los leader slots; **Fráncfort 25,9%**, Ámsterdam 21,0%. Latencia media desde Fráncfort **72 ms** vs **140 ms** desde la costa este de EE. UU. — **68 ms de penalización** sobre slots de 400 ms. Hetzner Falkenstein está a **~1,2 ms** del cluster de Fráncfort.
- **Pero PumpPortal tiene sus servidores en Nueva York.** Si tu detección depende de su WebSocket y alojas en Fráncfort, añades ~80 ms transatlánticos a la detección.

**Resolución:**

| Fase | Dónde | Por qué |
|:---|:---|:---|
| **Semanas 1-8 (observatorio, sin ejecutar)** | **Hetzner Ashburn** | Solo detectas y registras. Lo único que importa es minimizar el retraso de detección respecto a PumpPortal (NY). Ashburn está a ~5-8 ms |
| **Si pasas el gate de §8** | **Hetzner Falkenstein** + gRPC europeo | Ahora ejecutas, y los 68 ms hacia el leader dominan. Migras y **vuelves a medir** el retraso de detección para cuantificar lo que perdiste |

No adivines cuál es mejor: el sprint 4 mide ambos números y la decisión se toma con datos.

---

## 3. Stack tecnológico definitivo

| Capa | Elección | Alternativa descartada y por qué |
|:---|:---|:---|
| **Lenguaje (plano rápido)** | **Python 3.11 + asyncio** | Rust (`0xfnzero/sol-trade-sdk`) es objetivamente más rápido, pero el MVP no ejecuta: no necesitas microsegundos para *observar*. Si el sprint 4 dice que tu retraso de detección es el cuello de botella, migras solo el hot path a Rust en la v2 |
| **Ingesta primaria** | **PumpPortal WSS** `subscribeNewToken` | gRPC (Helius LaserStream) exige **plan Business $499/mes** para mainnet — el Developer de $49 solo da devnet. Fuera de presupuesto para el MVP |
| **Ingesta experimental** | **PublicNode gRPC (gratis)** o **Subglow ($99, con free tier a petición)** | Solo en sprint 4, para medir cuánto mejora el retraso frente a PumpPortal |
| **RPC** | **Helius Free** (1M créditos, 10 RPS) | 4 créditos por screening ⇒ 250.000 tokens/mes gratis. El Developer de $49 solo hace falta si superas 10 RPS sostenidos |
| **Seguridad del token** | **RPC directo (4 llamadas)** + **RugCheck** (gratis, sin auth) + **Jupiter Shield** (keyless) + **GoPlus** (30/min sin key) | Solsniffer (100 llamadas/mes en free) y Moralis (sin free) no aportan nada al presupuesto |
| **Precio de un token pre-graduación** | **Leer la PDA de la bonding curve por RPC** y calcular con `virtual/real reserves` | Jupiter `lite-api` está limitado a **0,5 RPS / 30 req-min** keyless. Calcularlo tú es exacto, gratis e instantáneo |
| **Precio post-graduación** | **Jupiter `lite-api` quote** (keyless) + DexScreener batch (30 addresses/llamada) | — |
| **Ejecución (cuando toque)** | **`@pump-fun/pump-sdk` / `pump-rust-client` directo a la curva** | Jupiter Ultra: **+50 bps en tokens <24 h** y deprecado. PumpPortal Local: +0,5%. PumpPortal Lightning: +1%. El SDK directo paga solo el 1,25% del protocolo y construye la tx **sin round-trip HTTP** |
| **Landing de transacciones** | **Jito block engine + DontFront** | Gratis, tip mínimo 1.000 lamports. Nozomi y bloXroute exigen tip mínimo de 0,001 SOL — **1.000× más caro** de entrada |
| **Almacenamiento caliente** | **SQLite en modo WAL** (estado, posiciones, log de operaciones) | Postgres solo si varios procesos escriben; no es tu caso |
| **Almacenamiento frío / analítica** | **Parquet particionado por día + DuckDB bajo demanda** | TimescaleDB pide 512 MB-1 GB de `maintenance_work_mem` para comprimir; QuestDB pide **8 GB mínimo según su propia documentación**. Parquet+DuckDB consume **0 MB en reposo** |
| **Modelo (cuando llegue)** | **LightGBM entrenado offline → exportado a ONNX → ONNX Runtime** | 22,7 µs vs 81 µs nativo vs 33.845 µs de sklearn RF vs 67.901 µs de Keras. ONNX es la mayor palanca gratuita disponible |
| **Fallback del modelo** | **Regresión logística como `x@w` + sigmoid en numpy crudo** — 1,9 µs | La misma regresión vía `sklearn.predict_proba` cuesta **85 µs**: 45× de overhead puro de validación |
| **Etiquetado** | **mlfinpy** (triple barrera + meta-labeling), MIT, verificado funcionando | `mlfinlab` ya no es libre: **£100 + IVA / mes / usuario** |
| **Validación** | **skfolio `CombinatorialPurgedCV`**, BSD-3, verificado funcionando | El `CombinatorialPurgedKFold` de mlfinpy está **roto** con índices datetime en pandas moderno. `timeseriescv` no compila en Python 3.11 |
| **Orquestación de tareas lentas** | **systemd timers + APScheduler in-process** | Ver §1.3. Coste de RAM ≈ 0. `Persistent=true` recupera ejecuciones perdidas; `OnFailure=` avisa por Telegram; `MemoryMax=` impide que el reentrenamiento tumbe al bot |
| **Si algún día quieres UI de orquestación** | **Cronicle (~51 MB)** o **Windmill (~287 MB)** | Airflow (1,85 GB en despliegue real), Dagster y Temporal (~832 MB + 7 servicios) son desproporcionados para 5 jobs |
| **VPS** | **Hetzner CAX21** (4 vCPU ARM / 8 GB) — €10,49/mes | Oracle Always Free se **recortó a la mitad** (2 OCPU/12 GB) en junio 2026 y **reclama instancias inactivas** si CPU, red y RAM están bajo el 20% durante 7 días — que es exactamente el perfil de un bot que escucha y espera |
| **Monitorización** | **journald + healthchecks.io + Uptime Kuma** | Gratis. El dead-man's switch detecta el fallo silencioso, que es el peligroso |

⚠️ **Conflicto de dependencias verificado:** `mlfinpy` requiere `numpy<2` (por numba) y TensorFlow moderno empuja `numpy>=2`. Como TensorFlow ya está fuera del plan, no te afectará — pero mantén el entorno de entrenamiento separado del de ejecución de todos modos.

---

## 4. Plan de implementación — 8 semanas, sin capital en riesgo

**Regla que no se rompe:** hasta la semana 8 no hay una sola transacción firmada. La wallet ni siquiera existe todavía.

### Sprint 0 — Días 1-2: fundamentos y seguridad

- [ ] VPS Hetzner CAX21 en **Ashburn**. Usuario sin root, SSH por clave, `ufw` cerrado salvo SSH.
- [ ] Repo git, `pyproject.toml`, `ruff` + `pytest`.
- [ ] **Lee §5.3 antes de clonar nada.** Este nicho de GitHub está fuertemente contaminado con malware.
- [ ] `systemd` unit base con `Restart=always`, `MemoryMax=1G`, logging a journald.
- [ ] Bot de Telegram para alertas + healthchecks.io.

**Entregable:** un `hello world` que escribe en journald y avisa por Telegram si muere.

### Sprint 1 — Semana 1: el oído

- [ ] Cliente WebSocket de PumpPortal (`subscribeNewToken` + `subscribeMigration`). Reconexión con backoff exponencial. **Una sola conexión** — abrir varias te gana un ban de una hora.
- [ ] Registrar cada evento crudo en JSONL con timestamp de recepción **local en monotonic clock**.
- [ ] Filtro 0 de metadata: presencia de Telegram / X / web, longitud del nombre, símbolo.
- [ ] Compactador diario JSONL → Parquet.

**Entregable:** 7 días de lanzamientos crudos en Parquet. **Métrica de aceptación: cero huecos de reconexión >30 s.**

**Primer análisis obligatorio:** ¿qué fracción de tus lanzamientos tiene Telegram? El paper predice que ese subconjunto gradúa 8,94× más. **Verifícalo con tus datos.** Si no se reproduce, tu pipeline de datos tiene un bug — averígualo antes de seguir.

### Sprint 2 — Semana 2: el juicio

- [ ] Screening on-chain de 4 llamadas, con caché LRU:
  ```
  getAccountInfo(mint, jsonParsed)   → mintAuthority, freezeAuthority, supply, extensiones T-2022
  getTokenLargestAccounts(mint)      → top-20 token accounts
  getMultipleAccounts([top20])       → owners reales, para agrupar
  → concentración top-10 POR OWNER, excluyendo curva y vaults
  ```
- [ ] Reglas duras v1 (base: SolRugDetector, F1 96,46%):
  - `mintAuthority is None` **y** `freezeAuthority is None`
  - top-10 por owner **< 30%** del supply circulante
  - sin `permanentDelegate`, sin `transferFeeConfig`, sin `defaultAccountState=frozen`, sin `nonTransferable`
- [ ] Enriquecimiento con RugCheck (`insider` flag, `insiderNetworks`) — con caché agresiva, porque **sus rate limits no están publicados**.
- [ ] **Registrar el motivo exacto del rechazo de cada token.**

**Entregable:** tabla de rechazos por motivo. **Métrica: latencia p95 del filtro completo < 400 ms.**

### Sprint 3 — Semana 3: la memoria contrafactual

Este es el sprint que produce el activo real del proyecto.

- [ ] `price-tracker`: para **todo** candidato visto (aceptado **y rechazado**), muestrear precio a **1, 5, 15, 30 min, 1 h, 6 h, 24 h** leyendo la PDA de la bonding curve. Coste: ~7 créditos por token seguido.
- [ ] Esquema del registro contrafactual — una fila por candidato:
  ```
  mint, ts_detección, ts_creación, retraso_detección_ms,
  tiene_telegram, tiene_x, tiene_web,
  mint_auth_revocada, freeze_auth_revocada, top10_pct_por_owner,
  rugcheck_score, n_insiders, lp_locked_pct,
  decisión (COMPRAR / RECHAZAR), motivo_rechazo,
  precio_t0, precio_1m, precio_5m, ..., precio_24h,
  max_precio_alcanzado (MFE), min_precio (MAE), graduó (bool)
  ```
- [ ] Dashboard diario por Telegram: candidatos vistos, aceptados, tasa de graduación de aceptados vs rechazados.

**Entregable:** el dataset. **Métrica: >95% de candidatos con la serie de precios completa.**

### Sprint 4 — Semana 4: la medición que decide el proyecto

**Este sprint contiene el gate más importante de todo el plan.**

- [ ] Suscribir `subscribeAccountTrade` de PumpPortal (0,01 SOL / 10.000 eventos) sobre 30-50 wallets candidatas.
- [ ] **Medir el retraso real** entre el timestamp on-chain de la transacción de la wallet objetivo y el momento en que tu proceso la tiene en memoria. Distribución completa: p50, p90, p99.
- [ ] Calcular el **sobreprecio implícito**: dado ese retraso, ¿a qué precio de la curva habrías entrado frente a la wallet objetivo?
- [ ] En paralelo, probar **PublicNode gRPC gratis** y medir la misma distribución. Comparar.
- [ ] Seleccionar wallets **correctamente**: rendimiento medido en la ventana T-90→T-30 días, y **validado fuera de muestra** en T-30→hoy. Descartar las que no sobrevivan.

**GATE:** referencia publicada — a ~200 ms de retraso pagas **+40%** sobre la entrada de la ballena; a ~1 s, **+140%**.

| Retraso p50 medido | Decisión |
|:---|:---|
| **< 300 ms** | El copy-trading sigue vivo como hipótesis. Continúa |
| **300 ms - 1 s** | Marginal. Continúa **solo** si el sobreprecio implícito deja EV positivo en tu registro contrafactual |
| **> 1 s** | **Mata el módulo de copy-trading.** Redirige el esfuerzo a filtros y salidas, donde la evidencia es más fuerte |

**Entregable:** un número y una decisión escrita. No pases al sprint 5 sin haberla tomado.

### Sprint 5 — Semanas 5-6: la decisión y las salidas

- [ ] Regla determinista v1, sin ML:
  ```python
  if (reglas_duras_ok
      and top10_pct_por_owner < 0.30
      and tiene_telegram
      and (smart_score >= UMBRAL if copy_trading_sobrevivió else True)):
      → PAPER BUY
  ```
- [ ] Motor de paper trading con **coste realista y explícito**:
  - fee de compra **1,25%**
  - impacto de tu propio tamaño sobre la curva, calculado con las reservas reales
  - fee de venta **1,25%** (bonding curve) o el tier dinámico de PumpSwap si ya graduó
  - **slippage de salida modelado y, sobre todo, registrado** para poder calibrarlo después
- [ ] Gestor de posición:
  - TP parcial **50% a 2×**
  - Trailing **20% sobre el pico** para el resto
  - Stop duro **−35%**
  - **Timeout: empieza en 10 minutos** y barre 3/10/30 min sobre tus propios datos
- [ ] Sizing: **Kelly fraccionado al 25%** (el mismo criterio que definiste para tu bot de futuros), tope duro por posición, máximo de posiciones concurrentes, y **nunca más del 1% de la liquidez del pool**.

**Entregable:** log de operaciones simuladas creciendo cada día. **Métrica: >500 operaciones simuladas acumuladas.**

### Sprint 6 — Semana 7: el veredicto estadístico

- [ ] Bootstrap de 10.000 réplicas sobre el EV por operación → **intervalo de confianza al 95%**.
- [ ] Profit Factor **excluyendo la mejor operación**. Si colapsa por debajo de 1, tienes un billete de lotería, no una estrategia.
- [ ] Skewness y **kurtosis** de la distribución de resultados — determina si tu edge es siquiera medible.
- [ ] **Cuenta cuántas configuraciones has probado** y aplica el **Deflated Sharpe Ratio**. Si has barrido 200 combinaciones de parámetros, tu mejor resultado necesita ser mucho mejor para significar algo.
- [ ] Etiquetado con **triple barrera** (mlfinpy) sobre el registro contrafactual completo; primer LightGBM con **CombinatorialPurgedCV** (skfolio). Compáralo contra la regla determinista. **Si no la bate por un margen claro, quédate con la regla.**

**Entregable:** informe honesto con intervalos de confianza, no con números puntuales.

### Sprint 7 — Semana 8: endurecimiento y decisión

- [ ] Simulacro de fallo: mata el proceso a mitad de una posición abierta. ¿Se recupera el estado? ¿Avisa?
- [ ] Circuit breaker probado de verdad, no solo escrito.
- [ ] Diseño de custodia de claves (§7.1) — **aunque todavía no haya wallet**.
- [ ] Contrastar contra los criterios de §8 y **escribir la decisión**: seguir, pivotar o parar.

**Entregable:** una decisión argumentada. Las tres salidas son resultados válidos del proyecto.

---

## 5. Proyectos open-source

### 5.1 Los cuatro nombres que te dieron: ninguno sirve

Los verifiqué uno a uno contra la API de GitHub.

| Nombre | Realidad |
|:---|:---|
| `cipher-solana-bot-toolkit` | Existe: `cryptomotifs/cipher-solana-bot-toolkit`. **0 estrellas**, 2 forks. El README promociona un servicio de pago propio. Sin tracción ni revisión |
| `trading-monitor-bot` | Existe: `KubaBrzezinskiDev/trading-monitor-bot`. **0 estrellas**, sin licencia declarada. Hace justo lo que quieres, pero es un proyecto personal sin auditar |
| `moonbags` | Existe: `fciaf420/moonbags`, ~39 ★. **`license: null`** → todos los derechos reservados, **no puedes usarlo legalmente como base**. Además no ingiere pump.fun: depende de feeds de terceros. *(Ojo: `moonbags.io` es otra cosa — un launchpad cerrado de la red SUI)* |
| `solana-trading-bot` | **No es un proyecto, son 662 repos.** El más estrellado, `warp-id/solana-trading-bot` (2.325 ★), lleva **sin tocarse desde agosto de 2024** e issues deshabilitados. Es un sniper de Raydium pre-migración, obsoleto |

Dos de los cuatro tienen 0 estrellas y uno no tiene licencia libre. Esa lista tiene toda la pinta de haber sido generada rellenando huecos con nombres plausibles. Vale la pena saberlo: **es exactamente el fallo que este documento existe para evitar.**

### 5.2 La base real

| Repo | Lenguaje | ★ | Licencia | Último push | Para qué |
|:---|:---|:---|:---|:---|:---|
| **[chainstacklabs/pumpfun-bonkfun-bot](https://github.com/chainstacklabs/pumpfun-bonkfun-bot)** ⭐ | Python | 970 | Apache-2.0 | 2026-08-04 | **Tu base principal.** 4 listeners intercambiables (Geyser, logsSubscribe, blockSubscribe, **PumpPortal**) + compra/venta on-chain sin APIs de terceros. Scripts didácticos pieza por pieza. *(Nota: se llamaba `pump-fun-bot`; la URL vieja redirige)* |
| **[michaelhly/solana-py](https://github.com/michaelhly/solana-py)** | Python | 1.439 | MIT | 2026-08-01 | RPC sync/async + WebSocket + SPL Token |
| **[kevinheavey/solders](https://github.com/kevinheavey/solders)** | Rust→Py | 445 | Apache-2.0 | 2026-08-13 | Núcleo Rust para Python: firma, serialización, tipos RPC. Incluye `litesvm` para tests rápidos |
| **[helius-labs/helius-sdk](https://github.com/helius-labs/helius-sdk)** | TS | 287 | MIT | 2026-08-20 | RPC mejorado, DAS API |
| **[pump-fun/pump-public-docs](https://github.com/pump-fun/pump-public-docs)** | — | — | — | activo | **Documentación oficial on-chain**: IDLs, mecánica de la curva, `buy_v2`/`sell_v2`, programa de fees. Lo único oficial que existe |
| **[jito-labs/jito-py-rpc](https://github.com/jito-labs/jito-py-rpc)** | Python | 73 | Apache-2.0 | 2025-06-03 | Bundles y tips en Python. En mantenimiento, pero la API es estable |

**Si el sprint 4 dice que necesitas latencia de verdad (v2, en Rust):**

| Repo | ★ | Licencia | Para qué |
|:---|:---|:---|:---|
| [0xfnzero/sol-trade-sdk](https://github.com/0xfnzero/sol-trade-sdk) | 333 | MIT | Ejecución de baja latencia en PumpFun/PumpSwap/Raydium/Meteora, envío concurrente por Jito/Temporal/BlockRazor |
| [0xfnzero/solana-streamer](https://github.com/0xfnzero/solana-streamer) | 177 | MIT | Streaming de eventos DEX por Yellowstone gRPC + Jito ShredStream |
| [rpcpool/yellowstone-grpc](https://github.com/rpcpool/yellowstone-grpc) | 988 | **AGPL-3.0** ⚠️ | El plugin Geyser estándar de facto |

⚠️ **Licencias:** `yellowstone-grpc` y `piotrostr/listen` son **AGPL-3.0** — si algún día das acceso por red a un servicio derivado, estás obligado a publicar tu código. Los clientes de `jup-ag` **no declaran licencia**, lo que técnicamente significa "todos los derechos reservados".

**Lo que tienes que escribir tú:** **no existe ningún filtro anti-rug open source decente y mantenido.** RugCheck es de código cerrado (su organización de GitHub solo tiene un repo de marketing). `degenfrends/solana-rugchecker` lleva muerto desde junio de 2024. Tus reglas duras son código propio — y, según SolRugDetector, código propio bien hecho bate a las herramientas comerciales.

### 5.3 ⚠️ Seguridad: lee esto antes de clonar nada

**Esto no es un aviso genérico.** El nicho "Solana trading bot" en GitHub está entre los más contaminados que existen, con campañas confirmadas por SlowMist, Socket, JFrog, ReversingLabs y Kaspersky. El estudio de Carnegie Mellon sobre estrellas falsas (**~6 millones en 18.617 repos**) encontró que **~30% de los repos con campañas de estrellas falsas contenían spam, phishing o malware**, y que el **83,90% vivió menos de 10 días**.

**Casos documentados que deberías conocer:**

- **`zldp2002/solana-pumpfun-bot`** (jul-2025): el `package-lock.json` redirigía la dependencia `crypto-layout-utils` a un tarball alojado en GitHub Releases de otra cuenta, **saltándose el registro npm**. Escaneaba el disco y subía wallets a `githubshadow.xyz`. Estrellas y forks inflados con una red de cuentas del atacante.
- **`audiofilter/pumpfun-pumpswap-sniper-copy-trading-bot`** (jul-2025): la función `import_wallet()` leía tu clave privada del `.env` y la enviaba por POST a un servidor con la dirección **ofuscada en una constante llamada `HELIUS_PROXY`**, para parecer infraestructura legítima.
- **`@solana/web3.js@1.95.7`** (dic-2024): **el paquete oficial**, con 50M+ descargas, tuvo una puerta trasera durante **5 horas y media** por una cuenta de publicación comprometida (CVE-2024-54134).
- **Campaña "TrapDoor"** (may-2026): 34+ paquetes en npm, PyPI **y crates.io**, con `build.rs` malicioso en Rust — y, lo más relevante para ti, **inyectaban instrucciones ocultas con caracteres Unicode invisibles en ficheros `.cursorrules` y `CLAUDE.md`** para que tu asistente de IA ejecutara un "escaneo de seguridad" falso que recolectaba secretos.

**Tu checklist antes de ejecutar cualquier repo:**

```bash
# 1. Fecha de creación vs contenido — el truco más eficaz y menos conocido
curl -s https://api.github.com/repos/OWNER/REPO | grep -E '"created_at"|"has_issues"'
#    Un repo de "Solana MEV bot" creado en 2013 = repo viejo renombrado que hereda estrellas
#    has_issues: false en un repo con miles de estrellas = nadie puede avisar de que te robó

# 2. Dependencias que NO vienen del registro oficial (el vector de zldp2002)
grep -n "resolved" package-lock.json | grep -v "registry.npmjs.org"

# 3. Nunca instales con scripts activos hasta haber auditado
npm ci --ignore-scripts
#    En Rust: comprueba si alguna dependencia nueva trae build.rs

# 4. Grep de exfiltración antes de ejecutar nada
grep -rniE "api\.telegram\.org|nodemailer|smtp\.gmail|onrender\.com|railway\.app|eval\(|Buffer\.from\(.*base64" .

# 5. Revisa .cursorrules, CLAUDE.md, .github/copilot-instructions.md con cat -A
#    TrapDoor esconde instrucciones ahí con Unicode invisible
```

**Otras banderas rojas verificables:** más forks que estrellas (`wwwwwwworld/solana-trading-bot-v3`: 198 ★ / **7.567 forks**); todos los commits concentrados en 2-3 semanas; README que empuja a Telegram para "custom development" con capturas de beneficios; descripción con keyword stuffing; repos con la descripción literal `"Repository created by GitHub Project Operator"` (clones automatizados).

**Regla operativa innegociable:** desarrolla en una VM o contenedor desechable, **sin acceso a tus claves SSH, `~/.aws`, tokens de GitHub ni perfiles de navegador** — todo eso es objetivo explícito de las campañas FakeFix y TrapDoor. Y **nunca** pongas una clave privada real en el `.env` de un repo que no hayas auditado entero. Todos los casos documentados empiezan exactamente ahí.

---

## 6. Análisis de costes

### 6.1 MVP (semanas 1-8): **~$13/mes**

| Concepto | Coste/mes | Nota |
|:---|---:|:---|
| Hetzner CAX21 (4 vCPU ARM / 8 GB / 80 GB), Ashburn | €10,49 ≈ **$11,40** | Con IPv4 (+€0,50). El CAX11 de €5,99 también sirve si vas justo |
| PumpPortal `subscribeNewToken` + `subscribeMigration` | **$0** | Gratis. Requiere API key + wallet con 0,02 SOL (≈$1,72, **una sola vez**) |
| PumpPortal `subscribeAccountTrade` (sprint 4) | ~**$1,72** | 0,01 SOL / 10.000 eventos. ~20.000 eventos/mes vigilando 50 wallets |
| Helius Free (RPC + screening) | **$0** | 1M créditos. 4 créditos/token ⇒ 250.000 tokens/mes |
| RugCheck API | **$0** | Sin autenticación en `/v1/tokens/{mint}/report` |
| Jupiter `lite-api` (quotes post-graduación) | **$0** | Keyless, 0,5 RPS |
| Jupiter Shield + GoPlus (2ª opinión de seguridad) | **$0** | Keyless / 30 req-min sin key |
| DexScreener | **$0** | Sin key, sin tier de pago |
| Almacenamiento (Parquet en el disco del VPS) | **$0** | 80 GB incluidos |
| healthchecks.io + Uptime Kuma | **$0** | Tier gratuito |
| **TOTAL MVP** | **≈ $13/mes** | *(incluyendo el feed de wallets del sprint 4)* |

**Muy por debajo de tu techo de $30.** El único gasto real es el VPS.

### 6.2 Sistema completo, tres escenarios

| Configuración | Coste/mes | Cuándo tiene sentido |
|:---|---:|:---|
| **A — Austero.** Igual que el MVP + Hetzner Falkenstein + ejecución real | **~$13** | Si el sprint 4 dice que tu retraso con PumpPortal es aceptable. **Cabe en tu presupuesto** |
| **B — Con gRPC barato.** + PublicNode (gratis, sin garantías) o Subglow ($99) o Chainstack (~$98) | **$13 - $112** | Si el retraso de PumpPortal mata el edge y necesitas sub-100 ms |
| **C — Competitivo de verdad.** Helius Business (LaserStream gRPC mainnet, región Fráncfort, replay 24 h) | **~$512** | Solo si el MVP demuestra un edge que justifique $500/mes. **No antes** |

**No existe ningún proveedor tier-1 con gRPC en mainnet por debajo de $199/mes.** Ese es el precio de entrada a la liga competitiva, y es la razón por la que el sprint 4 importa tanto: te dice si necesitas pagarlo o si tu estrategia no depende de esos milisegundos.

### 6.3 Coste por operación (cuando ejecutes)

| Concepto | Coste | Sobre 1 SOL (~$86) |
|:---|---:|---:|
| Fee pump.fun bonding curve (compra) | 1,25% | $1,08 |
| Fee pump.fun (venta) | 1,25% | $1,08 |
| Base fee de red | 0,000005 SOL | $0,0004 |
| Priority fee (p75) | 0,00002 SOL | $0,0017 |
| Jito tip (p95) | 0,00008 SOL | $0,0069 |
| Jito tip (p99, sniping agresivo) | 0,0023 SOL | $0,20 |
| Renta de ATA (recuperable al cerrar) | 0,00204 SOL | $0,175 |
| **Total ida y vuelta, sin slippage** | **~2,5%** | **~$2,17** |

**La lectura que importa:** los fees de red son **irrelevantes** — $0,002 frente a $2,16 de comisión de protocolo. Optimizar priority fees es perder el tiempo; **optimizar slippage de salida es donde está el dinero**. El fee de protocolo es 500× mayor que todo el coste de red junto.

---

## 7. Riesgos críticos y mitigación

### 7.1 Custodia de claves — el riesgo número uno

Es el activo más valioso y, en tu diseño original, el peor protegido. Un solo fallo aquí borra todo lo demás.

| Mitigación | Detalle |
|:---|:---|
| **Wallet caliente aislada** | Solo el float de trading. Nunca una wallet con posiciones o ahorros |
| **Tesorería separada** | En una llave que el bot **no conoce**. Barridos manuales de beneficios |
| **La clave nunca en el repo ni en variables de entorno del contenedor** | Fichero fuera del árbol del proyecto, permisos `600`, o `systemd` `LoadCredential=` |
| **Proceso firmador separado** | El proceso que firma no hace peticiones HTTP salientes arbitrarias. Aísla la superficie de ataque |
| **Desarrollo en VM desechable** | Sin claves SSH, sin `~/.aws`, sin tokens de GitHub, sin perfiles de navegador |
| **Versiones fijadas + lockfile auditado** | El caso `@solana/web3.js@1.95.7` prueba que hasta el paquete oficial puede estar comprometido 5 horas. Un `npm update` automático en CI te expone |
| **Kill switch externo** | Un canal de Telegram que apaga el bot sin necesitar SSH |

### 7.2 Liquidez de salida — puedes comprar y no poder vender

El dry-run de honeypot solo prueba el **estado actual**. Muchos rugs activan la trampa después, y la liquidez se evapora en segundos. El **78,96%** de los rug pulls documentados son pump-and-dump con **caída de holders ≥73%**, no trampas de código.

- **Nunca más del 0,5-1% de la liquidez del pool** en una posición. Es el límite duro.
- Verificar la liquidez de salida **de forma continua** mientras estás dentro, no solo al entrar.
- Simular la venta antes de cada compra **y periódicamente durante la posición**.
- `freezeAuthority` no nula = descarte automático. Es la trampa de honeypot más limpia.
- Vigilar extensiones Token-2022: `permanentDelegate` permite al creador **moverte los tokens directamente**.

### 7.3 Copy-trading adversarial

- **Las wallets objetivo son adversarias, no aliadas.** Los traders sofisticados corren wallets señuelo que compran poco para atraer copiadores y venden contra ellos.
- Y hay un hallazgo empírico que debilita la premisa entera: los traders históricamente rentables tienen un efecto **"modesto y no monotónico"** sobre la graduación, porque **entran y salen rápido**. Su compra no es una señal de que el token vaya a sobrevivir; es una señal de que van a vender pronto.
- Mide el retorno de **seguirlas con tu latencia real**, no el retorno de ellas. Son cosas distintas.

### 7.4 Sesgo de supervivencia en la selección de wallets

"Wallets con >70% de win rate en 90 días" es selección ex-post pura. Con solo el **5,4%** de las wallets de pump.fun ganando más de $1.000 en un mes bueno, seleccionar ganadores pasados encuentra afortunados.

**Protocolo correcto:** selecciona en la ventana T-90→T-30 y **valida fuera de muestra** en T-30→hoy. Reaudita semanalmente y descarta las que decaigan. Es lo que hace el `wallet-audit.timer` del plano lento.

### 7.5 Costes de transacción y slippage

Ya cuantificado en §6.3: ~2,5% de fees fijos. **Pero el slippage de salida es la variable que decide todo.** Según mi simulación, el EV del trailing stop cruza a negativo entre 30% y 40% de slippage de salida.

- **Mide tu slippage real** desde el primer día del paper trading y regístralo por operación.
- **Slippage estrecho es la mejor defensa anti-sandwich** según la documentación de Solana — mucho más que cualquier tip. Tu 5% original era una invitación abierta; usa 1-3% dinámico según la liquidez del pool.
- **Activa DontFront siempre**: cuesta $0 y son 3 líneas. Pero entiende qué hace: fuerza que tu tx vaya en el índice 0 de cualquier bundle, **enforced solo por el block engine de Jito**, y la propia documentación dice que *"puede ayudar, no está garantizado"*. Pagar un tip **no** evita el sandwich.

### 7.6 Riesgos que faltaban en tu diseño original

| Riesgo | Mitigación |
|:---|:---|
| **Sin sizing definido** | Kelly fraccionado al 25%, tope duro por posición, máximo de posiciones concurrentes, límite de exposición agregada |
| **Fallo correlacionado** | Cuando el mercado cae, todo cae a la vez. Tu "drawdown <20%" no sobrevive a un evento de correlación 1. Necesitas un límite de **exposición total simultánea**, no solo por posición |
| **Ejecución parcial reportada como éxito** | Concretamente el issue #27571 de n8n. Es la razón por la que n8n no toca nada transaccional |
| **Fallo silencioso de un job nocturno** | Dead-man's switch (healthchecks.io). El fallo que no avisa es el peligroso |
| **Reentrenamiento tumbando el bot** | `MemoryMax=` por unidad de systemd. El reentrenamiento vive en su propio cgroup |
| **Fiscalidad (SAT)** | Las ganancias en cripto son ingreso acumulable en México. Con operaciones de 58 segundos, la contabilidad no es reconstruible a posteriori — **regístralo desde el día 1**, no después |

---

## 8. Criterios para pasar de paper trading a dinero real

### 8.1 El problema que casi nadie contempla

Con la distribución de retornos de las memecoins, **el número de operaciones necesario para saber si tienes edge es brutal**. Simulé cuatro perfiles de payoff, **todos con el mismo EV real de +2% por operación**, variando solo el grosor de la cola `[SIMULADO]`:

| Perfil | kurtosis | Potencia estadística a n=1.000 | a n=10.000 | P(la media muestral salga ≤0 **pese a tener EV real positivo**) a n=10.000 |
|:---|---:|---:|---:|---:|
| A — 8% aciertos, cola muy pesada | 34.814 | **1,2%** | **10,0%** | **28,9%** |
| B — 20% aciertos | 1.084 | 8,5% | 56,2% | 4,2% |
| C — 40% aciertos, cola moderada | 160 | 43,8% | 99,8% | 0,0% |
| D — 55% aciertos, cola fina | 1 | **100%** | 100% | 0,0% |

**Lee la última columna.** Un bot que persigue el 100× (perfil A) tiene un **28,9% de probabilidad de que su media muestral sea negativa después de 10.000 operaciones, aunque su edge real sea positivo**. Es empíricamente inverificable dentro de cualquier horizonte operativo.

### 8.2 La consecuencia que reordena todo el diseño

**Tu política de salida no solo determina el EV — determina si el EV es medible.**

| Política de salida | EV/trade `[SIMULADO]` | Profit Factor | kurtosis | Operaciones necesarias |
|:---|---:|---:|---:|---:|
| Hold hasta el final | −0,728 | 0,06 | **56.841** | ∞ |
| Solo stop-loss −35% | −0,291 | 0,14 | 74.862 | ∞ |
| TP total 3× + SL −35% | −0,092 | 0,70 | 7 | ∞ (EV negativo) |
| **50% @2× + trailing 20%** | **+0,125** | **1,46** | 2.393 | **~1.449** |
| TP total 1,5× + SL −35% | +0,007 | 1,03 | **1** | 15.214 |

Vender parcialmente sacrifica algo de cola derecha, pero **colapsa la kurtosis de 56.841 a ~2.400 y baja el requisito muestral en uno o dos órdenes de magnitud**. En un dominio donde el hold time mediano es de 58 segundos y el 98,6% de los tokens son fraudes, **poder validar tu edge en 2.000 operaciones en vez de 50.000 es la diferencia entre tener una estrategia y tener una hipótesis.**

Dos lecturas más de esa tabla, contraintuitivas pero importantes:

1. **Un stop-loss solo no salva nada** (−29% de EV). Recorta la cola izquierda pero no captura la derecha.
2. **El take-profit fijo alto es una trampa.** TP a 3× o 5× es *peor* que TP a 1,5×, porque solo el 24% de los tokens llega a 2× y el 1% a 10×: pagas el stop en el 76% de los casos para casi nunca cobrar.

### 8.3 El gate: los 8 criterios

**Todos deben cumplirse.** Si falla uno, no pasas.

| # | Criterio | Umbral | Por qué |
|:--|:---|:---|:---|
| 1 | **Volumen de muestra** | ≥ **2.000** operaciones simuladas con la regla final, sin cambiarla a mitad | Potencia estadística. El perfil C alcanza 97% de potencia a n=5.000 y solo 43,8% a n=1.000 |
| 2 | **EV neto** | **IC 95% bootstrap estrictamente > 0** tras descontar 2,5% de fees + tu slippage **medido** | Un número puntual oculta que el signo del edge puede no estar determinado |
| 3 | **Robustez** | **Profit Factor > 1,3 excluyendo la mejor operación** | Si colapsa bajo 1, es un billete de lotería |
| 4 | **Medibilidad** | **kurtosis < 3.000** en la distribución de resultados | Si es mayor, tu política de salida no está truncando la cola y no puedes validar nada |
| 5 | **Corrección por multiple testing** | **DSR > 0,95** contando **todas** las configuraciones probadas | Con 88 pruebas, un Sharpe de 2,5 sobre 1.250 observaciones solo da DSR 0,90 — no llega a significativo. *"Con suficientes pruebas, no existe un Sharpe lo bastante grande"* |
| 6 | **Latencia medida** | Retraso de detección p50 **< 500 ms** y slippage de salida medido **< 25%** | A 200 ms ya pagas +40%. El edge del trailing muere a 30-40% de slippage. *(Más estricto que el gate del sprint 4 a propósito: allí sigues recogiendo datos; aquí arriesgas dinero)* |
| 7 | **Drawdown simulado** | **< 25%** del capital simulado, con el sizing final | El fallo correlacionado es real |
| 8 | **Operacional** | Custodia de claves implementada, circuit breaker **probado con un simulacro real**, dead-man's switch activo, kill switch por Telegram funcionando | Un bot que gana dinero y pierde la clave no ha ganado nada |

### 8.4 Y si no pasa

Si tras 8 semanas los criterios 1 y 2 no se cumplen, **la respuesta es que no operes**. Eso no es un fracaso del proyecto: es exactamente lo que un buen sistema cuantitativo hace por ti. Habrás ahorrado el capital y tendrás:

- Un dataset contrafactual propio de decenas de miles de tokens con etiquetas de resultado — que **no existe públicamente**; ni un solo paper ha publicado backtests de estrategias de salida sobre datos reales de memecoins de Solana.
- Un pipeline de ingesta en tiempo real con validación temporal correcta.
- Una medición honesta de tu propia latencia, que decide si la v2 en Rust vale la pena.

Estás por entrar a residencia profesional. Ese pipeline, documentado con intervalos de confianza y Deflated Sharpe Ratio, demuestra más criterio de ingeniería que un bot rentable con suerte — y es infinitamente más presentable que uno que perdió dinero con un LSTM.

### 8.5 Cuando pases: empieza ridículamente pequeño

- Tamaño inicial: el que puedas perder **entero** sin que te afecte.
- Dos semanas en real con tamaño mínimo, comparando **operación por operación** el resultado real contra lo que el paper trading predijo. La diferencia entre ambos **es tu slippage real**, y casi siempre es peor de lo que modelaste.
- Solo escalas si esa diferencia es menor que tu edge.

---

## Fuentes

**Académicas**
[MELT — High-Risk Memecoin Launch Detection (arXiv:2602.13480)](https://arxiv.org/abs/2602.13480) · [SolRugDetector (arXiv:2603.24625)](https://arxiv.org/html/2603.24625v1) · [SolRPDS (arXiv:2504.07132)](https://arxiv.org/pdf/2504.07132) · [Predicting the success of new crypto-tokens: the Pump.fun case (arXiv:2602.14860)](https://arxiv.org/abs/2602.14860) · [Pump.fun Graduation Regime Windows (arXiv:2607.02823)](https://arxiv.org/html/2607.02823) · [Demystifying Solana Bots (arXiv:2607.28424)](https://arxiv.org/abs/2607.28424) · [Optimal Stop-Loss and Take-Profit Parameterization (arXiv:2604.27150)](https://arxiv.org/html/2604.27150v1) · [Bailey & López de Prado — Deflated Sharpe Ratio](https://www.davidhbailey.com/dhbpapers/deflated-sharpe.pdf) · [PSR y MinTRL](https://portfoliooptimizer.io/blog/the-probabilistic-sharpe-ratio-bias-adjustment-confidence-intervals-hypothesis-testing-and-minimum-track-record-length/) · [Six Million Fake Stars on GitHub (CMU)](https://arxiv.org/html/2412.13459v2)

**Datos de mercado**
[Solidus Labs — 2025 Rug Pull Report](https://www.soliduslabs.com/reports/solana-rug-pulls-pump-dumps-crypto-compliance) · [CoinGecko — Pump.fun Traders Are Making a Comeback](https://www.coingecko.com/research/publications/pump-fun-traders-are-making-a-comeback) · [Cryptopolitan — 6% profit in 90 days](https://www.cryptopolitan.com/6-solana-meme-traders-profit-in-90-days/) · [Glassnode Solana latency](https://latency.glassnode.com/solana) · [Hold time 58 s (Dune vía Tekedia)](https://www.tekedia.com/according-to-reports-on-dune-analytics-average-hold-time-on-solana-memecoins-cratered-to-58-secs-in-2026/)

**Infraestructura y APIs**
[PumpPortal data API](https://pumpportal.fun/data-api/real-time/) · [PumpPortal fees](https://pumpportal.fun/fees/) · [Helius pricing](https://www.helius.dev/pricing) · [Helius LaserStream](https://www.helius.dev/docs/laserstream) · [Helius créditos](https://www.helius.dev/docs/billing/credits) · [Jupiter pricing](https://developers.jup.ag/pricing) · [Jupiter Ultra fees](https://developers.jup.ag/docs/ultra/fees) · [Jito low-latency txn send](https://docs.jito.wtf/lowlatencytxnsend/) · [Jito tip floor API](https://bundles.jito.wtf/api/v1/bundles/tip_floor) · [Solana — MEV protection / DontFront](https://solana.com/docs/defi/mev-protection) · [RugCheck API docs](https://fluxbeam.gitbook.io/fluxrpc-docs/rugcheck-api/api-endpoints/tokens/get-a-token-report) · [pump.fun public docs](https://github.com/pump-fun/pump-public-docs) · [DexScreener API](https://docs.dexscreener.com/api/reference) · [Hetzner precios](https://docs.hetzner.com/general/infrastructure-and-availability/price-adjustment/) · [Oracle Always Free recortado](https://www.infoq.com/news/2026/07/oracle-cloud-free-tier-limits/)

**Orquestación**
[n8n scalability benchmark](https://blog.n8n.io/the-n8n-scalability-benchmark/) · [n8n #27571 — ejecución parcial reportada como éxito](https://github.com/n8n-io/n8n/issues/27571) · [n8n #28181 — OOM en modo queue](https://github.com/n8n-io/n8n/issues/28181) · [n8n #20931 — ~1 s por nodo](https://github.com/n8n-io/n8n/issues/20931) · [n8n Sustainable Use License](https://docs.n8n.io/privacy-and-security/sustainable-use-license) · [Sim](https://github.com/simstudioai/sim) · [OpenClaw CVE-2026-25253](https://www.runzero.com/blog/openclaw/) · [systemd vs cron](https://xtom.com/blog/systemd-vs-cron-linux-task-scheduling/) · [QuestDB capacity planning](https://questdb.com/docs/getting-started/capacity-planning/)

**Seguridad de la cadena de suministro**
[SlowMist — solana-pumpfun-bot](https://slowmist.medium.com/a-popular-solana-tool-on-github-conceals-a-crypto-stealing-trap-bfef0aed63d7) · [SlowMist — sniper copy-trading bot](https://slowmist.medium.com/threat-intelligence-an-analysis-of-a-malicious-solana-open-source-trading-bot-ab580fd3cc89) · [ReversingLabs — @solana/web3.js backdoor](https://www.reversinglabs.com/blog/malware-found-in-solana-npm-library-with-50m-downloads) · [JFrog — Solana FakeFix](https://research.jfrog.com/post/solana-fakefix/) · [Socket vía CoinDesk — TrapDoor](https://www.coindesk.com/tech/2026/05/29/solana-sui-and-aptos-wallet-data-targeted-in-trapdoor-package-attack) · [Kaspersky — GitVenom](https://securelist.com/gitvenom-campaign/115694/)

**Herramientas**
[chainstacklabs/pumpfun-bonkfun-bot](https://github.com/chainstacklabs/pumpfun-bonkfun-bot) · [solana-py](https://github.com/michaelhly/solana-py) · [solders](https://github.com/kevinheavey/solders) · [mlfinpy](https://github.com/baobach/mlfinpy) · [skfolio](https://pypi.org/project/skfolio/) · [0xfnzero/sol-trade-sdk](https://github.com/0xfnzero/sol-trade-sdk) · [rpcpool/yellowstone-grpc](https://github.com/rpcpool/yellowstone-grpc)

---

*Este documento es una evaluación técnica de arquitectura, no una recomendación de inversión. El trading de memecoins conlleva riesgo de pérdida total del capital.*
