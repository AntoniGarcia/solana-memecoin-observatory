"""Capa RPC: limitador de caudal, contable de créditos y cliente JSON-RPC.

Todo lo de aquí es **etapa templada** (ADR-0004): hace red, no puede garantizar latencia y por
tanto nunca vive en el event loop del camino crítico.
"""
