# ADR-0011 — Entorno Docker y cadena de suministro

- **Estado:** aceptado
- **Fecha:** 2026-08-21
- **Revisa:** ARQUITECTURA.md §3 (stack), §4 Sprint 0, §5.3 (seguridad), §7.1 (custodia)
- **Impacto:** Sprint 0

## Contexto

§4 Sprint 0 arranca directamente sobre un VPS Hetzner con systemd, usuario sin root y `ufw`. §5.3
establece una regla que califica de innegociable: *"desarrolla en una VM o contenedor desechable, sin
acceso a tus claves SSH, `~/.aws`, tokens de GitHub ni perfiles de navegador"*.

La máquina de desarrollo es un Windows 11 que **sí** contiene todo eso.

## Problema

Tres desajustes entre el plan y la realidad de la máquina:

**1. La regla de §5.3 no se cumple sola.** Está redactada para el caso "voy a clonar un repo ajeno",
pero el vector no es el repo: es **cualquier código que se ejecute durante una instalación**. Un
`pip install` ejecuta código arbitrario de terceros con nuestros permisos, y §5.3 documenta que hasta
`@solana/web3.js`, el paquete oficial con 50M+ descargas, estuvo comprometido cinco horas y media
(CVE-2024-54134). El riesgo no viene de clonar; viene de instalar. Escribir nosotros el código no nos
exime.

**2. Windows como entorno de desarrollo y Linux+systemd como destino.** Si el código de aplicación
llama a systemd o journald directamente, sólo se puede probar en producción — y el simulacro de fallo
de §4 Sprint 7 (matar el proceso con una posición abierta) deja de ser ensayable en local.

**3. §5.3 da una checklist para auditar repos ajenos pero ninguna para nuestro propio árbol de
dependencias**, que es el que efectivamente vamos a ejecutar cada día.

## Decisión

1. **El código de aplicación no contiene ninguna suposición de systemd ni journald.** Emite JSON
   estructurado a stdout y el supervisor decide qué hacer: Docker en desarrollo, systemd en
   producción. Las unidades de systemd viven en `deploy/`, fuera del paquete.
2. **Desarrollo dentro de un contenedor Linux que no monta credenciales del host.** Único volumen:
   `./data`. Sin claves SSH, sin tokens, sin perfiles de navegador — que es literalmente lo que pide
   §5.3, cumplido por construcción y no por disciplina.
3. **Usuario no-root dentro del contenedor**, alineado con §4 Sprint 0.
4. **Árbol de dependencias deliberadamente mínimo.** Config (`tomllib`), logging JSON y cliente SNTP
   se implementan con stdlib. Tres dependencias de runtime: `websockets`, `pyarrow`, `httpx`. Cada
   dependencia nueva exige justificación explícita: es superficie de ataque, no una comodidad.
5. **`uv` con `uv.lock` hash-pinned**, `pip-audit` en el flujo de trabajo, y `scripts/check_supply_chain.sh`
   que aplica la checklist de §5.3 **a nuestro propio repo**, incluida la detección de Unicode
   invisible en ficheros de instrucciones para asistentes de IA — el vector TrapDoor que §5.3 describe
   contra `.cursorrules` y `CLAUDE.md`.
6. **Python 3.12 en el contenedor como runtime de referencia**, que es el que se despliega. El
   paquete declara `requires-python = ">=3.12"` y no una horquilla cerrada: las tres
   dependencias del Sprint 1 (`websockets`, `pyarrow`, `httpx`) tienen wheels para 3.13 —
   verificado en el host, no supuesto—, así que cerrar la versión ahora sería restringir por un
   problema que todavía no existe. **El gate de wheels se aplica cuando entren `solders` y
   `solana-py` en el Sprint 2**: ahí sí se verifica 3.13 antes de moverse, y hasta entonces el
   contenedor manda.

## Consecuencias

- Se puede empezar hoy, sin esperar a que exista el VPS, y el despliegue posterior es copiar unidades
  de systemd que ya están escritas.
- El simulacro de fallo de Sprint 7 se puede ensayar en local matando el contenedor.
- Cumplimiento verificable de §5.3 en una máquina que contiene las credenciales del usuario.
- **Lo que empeora:** una capa de indirección en desarrollo (los comandos van dentro de `docker
  compose`), y el arranque en frío del contenedor es más lento que un `venv` nativo.
