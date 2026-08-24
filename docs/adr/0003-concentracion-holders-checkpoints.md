# ADR-0003 — La concentración de holders no es medible en t=0

- **Estado:** aceptado
- **Fecha:** 2026-08-21
- **Revisa:** ARQUITECTURA.md §2.2, §4 Sprint 2
- **Impacto:** Sprints 2–3

## Contexto

§4 Sprint 2 fija como regla dura **"top-10 por owner < 30% del supply circulante"**. §2.2 aporta dos
correcciones acertadas y poco obvias: agrupar por **owner** y no por token account (porque
`getTokenLargestAccounts` devuelve token accounts, y un owner con varias ATAs aparece repetido, lo
que *subestima* la concentración real), y **excluir** del cálculo la cuenta de la bonding curve y los
vaults de los pools, para no confundir liquidez con concentración.

## Problema

Ambas correcciones son correctas, pero ninguna cubre el caso degenerado: **en el instante de
detección no hay nada que medir.**

En t=0 prácticamente todo el supply está en la PDA de la bonding curve, y el float circulante es sólo
la compra inicial del dev. Al excluir la curva, como manda §2.2, el denominador queda minúsculo y el
resultado se vuelve binario y sin información: el dev tiene ~100% de un float trivial.

Con un float del 0,3% del supply, *"top-10 = 100%"* y *"top-10 = 12%"* no son dos hechos distintos
sobre el token — son ruido de qué transacción concreta entró primero. La métrica tiene la forma de
una medición y el contenido de un lanzamiento de moneda.

Aplicado como umbral de entrada, ese 30% rechaza casi todo o acepta casi todo según dónde caiga el
corte, y en ninguno de los dos casos está midiendo concentración. Peor: el resultado dependerá
sistemáticamente de **cuánto tardemos en detectar el token**, porque cuantos más segundos pasen más
compras habrá. Estaríamos midiendo nuestra propia latencia y llamándolo señal de riesgo.

## Decisión

1. **Concentración definida sobre float circulante con umbral mínimo de float.** Si el circulante no
   alcanza el umbral configurado, la métrica se emite como `None` con motivo `insufficient_float` —
   **nunca** como un número que finge ser una medición. Un hueco honesto es analizable; un cero
   falso no.
2. **Se evalúa en checkpoints temporales** (t+30 s, t+60 s, t+5 min), no en la detección.
3. **En la entrada no decide.** La decisión de entrada se apoya en metadata e historial del creador
   ([ADR-0002](0002-reglas-duras-son-hipotesis.md)). La concentración entra como señal de **gestión
   de posición**: su deterioro mientras estás dentro es información accionable; su valor en t=0 no.
4. La **serie completa** de concentración por checkpoint se guarda en el registro contrafactual, para
   elegir con datos qué checkpoint informa en lugar de fijarlo a priori.

## Consecuencias

- El price-tracker de Sprint 3 recoge también holders, no sólo precio. El coste extra queda acotado
  por el lote de [ADR-0001](0001-presupuesto-creditos-rpc.md).
- **Lo que empeora:** perdemos un filtro de entrada que el diseño daba por bueno, y la decisión de
  entrada queda apoyada en menos señales de las previstas. A cambio, dejamos de rechazar por ruido y
  dejamos de confundir latencia propia con riesgo del token.

## Confirmación empírica, por una vía que no esperábamos (2026-08-24)

Este ADR argumentaba el retraso por **estadística**: en t=0 el float es la compra del dev, y la
concentración mide qué transacción entró primero, no el token. Al activar el screening apareció una
segunda razón, más elemental y completamente independiente:

**En t=0 el nodo RPC ni siquiera tiene la cuenta.** El WebSocket de PumpPortal entrega el
lanzamiento antes de que el estado se propague al nodo, y `getAccountInfo` devuelve `null` sobre
mints que existen. Sobre 200 tokens screeneados a t=0, **la tasa de éxito fue del 0%**. Los mismos
mints se leen enteros minutos después.

Dos motivos distintos, misma corrección. El screening pasa a diferirse (`screening.delay_s`, 30 s
por defecto), y ese instante es ya el primer checkpoint del punto 2. Cada fila guarda el tiempo
realmente esperado, así que el checkpoint se elige con datos —igual que pide el punto 4 para la
serie de concentración— y no por decreto.

Detalle de implementación que no es cosmético: la espera va en una **etapa de liberación aparte**,
no dentro del worker. Dormir en el worker ocuparía su plaza y limitaría el caudal a
`concurrency / delay_s` tokens por segundo — con 4 workers y 30 s, 0,13/s contra los ~0,45/s que
llegan. La cola crecería sin límite y el descarte se comería justo los datos de las ráfagas, que es
el sesgo contra el que avisa [ADR-0001](0001-presupuesto-creditos-rpc.md).

## La métrica del top-10 está saturada, y hay que cambiarla (2026-08-24)

Con el retraso funcionando, los primeros 15 screenings válidos dan algo que este ADR no había
previsto. `top10_pct_by_owner` no sale "alto": sale **1,000 exacto en los 10 tokens medibles**.

La causa no es el token, es el instrumento. `getTokenLargestAccounts` devuelve el **top-20 de token
accounts**, y en un token de minutos esas 20 cuentas son *todos* los tenedores que hay — los owners
distintos observados fueron 2, 3, 3, 4, 4, 7, 13, 17, 19 y 19. Preguntar qué fracción del float
tiene el top-10 cuando sólo existen 3 owners es una pregunta cuya respuesta es 1,0 por construcción.

Consecuencias:

1. **La regla "top-10 por owner < 30%" rechazaría el 100% de la población.** Es un caso de libro de
   lo que teme [ADR-0002](0002-reglas-duras-son-hipotesis.md), y sin mirar la varianza habría pasado
   por un filtro que "funciona": rechaza mucho, con métricas de aceptación impecables y cero poder
   discriminante.
2. **Lo que sí varía es otra cosa.** El número de owners distintos va de 2 a 19 en la misma muestra,
   y el reparto interno del top-20 se pierde entero al agregarlo en una sola razón.

Por eso se registran ahora tres campos más, **sin que ninguno decida nada todavía**: `top1_pct_by_owner`
(qué fracción tiene el mayor tenedor — con 3 owners, que el primero tenga el 90% o el 40% son dos
tokens muy distintos y el top-10 los da idénticos), `conc_saturado` (si el instrumento llegaba al
fondo o no, para que el análisis pueda separar "concentrado" de "no había nada más que mirar") y
`conc_top1` en unidades base.

`top10_pct_by_owner` se mantiene por continuidad del esquema, pero **queda marcado como saturado en
t+30 s**. Recupera sentido en los checkpoints tardíos del punto 2, cuando el token tenga más de 20
tenedores; y si nunca los tiene, eso también es un dato.
