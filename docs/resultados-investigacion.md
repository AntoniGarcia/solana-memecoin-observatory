# Resultados de la Investigación Empírica (agosto – diciembre 2026)

> **Veredicto final:** La ingeniería de captura, filtrado y simulación contrafactual funcionó de forma estable 24/7 a coste **\$0/mes** (98–100% de cobertura horaria y ~40% del tier gratuito de Helius). Sin embargo, **ninguna estrategia de compra de lanzamientos nuevos en Pump.fun resultó viable con dinero real**: tras 3 semanas prospectivas consecutivas (20 días, más de 5,400 operaciones cerradas con costes reales), todos los brazos terminaron con expectativa negativa (`EV` neto negativo y `Profit Factor < 1.0`). Por los criterios de validación de [ARQUITECTURA.md](../ARQUITECTURA.md) (§8.3–§8.4), **nunca se activó capital real**.

---

## 1. Alcance y Volumen de Datos Recolectados

El observatorio operó en dos fases principales (primero en local y luego 24/7 en Oracle Cloud Always Free ARM `VM.Standard.A1.Flex`, 2 OCPU / 6 GB RAM):

| Fase | Ventana temporal | Volumen capturado | Cobertura / Calidad |
|:---|:---|:---|:---|
| **Fase 1 (local)** | 21 ago – 6 oct 2026 | **189,120** mints únicos · **1,001,446** lecturas de curva (`1.46 GB`) | 0 líneas corruptas · 0 `queue_drop` |
| **Fase 2 (Oracle v1)** | 6 oct – 2 nov 2026 | **692,588** lanzamientos · **5,448,003** lecturas · **26,872** migraciones | **651 / 653 h** válidas (**99.7%**) |
| **Fase 3 (Oracle v2 prospectiva)** | 26 nov – 17 dic 2026 (20 días) | **>180,000** lanzamientos · **3 bloques semanales** completos | **481 / 486 h** válidas (**99.0%**, 295/295 tras parche 4-dic) · 0 alertas activas |
| **Estudio de wallets** | Ago – dic 2026 | **10 wallets** · **172,845** transacciones completas | 0/10 elegibles bajo política conservadora |
| **Noticias / mercado** | Sep – dic 2026 | **>18,700** observaciones · **>30,300** snapshots DEX | 0 señales elegibles de noticias editoriales |

Consumo de créditos RPC en fase v2: **~12,800–13,500 créditos/día** (~395,000/mes, **<40%** del límite gratuito mensual de 1,000,000 créditos de Helius).

---

## 2. Hallazgos de Microestructura en Pump.fun

1. **Señales gratuitas en `t = 0` (evaluadas *walk-forward* sobre 189,120 lanzamientos):**
   - **Creadores reincidentes fallidos** (`≥ 3` lanzamientos previos con `0` graduaciones): representan **41.7%** de los lanzamientos y sólo gradúan al **0.65%**.
   - **Dominios clonadores de metadata** (`metadata.j7tracker.io`, `meta.uxento.io`, `m.rapidlaunch.io`): suman **>30%** del flujo con tasas de graduación de **0.96%–1.28%**.
   - **Modo Mayhem (`is_mayhem_mode = true`)**: altera las reservas virtuales iniciales fuera del estándar de 30 SOL.
   - El prefiltro causal en memoria (`src/memecoin/filters/prefilter.py`) descartó el **75.3%** del ruido a coste cero (0 ms, 0 créditos RPC).
2. **Lift real de metadatos (sin traducirse en EV positivo):**
   - Tasa base de graduación a 24 h: **2.34%**.
   - Con **Telegram**: **8.33%** (lift **3.7×**). Con **Telegram + X + Web**: **12.57%** (lift **5.6×**).
   - Pese al lift en probabilidad de graduación, **el retorno neto después de comisiones y slippage siguió siendo negativo**, porque la gran mayoría de los tokens que no gradúan devuelven la curva al piso virtual de 30 SOL en pocos bloques.
3. **Deriva de protocolo en cadena (27 nov 2026):**
   - Pump.fun amplió la cuenta `BondingCurve` de `166` a **`206` bytes** (+40 bytes finales: `u64` + `Pubkey`). Al guardar `raw.account` íntegro en JSONL, no se perdió ningún dato; se actualizó `KNOWN_CURVE_LENGTHS` en `src/memecoin/tracking/curve.py` y se regeneraron los reportes sin pérdida.

---

## 3. Resultados Prospectivos v2 (20 Días Fuera de Muestra)

Todos los bloques simulan una cartera continua de **1.0 SOL** (`0.01 SOL`/operación, hasta 5 posiciones simultáneas), con redención contrafactual AMM exacta (`quote_buy` / `quote_sell`), comisiones de protocolo (**125 bps/lado**), ejecución adversa (**100 bps/lado**) y comisiones de red (**5,000 lamports/lado**).

### 3.1 Tres semanas prospectivas consecutivas (`26 nov → 17 dic 2026`)

