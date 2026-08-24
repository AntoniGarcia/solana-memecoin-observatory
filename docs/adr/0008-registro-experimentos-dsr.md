# ADR-0008 — Registro de experimentos para el Deflated Sharpe Ratio

- **Estado:** aceptado
- **Fecha:** 2026-08-21
- **Revisa:** ARQUITECTURA.md §4 Sprint 6, §8.3 criterio 5
- **Impacto:** Sprint 6

## Contexto

El criterio 5 del gate de §8.3 exige **DSR > 0,95 contando todas las configuraciones probadas**, y
§4 Sprint 6 lo repite: *"cuenta cuántas configuraciones has probado y aplica el Deflated Sharpe
Ratio"*. El documento cita el argumento de Bailey y López de Prado: con 88 pruebas, un Sharpe de 2,5
sobre 1.250 observaciones sólo da DSR 0,90 — insuficiente.

## Problema

El criterio depende de un número, *N* = cuántas configuraciones se probaron, que el plan deja al
recuerdo del operador. Y ese recuerdo tiene un sesgo direccional conocido.

El DSR **decrece** al crecer *N*. Subcontar pruebas infla el DSR exactamente en la dirección que uno
quiere creer. No hace falta mala fe: basta con olvidar los barridos abandonados a medias, las
variantes probadas el primer día antes de "empezar en serio", los ajustes de umbral que se
descartaron por feos. Todos ellos cuentan, y todos son los primeros que se olvidan.

El problema es peor de lo que parece porque la corrección se aplica **una sola vez, al final**, sobre
un número que se estima ocho semanas después de haber empezado a probar. Es el único criterio del
gate cuyo insumo no es medible a posteriori: el EV, el PF y el drawdown están en los datos; el número
de pruebas sólo está en la memoria de quien las hizo.

Un gate cuya entrada se estima de memoria no es un gate. Es una formalidad.

## Decisión

**El recuento de pruebas se instrumenta, no se recuerda.**

1. El arnés de replay ([ADR-0007](0007-arnes-replay-determinista.md)) añade **una fila por ejecución**
   a un `experiments.parquet` append-only: hash de la configuración, parámetros completos, métricas
   resultantes, timestamp y commit de git.
2. **El registro es automático y no opcional.** No hay forma de ejecutar un backtest sin dejar rastro:
   si escribir la fila falla, la ejecución falla.
3. *N* para el DSR se calcula como el número de configuraciones **distintas** de esa tabla. Sin conteo
   manual y sin criterio sobre qué "cuenta de verdad".
4. Se registran también las ejecuciones abandonadas y las que dieron mal resultado. Son las que más
   pesan en la corrección y las que primero se olvidarían.

## Consecuencias

- El criterio 5 pasa de aspiracional a mecánico.
- Aparece gratis un cuaderno de laboratorio completo del proyecto, útil para la memoria de residencia
  profesional (§8.4) y para reproducir cualquier resultado meses después.
- **Lo que empeora:** el *N* real será mucho mayor de lo que uno estimaría a ojo, y el DSR
  correspondientemente más bajo. Ése es justamente el objetivo, pero conviene decirlo: **este ADR
  hace más difícil pasar el gate.** Esa dificultad es la medición correcta, no un obstáculo.
