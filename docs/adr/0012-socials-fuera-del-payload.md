# ADR-0012 — Los socials pueden no venir en el payload, y eso toca el Filtro 0

- **Estado:** **aceptado — CONFIRMADO con datos del día 1 (2026-08-21)**
- **Fecha:** 2026-08-21
- **Revisa:** ARQUITECTURA.md §2.1 (Filtro 0), §2.2, §4 Sprint 1
- **Impacto:** Sprint 1

## Contexto

§2.1 sitúa el **FILTRO 0 — METADATA** en la primera posición del plano rápido con la etiqueta
**"0 ms, sin red"**, y §2.2 lo justifica: *"cuesta 0 ms y 0 créditos, y descarta la mayoría. El dato
de Telegram (HR 5,40) es la señal individual más fuerte y barata que encontré en toda la literatura"*.

Sobre eso descansa el análisis obligatorio del Sprint 1: *"¿qué fracción de tus lanzamientos tiene
Telegram? El paper predice que ese subconjunto gradúa 8,94× más. Verifícalo con tus datos."*

## Problema

En el estándar de metadata de tokens de Solana, los enlaces sociales viven habitualmente en el **JSON
apuntado por el campo `uri`** (típicamente IPFS), no en el evento de creación on-chain. El evento
suele llevar `name`, `symbol` y `uri`; `telegram`, `twitter` y `website` están *dentro* de ese JSON.

Si el payload del WebSocket de PumpPortal reenvía sólo los campos on-chain, entonces **el Filtro 0 no
puede ser gratis ni instantáneo**: obtener el dato de Telegram exige una petición HTTP a un gateway de
IPFS, con latencia de cientos de milisegundos y posibilidad de fallo. Eso lo saca del camino crítico
por la misma lógica de [ADR-0004](0004-screening-fuera-camino-critico.md).

Cuando escribí este ADR no sabía si era el caso. **Ahora sí**: ver la medición más abajo. Si no los
trae y no lo detectamos, el sistema registraría `has_telegram = false` para todos los tokens y el
análisis obligatorio del sprint daría un lift de **1,0** — un resultado que parecería refutar el
paper cuando en realidad sólo estaría midiendo un campo vacío.

Ése es el modo de fallo peligroso: no un error, sino un número plausible y falso, en la medición de la
que depende la señal más importante del sistema.

## Decisión

**El código soporta los dos casos y mide cuál es el real.**

1. **Estado ternario, no booleano.** `socials_resolved` distingue *"sabemos que no tiene Telegram"* de
   *"no hemos podido averiguarlo"*. Un token sin resolver **nunca** cuenta como token sin Telegram.
   Sin esta distinción el sesgo entra en el dataset y ya no sale.
2. **Filtro 0 se queda sin red** y clasifica: si los socials venían en el payload,
   `socials_source = "ws_payload"` y listo; si no, `socials_source = "pending_uri"` y se encola.
3. **La resolución del `uri` es etapa templada** ([ADR-0004](0004-screening-fuera-camino-critico.md)):
   pool acotado, token-bucket, timeout, y emite un evento `token_metadata` enlazado por `mint`. Nunca
   bloquea la ingesta.
4. **El análisis del Sprint 1 reporta la tasa de resolución** junto al lift. Un lift calculado sobre
   una cobertura del 60% se presenta con esa cobertura al lado, no como si fuera del 100%.
5. Si la medición del día 1 muestra que el payload **sí** trae socials, la etapa templada se desactiva
   por configuración y §2.1 queda confirmado tal como está escrito.

## Consecuencias

- Sprint 1 incluye un fetcher de metadata que el plan original no contemplaba. Es código acotado y
  desactivable por configuración.
- Aparece una dependencia de gateways IPFS públicos: lentos, con rate limit y poco fiables. Por eso
  hay varios configurados, timeout corto y el fallo se registra en vez de reintentarse sin fin.
- **Lo que empeora:** si resulta que hay que resolver el `uri`, el Filtro 0 deja de ser gratis y la
  afirmación *"0 ms, sin red"* de §2.1 sólo vale para la parte que no son socials — es decir, para la
  parte que no lleva la señal fuerte.

## Medición del día 1 (2026-08-21, 409 lanzamientos reales en 15 min)

| Observación | Valor |
|:---|---:|
| Lanzamientos con socials en el payload del WebSocket | **0 / 409 (0%)** |
| Resueltos yendo a buscar el `uri` | 370 (90,5%) |
| Fallos de resolución (404 en el gateway IPFS) | ~9,5% |
| Latencia de resolución, p50 | **~310 ms** |
| Latencia de resolución, máximo observado | **~1.950 ms** |

Claves reales del payload `create`, sin una sola de socials:

```
bondingCurveKey, initialBuy, is_mayhem_mode, marketCapSol, mint, name, pool,
signature, solAmount, symbol, traderPublicKey, txType, uri,
vSolInBondingCurve, vTokensInBondingCurve
```

**Conclusión, y no es menor:** la afirmación de §2.1 de que el FILTRO 0 cuesta **"0 ms, sin red"**
no se sostiene para la señal que lo justifica. Telegram cuesta una petición HTTP cuyo p50 (~310 ms)
**supera por sí solo todo el presupuesto del plano rápido (<300 ms)**, y cuya cola llega a 2 s.

Eso reordena una cosa del diseño: **el Telegram no puede ser una puerta de entrada en t=0**. Llega
después de la ventana de decisión. Sigue siendo utilísimo —la mediana de graduación es de 1,66 min,
así que 310 ms es despreciable frente a la vida del token— pero como señal *diferida*, igual que la
concentración de holders en [ADR-0003](0003-concentracion-holders-checkpoints.md). El sistema decide
en dos tiempos, no en uno.

Queda además un 9,5% de tokens cuyos socials **no se pueden resolver**. Ese hueco no es aleatorio
(depende del gateway y de si el creador subió bien el JSON) y hay que reportarlo como cobertura
junto a cualquier lift, nunca imputarlo a "sin Telegram".
