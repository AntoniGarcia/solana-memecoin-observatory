# ADR-0005 — Fill con latencia medida, no con precio de decisión

- **Estado:** aceptado
- **Fecha:** 2026-08-21
- **Revisa:** ARQUITECTURA.md §2.1, §4 Sprint 5, §8.2
- **Impacto:** Sprint 5

## Contexto

§2.1 describe el modo paper trading como *"quote real de la curva vía RPC, no se envía nada"*, y §4
Sprint 5 exige un motor de paper trading con coste realista y explícito: fee de compra 1,25%, impacto
del propio tamaño sobre la curva calculado con reservas reales, fee de venta, y slippage de salida
modelado y registrado.

## Problema

El diseño especifica con detalle **qué** costes aplicar, pero no **en qué instante** se lee el precio.
Y ese instante es el que decide el resultado.

Si el fill simulado usa el estado de la curva en el momento de la decisión, el motor está asumiendo
latencia cero: entrada al precio que viste, salida al precio que disparó el trailing. §8.2 identifica
exactamente ese supuesto como letal — el trailing puro *"parece dominante en simulación (EV +58%,
PF 13,4) pero asume que te llenan al precio de disparo, lo cual es falso en un dump vertical"*, y su
EV cruza a negativo entre 30% y 40% de slippage de salida.

El documento diagnostica el problema en §8.2 pero no lo traslada al motor de §4 Sprint 5. Un paper
trading con fill instantáneo produce precisamente el número optimista que §8.2 desmonta, y lo produce
con formato de medición.

Hay un segundo efecto, más sutil: la latencia no sólo desplaza el precio, **cambia la forma de la
distribución**. En un dump vertical el retraso no cuesta un porcentaje fijo, cuesta más cuanto más
violento es el movimiento — es decir, cuesta más justo en las operaciones que dominan la cola. Un
sesgo que se concentra en la cola es exactamente el que rompe los gates de §8.3.

## Decisión

1. **El precio simulado de fill es el estado de la curva en `t_decisión + Δ`**, donde Δ se muestrea de
   la distribución de latencia **medida** de extremo a extremo: retraso de detección + decisión +
   construcción de la transacción + landing. Nunca un Δ supuesto.
2. **Mientras Δ no esté medido (Sprint 4), el paper trading reporta un rango de EV sobre una rejilla
   de Δ**, no un número puntual. Un intervalo honesto es utilizable; un punto falso no.
3. **Lo mismo se aplica a las salidas**, que es donde §8.2 dice que está el dinero: el TP parcial, el
   trailing y el stop se rellenan al estado de la curva en `t_disparo + Δ`.
4. Δ y el slippage realizado se **registran por operación**, para poder recalibrar el motor contra la
   realidad cuando llegue §8.5 (comparar operación a operación real contra paper).

## Consecuencias

- El motor de paper trading necesita la **serie temporal** del estado de la curva, no un quote
  puntual. Encaja con el price-tracker por lotes de [ADR-0001](0001-presupuesto-creditos-rpc.md), que
  ya la produce.
- Sprint 5 depende de Sprint 4 para el número final, pero **no se bloquea**: la rejilla de Δ permite
  avanzar y ver a partir de qué latencia muere el edge, que es información valiosa por sí misma.
- **Lo que empeora:** los resultados dejan de ser una cifra única y pasan a ser una superficie. Es
  menos cómodo de comunicar y más honesto.
