# ADR-0006 — Relojes: monotonic para intervalos, wall calibrado para la cadena

- **Estado:** aceptado
- **Fecha:** 2026-08-21
- **Revisa:** ARQUITECTURA.md §4 Sprint 1, §4 Sprint 4
- **Impacto:** Sprint 1

## Contexto

§4 Sprint 1 pide registrar cada evento con *"timestamp de recepción local en monotonic clock"* —
correcto, porque el reloj de pared puede saltar hacia atrás con un ajuste NTP y corromper cualquier
medición de intervalo.

§4 Sprint 4 exige después *"medir el retraso real entre el timestamp on-chain de la transacción y el
momento en que tu proceso la tiene en memoria"*, y de esa medición depende el **gate más importante
del plan**: < 300 ms sigue vivo el copy-trading, > 1 s se mata el módulo.

## Problema

Las dos instrucciones son incompatibles con un solo reloj.

Un reloj monotonic mide desde un origen arbitrario del arranque de la máquina. **No tiene ningún
significado fuera del proceso** y no es comparable con nada externo — ni con otra máquina, ni con un
timestamp de la cadena. Si en Sprint 1 sólo se graba `t_mono`, en Sprint 4 no hay forma de calcular
el retraso contra la cadena: el dato necesario para el gate no existirá, y habrá que recapturar
semanas de eventos.

Y al revés: guardar sólo el reloj de pared deja las mediciones de intervalo a merced de los saltos
de NTP, que son de decenas o cientos de milisegundos — el mismo orden de magnitud que todo lo que
intentamos medir.

Hay un tercer problema en el otro extremo de la comparación. `blockTime` de Solana **lo reporta el
validador**, tiene granularidad de segundo y no es una referencia fina. Usarlo como cero para medir
retrasos de 200 ms es medir con una regla cuya menor división es cinco veces mayor que la magnitud
medida.

## Decisión

1. **Cada evento graba los dos relojes:** `t_mono_ns` para intervalos dentro del proceso, y
   `t_wall_ns` en UTC para cualquier comparación con el exterior. No son redundantes: son
   instrumentos distintos para preguntas distintas.
2. **Se graba también la calidad del reloj de pared**: `clock_offset_ms` frente a NTP, junto al
   evento. Sin esa cifra, un retraso medido no tiene barra de error, y un gate sin barra de error no
   es un gate.
3. **La referencia temporal fina es el slot, no `blockTime`.** El retraso de detección se mide contra
   la llegada de slots de nuestro propio `slotSubscribe`, que da una referencia local de la misma
   resolución que el fenómeno (~400 ms de slot). Se graba `slot` cuando esté disponible.
4. El cliente SNTP es de stdlib y corre fuera del event loop; si falla, `clock_offset_ms` es `None` —
   nunca un cero que finja calibración.

## Consecuencias

- El esquema de Sprint 1 lleva tres campos de reloj desde el primer evento. Cuestan bytes; recapturar
  siete semanas de datos costaría siete semanas.
- Sprint 4 puede calcular su distribución de retraso (p50/p90/p99) sobre datos ya recogidos, en lugar
  de empezar a recoger entonces.
- **Lo que empeora:** hay que correr un cliente NTP y vigilar su salud, una pieza móvil más.
