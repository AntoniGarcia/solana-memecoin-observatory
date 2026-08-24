# ADR-0004 — El screening on-chain sale del camino crítico

- **Estado:** aceptado
- **Fecha:** 2026-08-21
- **Revisa:** ARQUITECTURA.md §2.1 (diagrama del plano rápido), §4 Sprint 2
- **Impacto:** Sprints 1–2

## Contexto

§2.1 define el plano rápido con un **presupuesto de latencia < 300 ms** y coloca dentro de él, en
serie, el FILTRO 1 con tres llamadas RPC: `getAccountInfo`, `getTokenLargestAccounts` y
`getMultipleAccounts`. §3 fija el RPC en **Helius Free: 1M créditos, 10 RPS**.

## Problema

Hay una contradicción interna y un techo de throughput, y ninguno de los dos se resuelve afinando
código.

**La contradicción:** el presupuesto declarado del plano rápido es < 300 ms, pero la métrica de
aceptación que el propio §4 Sprint 2 fija para ese mismo filtro es **p95 < 400 ms**. El criterio de
éxito del sprint viola el presupuesto de la arquitectura. Uno de los dos números está mal, y como
están en secciones distintas nadie los ve juntos.

**El techo:** 3 llamadas por token contra un límite de 10 RPS da

```
10 RPS ÷ 3 llamadas/token ≈ 3,3 tokens/segundo
```

En una avalancha de lanzamientos —justo el escenario que §2.2 usa para justificar la cola
drop-oldest— el screening se convierte en el cuello de botella. Y como está *dentro* del camino
crítico, no se limita a ir lento: **bloquea la ingesta**, con lo que se descartan tokens frescos por
esperar a llamadas RPC de tokens anteriores. El diseño acaba tirando exactamente los datos que la
cola acotada existe para proteger.

Nada de esto se arregla con más concurrencia: 10 RPS es una cuota del proveedor, no una limitación
de nuestro código.

## Decisión

**Pipeline de dos etapas con presupuestos separados**, aplicando al screening el mismo principio que
§2.1 ya aplica al plano lento: lo que no puede garantizar latencia, no está en el camino crítico.

- **Etapa A — caliente.** Dentro del event loop, **sin red**: parseo y filtro de metadata. Presupuesto
  real de microsegundos. Es lo único que ve el flujo completo de eventos.
- **Etapa B — templada.** Pool de workers acotado detrás de un **token-bucket dimensionado a la cuota
  RPS**, con cola y política de descarte propias. Hace el screening on-chain. Su latencia se **mide y
  se registra**; no se presupuesta, porque depende de un tercero.

La etapa B nunca bloquea a la A. Un atasco en B se traduce en screenings retrasados o descartados
—con contador visible— pero jamás en eventos de ingesta perdidos.

## Consecuencias

- Desaparece la contradicción 300 ms / 400 ms: son dos presupuestos distintos para dos etapas
  distintas, y cada uno se mide contra su propia métrica.
- El límite de 10 RPS pasa de ser un fallo del sistema a ser un parámetro de configuración.
- La latencia de screening se convierte en un dato del registro contrafactual, que es lo que
  Sprint 4 necesita para decidir si hace falta gRPC de pago (§6.2).
- **Lo que empeora:** la decisión de compra ya no puede depender del screening on-chain si se quiere
  actuar rápido, porque el resultado puede llegar tarde. Es una restricción real que Sprint 5 tendrá
  que asumir en el diseño de la política — y encaja con [ADR-0002](0002-reglas-duras-son-hipotesis.md)
  y [ADR-0003](0003-concentracion-holders-checkpoints.md), que ya sacan esas señales de la entrada.
