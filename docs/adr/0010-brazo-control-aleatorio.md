# ADR-0010 — Brazo de control aleatorio

- **Estado:** aceptado
- **Fecha:** 2026-08-21
- **Revisa:** ARQUITECTURA.md §4 Sprints 3, 5 y 6; §8.3
- **Impacto:** Sprints 5–6

## Contexto

§4 Sprint 3 construye el registro contrafactual —una fila por candidato, se opere o no, con su serie
de precios— y lo llama, con razón, el activo real del proyecto. §4 Sprint 3 pide además un dashboard
con *"tasa de graduación de aceptados vs rechazados"*.

## Problema

Esa comparación es necesaria pero **no aísla lo que se quiere medir**, y §8.3 no la exige de forma que
lo haga.

Comparar aceptados contra rechazados mezcla dos efectos: el poder del **filtro** para elegir tokens, y
el poder de la **política de salida** para extraer beneficio de cualquier token. §8.2 demuestra que la
salida es enorme por sí sola — la misma población pasa de EV −0,728 a +0,125 sólo cambiando la
política de salida. Con un efecto de esa magnitud, un sistema con un filtro completamente inútil puede
mostrar un EV positivo respetable y presentarlo como validación del filtro.

Los ocho criterios del gate de §8.3 son todos **absolutos**: EV > 0, PF > 1,3, drawdown < 25%. Ninguno
pregunta *"¿mejor que qué?"*. Un filtro sin poder discriminante puede pasar los ocho.

Y hay una asimetría de coste que lo hace decisivo: si el filtro no aporta nada, todo el trabajo de los
Sprints 2–4 —screening on-chain, créditos RPC, reglas duras, copy-trading— es coste puro que se podría
haber ahorrado. Esa es una conclusión que conviene poder alcanzar **en la semana 6**, no nunca.

Esto se agrava con [ADR-0002](0002-reglas-duras-son-hipotesis.md): si las reglas duras resultan ser
constantes dentro de pump.fun, el filtro efectivo es mucho más débil de lo que el diseño cree, y sin
brazo de control no habría forma de notarlo desde los resultados.

## Decisión

**El arnés de replay ejecuta siempre un brazo de control aleatorio en paralelo.**

1. **Política de control:** comprar **al azar** entre todos los candidatos vistos, con la **misma**
   política de salida, el **mismo** sizing y el **mismo** modelo de fill con latencia
   ([ADR-0005](0005-fill-con-latencia-medida.md)). Lo único distinto es la selección.
2. **Semilla fija y registrada**, para que el control sea reproducible como cualquier otra ejecución
   ([ADR-0007](0007-arnes-replay-determinista.md)).
3. **Todo informe muestra ambos brazos** y, sobre todo, el **IC de la diferencia** — no dos números
   sueltos que el lector compara a ojo.
4. **Criterio añadido al gate de §8.3:** el brazo filtrado debe batir al aleatorio con un IC de la
   diferencia que **excluya el cero**. Si no lo hace, el filtro no tiene edge, por bueno que sea su
   PnL absoluto.
5. Varias semillas de control para separar el efecto del filtro de la varianza del propio muestreo.

## Consecuencias

- Coste de implementación ~nulo: es la misma maquinaria con otra función de selección.
- Permite responder en la semana 6 a la pregunta que de otro modo quedaría sin respuesta: *¿el filtro
  aporta algo, o todo el EV viene de la salida?*
- Si el control gana, es una mala noticia barata y temprana — el mejor tipo de mala noticia.
- **Lo que empeora:** añade un criterio más al gate, y es un criterio que muchos sistemas reales no
  pasarían.
