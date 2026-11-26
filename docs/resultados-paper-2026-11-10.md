# Resultados de simulación · 10 de noviembre de 2026

**Conclusión:** el filtro en cadena permitió simular entradas, pero las 11 operaciones cerradas de esta variante perdieron después de los costes modelados. No hay evidencia para invertir dinero real. Las posiciones sin salida observable impiden conocer el resultado total realizado.

**Fuente:** eventos crudos registrados por la instancia `memecoin-research` e informes horarios de cobertura. Fechas de 2026 en UTC; fin de cada intervalo excluido. La prueba es retrospectiva: al diseñarla ya se conocían los conteos de señales del último tramo. Los precios de ese tramo no se usaron para ajustar reglas. La primera prueba prospectiva fijada de antemano comienza el 11 de noviembre.

| Periodo UTC | Variante | Señales | Entradas | Cerradas | Ganadoras | Sin salida | Neto cerrado (SOL) | Neto si abiertas valen cero (SOL) |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| 6 oct 12:00 – 3 nov 15:00 | En cadena | 62 | 13 | 8 | 0 | 5 | -0.031015 | -0.081040 |
| 6 oct 12:00 – 3 nov 15:00 | Referencia | 139 | 6 | 1 | 0 | 5 | -0.001220 | -0.051245 |
| 3 nov 15:00 – 10 nov 15:00 | En cadena | 16 | 8 | 3 | 0 | 5 | -0.009235 | -0.059260 |
| 3 nov 15:00 – 10 nov 15:00 | Referencia | 21 | 6 | 1 | 0 | 5 | -0.000459 | -0.050484 |

Cada variante empieza cada periodo con 1 SOL simulado. El capital es continuo dentro del periodo, sin reinicios horarios. No sumar los porcentajes como si fueran una sola cartera. Las posiciones sin salida mantienen ocupado el capital y una de las cinco plazas: en la semana esto impidió 8 entradas adicionales de la variante en cadena. La cota de pérdida total de esas posiciones es un escenario conservador, no una venta observada. La estrategia original (filtros conjuntos, con o sin noticias) no registró entradas en las horas incluidas.

## Cómo se calculó

- **Universo:** lanzamientos observados con decisión de screening. La variante en cadena usa el primer PASS; la referencia es una muestra determinista del 0,75 % de tokens con PASS o FAIL, identificada antes de mirar su resultado. No es un emparejamiento por hora o liquidez.
- **Cobertura:** 671 de 675 horas anteriores y 168 de 168 horas posteriores fueron admitidas por los controles de cobertura. En el tramo anterior, de 130 mints con PASS se omitieron 68 porque no había un lanzamiento inequívoco y vigente al decidir. Evitamos nuevas entradas en los márgenes sin tiempo para observar la salida.
- **Ejecución:** 0,01 SOL por entrada, 5 posiciones simultáneas, latencia de 3 s; primera observación dentro de 120 s de la hora objetivo. Salida objetivo 15 minutos después de la entrada más latencia. Compra y venta simuladas con las reservas de la curva, redondeo adverso, 125 puntos básicos de comisión más la comisión declarada del creador cuando está disponible, 100 puntos básicos de ejecución adversa y 5.000 lamports de red por lado. Son supuestos, no fills ni tarifas verificadas de cada transacción.
- **Procedencia:** se volvieron a decodificar las cuentas originales de 115 y 166 bytes según el [IDL público de Pump](https://github.com/pump-fun/pump-public-docs/blob/main/idl/pump.json) y su [regla para SOL](https://github.com/pump-fun/pump-public-docs/blob/main/docs/instructions/COIN_CREATION.md). Se verifican programa, discriminador, formato, moneda, reservas y slot. No se valora una salida posterior a migración con el último precio de la curva. Se mantienen intactos los archivos crudos.
- **Metadatos:** de los 16 PASS de la última semana, 15 quedaron fuera de la muestra social y uno tuvo REJECT al decidir. No se consultaron redes actuales para reconstruir decisiones antiguas. En adelante, un PASS reciente puede activar una consulta social adicional, sujeta a espera, límites y caducidad; la muestra aleatoria continúa separada.
- **Wallets:** la prueba no usa compras de cuentas que aún no cumplen los criterios de selección.

## Seguimiento y reproducción

En Oracle, `paper-week.timer` recalcula cada día las mismas dos carteras desde el **11 nov 00:00 hasta el 18 nov 00:00 UTC**, sin sumar sesiones independientes. Los informes quedan en `data/operations/reports/paper-forward-v1-*.json`. La unidad de simulación tiene la red deshabilitada; no firma ni envía transacciones. El primer corte diario completo corresponde al 12 nov 00:25 UTC (11 nov 18:25 en Ciudad de México), sujeto a disponibilidad de informes horarios.

Desde la raíz del proyecto en el VPS, con su usuario de servicio, por ejemplo:

```bash
.venv/bin/python scripts/paper_evidence.py 2026-11-03T15:00 2026-11-10T15:00 /tmp/paper-week-replay.json
```

Detalle descargado: [periodo anterior](../data/exports/paper-layout-v1-prior.json) y [última semana](../data/exports/paper-layout-v1-week.json). Cada operación conserva mint, hora de señal, entrada, slot y salida cuando se pudo observar.

