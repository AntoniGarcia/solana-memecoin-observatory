# ADR-0009 — Gate de medibilidad robusto (sustituye el umbral de kurtosis)

- **Estado:** aceptado
- **Fecha:** 2026-08-21
- **Revisa:** ARQUITECTURA.md §8.3 criterios 1, 2 y 4
- **Impacto:** Sprint 6

## Contexto

§8 es la mejor parte del documento: identifica que la política de salida no sólo determina el EV sino
**si el EV es medible**, y construye el gate sobre esa idea. El criterio 4 la instrumenta con
**"kurtosis < 3.000"**, y el criterio 2 con un **bootstrap de 10.000 réplicas** para el IC del EV.

La intuición es correcta. La instrumentación concreta es frágil.

## Problema

**El criterio 4 usa un cuarto momento como umbral duro.** La kurtosis muestral eleva las desviaciones
a la cuarta potencia: bajo colas pesadas está dominada por la mayor observación de la muestra, y su
propio estimador tiene varianza enorme — precisamente en el régimen de colas gruesas donde §8.1 dice
que operamos.

La consecuencia práctica es que **el gate puede invertirse con una sola operación**. Una muestra de
2.000 trades con kurtosis 2.800 pasa; añades el trade 2.001, que resulta ser un 40×, y la kurtosis se
va a 9.000 y el gate falla. Nada cambió sobre la estrategia: cambió qué operación cayó dentro de la
ventana. Es autorreferencial además — usamos un estadístico inestable bajo colas pesadas para decidir
si nuestras colas pesadas nos dejan medir.

**El criterio 2 usa bootstrap de percentiles simple**, que tiene dos supuestos que aquí no se cumplen:
cobertura pobre bajo asimetría extrema (el intervalo queda descentrado justo cuando más importa), e
independencia entre observaciones. Las operaciones de memecoins **no son independientes**: hay
regímenes de mercado, y las operaciones de un mismo día comparten condiciones. Remuestrear trades
individuales trata 2.000 observaciones correlacionadas como 2.000 independientes e **infla la
precisión aparente** — estrecha el IC y hace más fácil pasar un criterio que existe para ser difícil.

Esto conecta con un vacío del criterio 1: exige ≥ 2.000 operaciones pero no dice **en cuánto tiempo**.
2.000 operaciones de tres semanas alcistas no son 2.000 observaciones sobre el comportamiento del
sistema; son unas pocas observaciones de régimen, repetidas.

## Decisión

**La kurtosis se reporta como diagnóstico pero deja de ser gate.** En su lugar:

1. **Concentración de beneficio:** el 1% mejor de operaciones aporta **< 50%** del beneficio bruto.
   Mide lo mismo que pretendía la kurtosis —si la cola domina el resultado— con un estadístico
   acotado, interpretable y estable ante una observación extra.
2. **PF excluyendo la mejor operación > 1,3** (criterio 3 de §8.3, se mantiene tal cual).
3. **Los IC se calculan con bootstrap estacionario (Politis–Romano) + corrección BCa.** El bootstrap
   por bloques respeta la dependencia temporal; BCa corrige el sesgo y la asimetría. Ambas cosas
   ensanchan el intervalo respecto al bootstrap simple, que es la dirección honesta.
4. **Cobertura temporal:** la muestra debe abarcar **≥ N días distintos** (configurable, por defecto
   21), y el informe reporta **EV por régimen**, no sólo agregado.

## Consecuencias

- El gate deja de poder invertirse por una sola operación.
- Los intervalos serán **más anchos** que con bootstrap simple: pasar el criterio 2 será más difícil.
  Es correcto — el criterio 2 existe para ser difícil.
- **Lo que empeora:** más código estadístico propio que probar, y un gate que ya no se puede evaluar
  hasta tener suficiente cobertura temporal, aunque las 2.000 operaciones lleguen antes.
- **No se toca la idea central de §8**, que es acertada. Se cambia el instrumento, no el criterio.
