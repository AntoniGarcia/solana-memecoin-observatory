# ADR-0002 — Las reglas duras pueden ser constantes dentro del universo pump.fun

- **Estado:** aceptado
- **Fecha:** 2026-08-21
- **Revisa:** ARQUITECTURA.md §1.1 (veredicto ejecutivo), §4 Sprint 2 (reglas duras v1)
- **Impacto:** Sprint 2

## Contexto

§1.1 apoya toda la reorientación del sistema en un dato: SolRugDetector, con reglas heurísticas sin
ML, logra precisión 100% / recall 93,16% / **F1 96,46%** sobre 100.063 tokens, batiendo a las
herramientas comerciales. De ahí sale la conclusión que gobierna el diseño: *"unas reglas bien
escritas te dan el 95% del beneficio del filtro de seguridad"*.

§4 Sprint 2 traduce eso a reglas concretas: `mintAuthority is None`, `freezeAuthority is None`, sin
`permanentDelegate`, sin `transferFeeConfig`, sin `defaultAccountState=frozen`, sin `nonTransferable`.

## Problema

**La población de medida y la población de uso no son la misma.**

SolRugDetector se midió sobre tokens de *toda* Solana, donde esos campos varían porque los emisores
son distintos y cada uno configura su mint como quiere. Nuestro feed viene de una sola fuente: todos
los tokens de pump.fun los acuña **el mismo programa fábrica**, con la misma configuración de
autoridades y el mismo ciclo de vida.

Una feature con varianza ≈ 0 en la población de uso aporta ≈ 0 bits de información, **por muy alto
que sea su F1 en otra población**. Si el 100% de los tokens de pump.fun tiene `freezeAuthority`
nula, la regla "descarta si `freezeAuthority` no es nula" no descarta nada: no es un filtro, es una
tautología que cuesta una llamada RPC.

El riesgo real no es que la regla falle. Es que **parezca que funciona**. Un filtro que acepta el
100% de los candidatos produce métricas de aceptación impecables y cero poder discriminante, y eso
no se detecta mirando la tasa de aciertos — sólo mirando la varianza de la feature. Es el tipo de
error que sobrevive ocho semanas sin que nadie lo note, y que después contamina cada conclusión
construida encima.

Hay un agravante de calendario: §4 Sprint 5 usa `reglas_duras_ok` como primer término de la regla de
decisión v1. Si ese término es constante, la regla efectiva es sólo `tiene_telegram`, pero el informe
de Sprint 6 dirá que se validó una conjunción de cuatro condiciones.

## Decisión

**Toda regla dura es una hipótesis a medir, no un cimiento.**

1. Sprint 2 calcula, para **cada** feature de la regla, su distribución empírica sobre nuestra
   población observada y su lift contra la etiqueta de resultado.
2. Feature cuya clase minoritaria sea **< 1%** de la población se **degrada de filtro a aserción de
   sanidad**: se sigue evaluando y registrando, pero si alguna vez dispara se emite **alerta** — es
   señal de que cambió el protocolo o de que entró un token que no viene de la fábrica esperada, no
   una decisión de trading.
3. Ninguna regla entra en la política de decisión sin lift medido **sobre nuestros propios datos**.
4. La señal discriminante dentro de pump.fun habrá que buscarla donde sí hay varianza: metadata
   (Telegram, §1.2, HR 5,40), historial del creador, y dinámica de las primeras operaciones.

## Consecuencias

- Sprint 2 deja de ser *"implementar las reglas"* y pasa a ser *"medir cuáles de las reglas
  informan"*. Mismo esfuerzo, conclusión distinta.
- Es posible que el resultado sea que **ninguna** regla on-chain discrimina dentro de pump.fun. Sería
  un hallazgo valioso y barato, y redirigiría el esfuerzo hacia metadata y dinámica temprana.
- **Lo que empeora:** perdemos el respaldo retórico de un F1 de 96,46% publicado, y hay que
  sustituirlo por nuestras propias mediciones, que serán más modestas y más ruidosas.
- Esto **no invalida** §1.1 para el universo general de Solana. Acota su alcance a nuestra población,
  que es lo único que el sistema va a ver.
