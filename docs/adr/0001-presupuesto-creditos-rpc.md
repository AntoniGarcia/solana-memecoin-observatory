# ADR-0001 — La aritmética del tier gratuito de Helius no cierra

- **Estado:** aceptado
- **Fecha:** 2026-08-21
- **Revisa:** ARQUITECTURA.md §3 (stack), §6.1 (costes del MVP)
- **Impacto:** Sprint 1 (medición), Sprints 2–3 (diseño del screening y del price-tracker)

## Contexto

§3 y §6.1 fijan el screening on-chain en 4 créditos por token y concluyen **"250.000 tokens/mes
gratis"** sobre el millón de créditos del tier gratuito de Helius. §4 Sprint 3 añade el seguimiento
de precios a ~7 créditos por token, aplicado a **todo** candidato visto — aceptado y rechazado —
porque ese registro contrafactual es, según el propio documento, el activo real del proyecto.

## Problema

250.000 tokens/mes son ~8.300/día, pero esa cifra sólo cuenta el screening. Sumando el seguimiento:

```
screening:    N × 4 créditos/día
seguimiento:  N × 7 créditos/día
                ─────────────────
total:        N × 11 créditos/día  ⇒  1.000.000 créditos se agotan con N ≈ 3.030/día
```

El margen no es el 3× que sugiere §6.1: es de **menos de 3.100 lanzamientos al día**. Y el documento
no contiene ninguna medición del ritmo real de lanzamientos de pump.fun — la variable de la que
depende todo el presupuesto es precisamente la única que no está medida. Toda la conclusión "cabe en
el tier gratuito" descansa sobre un número ausente.

El modo de fallo importa más que el coste. Si el tier se agota a mitad de mes, el screening empieza
a devolver 429 y el registro contrafactual queda con **huecos concentrados en los días de más
actividad** — que son exactamente los días informativos. Un dataset con datos ausentes de forma no
aleatoria y correlacionada con la actividad del mercado no es un dataset con menos filas: es un
dataset sesgado, y el sesgo apunta en la dirección que no se puede corregir a posteriori.

## Decisión

1. **El ritmo de lanzamientos se mide en Sprint 1, no se supone.** Ningún compromiso de coste por
   token antes de tener la distribución por hora y por día. Es la primera salida de
   `scripts/analyze_sprint1.py`.

2. **El seguimiento de precios lee las PDAs de bonding curve en lote.** El estado de una curva es
   *una sola cuenta*, y `getMultipleAccounts` admite hasta 100 cuentas por llamada. Una llamada
   cubre 100 tokens por checkpoint en lugar de 100 llamadas: dos órdenes de magnitud menos de
   créditos y de RPS. Beneficio secundario que no es menor — todos los precios de un checkpoint
   quedan **en el mismo slot**, lo que elimina el sesgo de muestrear tokens en instantes distintos y
   compararlos como si fueran simultáneos.

3. **Contable de créditos con techo mensual configurable.** El módulo lleva la cuenta y **rechaza**
   llamadas al acercarse al techo, en vez de que lo descubramos por un 429 o por una factura. El
   consumo se registra por categoría (screening, tracking) para saber qué se comió el presupuesto.

4. **Si el volumen desborda, se degrada por muestreo explícito y registrado**, nunca por recorte
   silencioso: 100% de los candidatos que pasan el filtro de metadata, más una muestra aleatoria de
   rechazados con la **probabilidad de inclusión guardada en la propia fila**. Sin ese campo no se
   puede reponderar sin sesgo después, ni construir el brazo de control de [ADR-0010](0010-brazo-control-aleatorio.md).

## Consecuencias

- Sprint 1 gana un entregable concreto: lanzamientos/hora y /día con su distribución.
- El price-tracker de Sprint 3 se diseña por lotes desde el primer día, no como bucle por token —
  rehacerlo después sería reescribir el módulo entero.
