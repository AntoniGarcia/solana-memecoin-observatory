# Registro de decisiones de arquitectura (ADR)

`ARQUITECTURA.md` es el documento de diseño y **se mantiene intacto** como fuente histórica.
Estos ADR registran las revisiones posteriores: cada uno cita la sección que revisa, el problema
concreto y la decisión que lo sustituye. Cuando el código y `ARQUITECTURA.md` discrepen, **manda el
ADR más reciente sobre esa sección**.

| ADR | Revisa | Título | Sprint |
|:---|:---|:---|:---|
| [0001](0001-presupuesto-creditos-rpc.md) | §3, §6.1 | La aritmética del tier gratuito de Helius no cierra | 1 |
| [0002](0002-reglas-duras-son-hipotesis.md) | §1.1, §4 | Las reglas duras pueden ser constantes en pump.fun | 2 |
| [0003](0003-concentracion-holders-checkpoints.md) | §2.2, §4 | La concentración de holders no es medible en t=0 | 2–3 |
| [0004](0004-screening-fuera-camino-critico.md) | §2.1, §4 | El screening on-chain sale del camino crítico | 1–2 |
| [0005](0005-fill-con-latencia-medida.md) | §4, §8.2 | Fill con latencia medida, no con precio de decisión | 5 |
| [0006](0006-relojes-y-medicion-retraso.md) | §4 | Relojes: monotonic para intervalos, wall para la cadena | 1 |
| [0007](0007-arnes-replay-determinista.md) | §4 | Arnés de replay determinista desde el día 1 | 1 |
| [0008](0008-registro-experimentos-dsr.md) | §8.3 | Registro de experimentos para el Deflated Sharpe Ratio | 6 |
| [0009](0009-gate-medibilidad-robusto.md) | §8.3 | Gate de medibilidad robusto (sustituye la kurtosis dura) | 6 |
| [0010](0010-brazo-control-aleatorio.md) | §8 | Brazo de control aleatorio | 5–6 |
| [0011](0011-entorno-docker-cadena-suministro.md) | §3, §5.3 | Entorno Docker y cadena de suministro | 0 |
| [0012](0012-socials-fuera-del-payload.md) | §2.1, §4 | Los socials pueden no venir en el payload (Filtro 0) | 1 |

## Cómo leerlos

Cinco de estos ADR (0001, 0002, 0003, 0004, 0005) corrigen cosas que **harían fracasar el plan tal
como está escrito**. Cuatro (0006, 0007, 0008, 0010) añaden infraestructura que el plan da por
supuesta pero no construye. Dos (0009, 0011) endurecen criterios que eran frágiles.

El **0012** salió de escribir el extractor de campos, no de leer el documento, y ya está **cerrado
con datos**: el payload de PumpPortal no trae socials (0 de 409 lanzamientos reales), así que el
Filtro 0 de §2.1 no es gratis.

El **0001** tiene medición preliminar: ~38.700 lanzamientos/día ⇒ **~12,8× por encima** del tier
gratuito de Helius. Se confirma con las 24 h de captura.

El **0003** quedó confirmado el 2026-08-24 por una vía que no esperábamos. Argumentaba que la
concentración no es medible en t=0 por razones estadísticas; resultó que en t=0 **el nodo RPC ni
siquiera tiene la cuenta todavía** —el WebSocket va por delante del estado on-chain— y el screening
inmediato falla el 100% de las veces. Dos motivos independientes, una sola corrección: diferirlo.
El detalle y la aritmética de créditos que se sigue están al final del [0001](0001-presupuesto-creditos-rpc.md).

Los que afectan al código del Sprint 1 son **0001, 0004, 0006, 0007, 0011 y 0012**.
