"""Sistema de observación y trading de memecoins en Solana.

Sprint 1 — "el oído": escucha lanzamientos, aplica el filtro de metadata y registra
absolutamente todo lo que ve. No firma nada, no toca una wallet, no ejecuta.

La organización del paquete sigue el principio de ARQUITECTURA.md §2.1 (dos planos con
presupuestos de latencia separados) y la restricción de pureza de ADR-0007: la lógica de
derivación de eventos son funciones puras, sin red ni reloj propio, para que el runner en
vivo y el de replay compartan exactamente el mismo código.
"""

__version__ = "0.1.0"