- **Lo que empeora:** el muestreo, si llega a hacer falta, introduce varianza en las estimaciones
  sobre el conjunto de rechazados y obliga a arrastrar pesos por toda la cadena de análisis.
- Si el ritmo medido resulta estar por debajo de ~3.000/día, nada de esto cuesta nada y se cubre el
  100% sin muestrear. Pero lo sabremos **antes** de gastar el primer crédito.

## Medición preliminar del día 1 (2026-08-21)

Primera captura real: **409 lanzamientos en 15 minutos**.

| Magnitud | Valor |
|:---|---:|
| Ritmo observado | ~27 lanzamientos/min |
| Extrapolado a un día | **~38.700 lanzamientos/día** |
| Créditos/mes a 11 por token (screening + seguimiento) | **~12,8 millones** |
| Tier gratuito de Helius | 1 millón |
| **Factor de exceso** | **~12,8×** |

**La aritmética de §6.1 no cierra por más de un orden de magnitud**, exactamente como anticipaba
este ADR. La conclusión "cabe en el tier gratuito, TOTAL ≈ $13/mes" no sobrevive al contacto con el
volumen real de lanzamientos.

⚠️ **Cuánto vale este número.** Quince minutos no son una muestra válida de un ritmo diario: hay
variación diurna y ráfagas, y la extrapolación lineal las ignora. La cifra fiable sale de las 24 h
de captura. Pero el **orden de magnitud** ya está decidido: no es cuestión de si hay que muestrear o
batchear, sino de cuánto.

Las tres palancas de la decisión, en orden de rendimiento:

1. **Lote de `getMultipleAccounts`** (punto 2 de este ADR) — divide el coste de seguimiento entre
   ~100. Sola, baja los ~12,8M a ~1,6M: casi suficiente.
2. **Muestreo de rechazados con probabilidad registrada** (punto 4) — el resto del camino.
3. **Contable con techo** (punto 3) — para que el límite se note como una decisión y no como un 429.

## Dos hallazgos más del Sprint 2 (2026-08-21)

**1. El endpoint público de Solana no sirve `getTokenLargestAccounts`.** Devuelve 429 de forma
sistemática — probado a 1,5 RPS con 10 s de backoff y tres reintentos. No es cuestión de caudal:
sencillamente no atiende ese método. `getAccountInfo` sí funciona sin problema.

Consecuencia práctica: **el FILTRO 1 no se puede ejecutar sin una API key**, ni siquiera para
desarrollo. Refuerza lo que ya decía este ADR — la línea "Helius Free ... $0" de §6.1 es cierta en
el precio y falsa en la capacidad. El tier gratuito hay que darlo de alta sí o sí, y sus 10 RPS y su
millón de créditos son el techo real del sistema, no una holgura.

**2. La contabilidad de créditos hay que hacerla por petición HTTP, no por llamada lógica.** En la
prueba real salieron **15 peticiones para 6 llamadas lógicas** por culpa de los reintentos ante 429.
Si los reintentos no se cobran, el consumo real se dispara justo cuando algo va mal —que es cuando
más reintentos hay— y el techo de este ADR deja de proteger nada. Corregido: se cobra por intento.

El efecto se compone con lo anterior. Si el proveedor va justo de cuota, cada llamada cuesta 2-3
veces más de lo previsto, y la estimación de ~12,8M créditos/mes es un **suelo**, no un techo.

## Con key de Helius: primera medición y una corrección (2026-08-24)

Con la key dada de alta, el screening arrancó y consumió **206 créditos en 7 minutos** sobre 200
tokens. La proyección mensual saltó sola a **1.121.698 créditos** — un 12% por encima del techo — y
el contable del punto 3 lo avisó **antes** de agotar nada, que es exactamente para lo que está.
Nótese que esto es sólo el screening: el seguimiento de precios del Sprint 3 todavía no gasta.