| Bloque semanal (UTC) | Horas válidas | `onchain` (salida fija) | `onchain_dynamic_v2` (50% @ 2× + trailing 20% + SL -35%) | `selective_v2` (prefiltro + TG / creador probado) | `control` |
|:---|:---:|:---|:---|:---|:---|
| **Semana 1** (`26 nov 18:00 → 3 dic 18:00`) | 165 / 168 | 850 cerr. · 4.2% win · **-0.9805 SOL** | 925 cerr. · 4.8% win · **-0.9903 SOL** | 643 cerr. · 9.5% win · **-0.7501 SOL** | 11 cerr. · 0% win · -0.0138 SOL |
| **Semana 2** (`3 dic 18:00 → 10 dic 18:00`) | 166 / 168 | 1,149 cerr. · 5.9% win · **-0.8673 SOL** | 1,174 cerr. · 7.5% win · **-0.5174 SOL** | 800 cerr. · 9.2% win · **-0.4661 SOL** | 16 cerr. · 12.5% win · -0.0032 SOL |
| **Semana 3** (`10 dic 18:00 → 17 dic 00:00`) | 150 / 150 | 1,141 cerr. · 7.4% win · **-0.9117 SOL** | 1,181 cerr. · 8.6% win · **-0.6586 SOL** | 770 cerr. · 12.3% win · **-0.4743 SOL** | 20 cerr. · 0% win · -0.0475 SOL |
| **Acumulado 20 días** | **481 / 486 (99.0%)** | **3,140 cerr. · 6.0% win · -2.7595 SOL** | **3,280 cerr. · 7.1% win · -2.1663 SOL** | **2,213 cerr. · 10.4% win · -1.6905 SOL** | **47 cerr. · 4.3% win · -0.0645 SOL** |

- `open_unobservable` en `onchain_dynamic_v2` y `selective_v2`: **0** en las tres semanas (el simulador cerró el 100% de las posiciones sin bloqueos de cartera).
- La salida dinámica v2 y el embudo selectivo redujeron las pérdidas respecto al baseline de salida fija, pero **ninguna semana ni ningún brazo alcanzó rentabilidad positiva**.

### 3.2 Cohortes alternativas evaluadas en fase prospectiva (entrada `t15s` y flujo de órdenes)

| Cohorte evaluada | Operaciones (`n`) | Win rate | EV neto / trade | Profit Factor (`PF`) |
|:---|---:|---:|---:|---:|
| Prefiltro + Telegram (`t15s`) | 474 | 9.1% | -10.3% | 0.23 |
| Prefiltro + Telegram + X + Web (`t15s`) | 373 | 9.7% | -11.3% | 0.23 |
| Prefiltro + Telegram + Screening v2 PASS (`t15s`) | 313 | 6.7% | -9.4% | 0.19 |
| Creador probado (`≥1` grad previa y tasa `≥10%`) | 301 | 10.3% | -14.2% | 0.36 |
| Screening v2 PASS | 1,390 | 5.1% | -10.0% | 0.22 |
| Flujo real `t15s → t30s` ≥ +2 SOL | 47 | 17.0% | -17.8% | 0.43 |
| Flujo real `t15s → t30s` ≥ +5 SOL | 23 | 13.0% | -16.1% | 0.52 |
| Momentum `t1m → t5m` ≥ +15 SOL | 97 | 21.6% | -33.4% | 0.36 |

Exigir flujo de compra real eleva el *win rate* (hasta 21.6%), pero empeora el EV porque la entrada ocurre más arriba en la curva (menor recorrido hasta la graduación y caídas más bruscas hasta el piso de 30 SOL en el 78–83% perdedor).

---

## 4. Auditoría del Módulo de Wallets

De las 10 wallets auditadas (172,845 transacciones completas tras re-decodificación con routers DEX):
- **0 / 10** cumplieron los criterios conservadores de elegibilidad (`SelectionPolicy`).
- Las dos wallets más consistentes (`56e2Pjx…` con `+385.3 SOL` en `12,077` ciclos y `64hP97…` con `+109.8 SOL` en `9,775` ciclos) presentan una **ventaja sobre volumen negociado de sólo `+1.00%` a `+2.75%`**, con mediana por operación negativa (`-4.5%` a `-10.5%`) y un 21–34% de operaciones cerradas en menos de 60 s.
- Esa ventaja responde a **velocidad y coste de ejecución** (infraestructura de baja latencia), no a una señal replicable mediante polling ni con costes retail (~4.5% ida y vuelta en curva inicial).

---

## 5. Conclusiones y Cierre del Proyecto

1. **Hipótesis descartada con rigor empírico:** Comprar lanzamientos recientes de Pump.fun usando señales públicas (metadatos, reputación de creador, distribución de holders o impulso temprano en curva) es estructuralmente negativo para un participante retail.
2. **Valor del método:** La arquitectura de validación previa a capital real evitó pérdidas reales, detectó 7 defectos de medición/simulación y una deriva de protocolo en cadena, y entregó evidencia reproducible a coste \$0.
3. **Lección para futuros trabajos:** Si se busca ventaja algorítmica con capital retail, el mismo rigor de datos y simulación debe aplicarse a mercados con **fricción órdenes de magnitud menor** (tokens ya graduados con liquidez profunda y horizontes de horas/días, o mercados líquidos spot/perpetuos donde las comisiones sean ~0.05% en lugar de 4–6%).
