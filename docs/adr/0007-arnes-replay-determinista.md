# ADR-0007 — Arnés de replay determinista desde el día 1

- **Estado:** aceptado
- **Fecha:** 2026-08-21
- **Revisa:** ARQUITECTURA.md §4 Sprints 1, 5, 6
- **Impacto:** Sprint 1 (se construye), Sprints 5–7 (se cobra)

## Contexto

§4 Sprint 5 exige barrer el timeout de posición (*"empieza en 10 minutos y barre 3/10/30 min sobre
tus propios datos"*). §4 Sprint 6 exige comparar políticas de salida, etiquetar con triple barrera y
enfrentar un LightGBM contra la regla determinista. §8.2 compara cinco políticas de salida distintas
sobre la misma población.

Todo eso son **evaluaciones repetidas de políticas distintas sobre los mismos datos**.

## Problema

El documento describe qué comparaciones hacer, pero no la pieza que las hace posibles.

Un barrido de políticas no se puede ejecutar contra un feed en vivo: los eventos pasan una sola vez y
no vuelven. Y si la lógica de decisión está entretejida con el cliente WebSocket, la cola y el
escritor —que es lo natural si nadie lo impide—, entonces evaluar una política alternativa exige
*reimplementarla* fuera del runner. A partir de ahí, cada resultado de Sprint 6 se obtiene con un
código distinto del que corre en producción, y ya no se está midiendo el sistema: se está midiendo
una reconstrucción del sistema hecha a mano cinco semanas después.

Ese es el fallo silencioso clásico de los backtests. No produce un error, produce números que no
corresponden a nada ejecutable.

El coste de arreglarlo crece con el tiempo. En Sprint 1, con el runner recién escrito, es una
decisión de estructura y cuesta horas. En Sprint 5, con la lógica ya enredada, es una reescritura.

## Decisión

**Desde Sprint 1, el pipeline son funciones puras sobre un stream de eventos:**

```
events → features → policy → posiciones simuladas
```

1. **El runner en vivo y el de replay alimentan el mismo código.** Lo único que cambia es la fuente
   del stream: WebSocket o fichero. Ni una línea de lógica de decisión duplicada.
2. **Nada de I/O, reloj ni aleatoriedad dentro de las funciones puras.** El instante de recepción y
   cualquier semilla aleatoria entran como **parámetros**, tomados del evento registrado. Es lo que
   hace que el replay sea reproducible bit a bit.
3. **Todo evento lleva `schema_version` y `policy_version`.** Sin ellos no se puede saber qué código
   produjo una decisión registrada hace un mes.
4. **Se guarda el payload crudo íntegro** (`raw`). Cualquier campo derivado se recomputa después; un
   campo crudo descartado se perdió para siempre. Durante ocho semanas el esquema va a evolucionar, y
   la capacidad de recalcular features viejas sobre datos viejos es lo que evita reiniciar la captura.
5. **Test permanente:** reproducir el fixture registrado debe dar exactamente los mismos eventos
   derivados. Si ese test se rompe, el replay dejó de ser fiel y cualquier backtest posterior es
   sospechoso.

## Consecuencias

- Sprint 1 escribe más código del estrictamente necesario para "sólo escuchar".
- Sprints 5–7 se abaratan enormemente: barrer timeouts o políticas de salida pasa a ser un bucle
  sobre configuraciones, no un proyecto.
- Habilita el registro de experimentos de [ADR-0008](0008-registro-experimentos-dsr.md) y el brazo de
  control de [ADR-0010](0010-brazo-control-aleatorio.md), que sin arnés no serían practicables.
- **Lo que empeora:** la restricción de pureza es incómoda. Prohíbe atajos cómodos —consultar la red
  desde dentro de la política, mirar el reloj a mitad de una decisión— y hay que sostenerla con
  disciplina cada vez que se añade una feature.