**Corrección a lo escrito arriba.** Durante esta sesión afirmé que Helius no servía
`getTokenLargestAccounts`. **Es falso, y la prueba que lo "demostraba" estaba mal hecha**: usé una
dirección de mint inventada para USDC (`EPjFW...Rdwupzt` en vez de `EPjFW...TDt1v`). El nodo
respondió `getAccountInfo → value: null` —la cuenta no existe— y "not a Token mint" fue la respuesta
*correcta* a una pregunta sobre una cuenta inexistente. Leí el error del método y no el `null` que
lo explicaba. Con el mint bueno, el método responde.

Los dos errores reales, ya identificados:

| Error observado | Qué era de verdad |
|:---|:---|
| `[-32600] Too many accounts requested (10000000 pubkeys)` | Guarda de Helius en mints enormes (USDC). No aplica a pump.fun. |
| `[-32602] Invalid param: not a Token mint` y `mint_no_encontrado` | **Carrera de propagación**: preguntamos antes de que el nodo tuviera la cuenta. |

**El hallazgo que importa: el WebSocket va por delante del estado RPC.** Los dos mints que fallaron
en vivo (`DzvYz...jpump` y `7AXy1...bonk`) se leen sin el menor problema minutos después, con sus
top-holders completos. No era el proveedor, ni la cuota, ni los permisos de la key: era el
**instante**. Screening a t=0 pregunta por una cuenta que aún no existe en el nodo, y falla el 100%
de las veces.

La corrección es diferir el screening `delay_s` segundos, y **coincide con lo que ya pedía
[ADR-0003](0003-concentracion-en-t0.md)** por una razón independiente: en t=0 no hay float que medir.
Ahora hay dos motivos para el mismo retraso, uno estadístico y otro puramente físico. Cada fila
guarda `screening_waited_ms` junto a `screening_delay_s`, así que el número se recalibra con la
tabla —tasa de fallo contra espera real— en vez de elegirse por intuición.

Consecuencia para el presupuesto: el retraso **no cuesta créditos extra**. Al contrario, los ahorra —
cada screening que fallaba a t=0 gastaba crédito igual y no devolvía ningún dato.

## El coste dominante no es el que decía este ADR (2026-08-24)

Con 36 minutos de captura continua: **34,8 lanzamientos/min ⇒ 50.143/día**. Más alto que la
extrapolación de 15 minutos del día 1 (~38.700), en la dirección esperada.

La aritmética del screening, ya con las 3 llamadas reales por token:

| Muestreo | Créditos/mes | ¿Cabe en 950.000? |
|:---|---:|:---|
| 1,00 | 4.512.841 | no |
| 0,30 | 1.353.852 | no |
| 0,20 | 902.568 | sí, con un 5% de margen |
| **0,10** | **451.284** | **sí** |

Elegido **0,10**. El 0,20 cabe sobre el papel, pero ese 5% de margen se calcula sobre una ventana de
36 minutos: un pico diurno del doble lo revienta. Y para lo único que el Sprint 2 necesita el
screening —medir la varianza de las reglas de [ADR-0002](0002-reglas-duras-son-hipotesis.md)— 5.000
tokens al día sobran; el problema ahí es estadístico, y se resuelve con cientos, no con decenas de
miles.

**Lo que hay que corregir de este ADR: el punto 2 resuelve el seguimiento, no el screening.** Con
`getMultipleAccounts` el seguimiento del Sprint 3 baja de ~10,5M a ~105k créditos/mes — deja de ser
el problema. El screening pasa a ser el gasto dominante, y **no se puede batchear igual**:
`getTokenLargestAccounts` es por mint y no admite lote. Ese es el suelo estructural — 1 crédito por
token como mínimo absoluto, o **1,5M/mes al 100%**, todavía por encima del techo.

De ahí la conclusión que este ADR no sacaba: **el muestreo no es una degradación temporal para
cuando el volumen apriete, es una condición permanente del diseño en el tier gratuito.** Lo que
significa que la probabilidad de inclusión por fila del punto 4 deja de ser una precaución y pasa a
ser la columna de la que depende todo análisis poblacional que hagamos después.
