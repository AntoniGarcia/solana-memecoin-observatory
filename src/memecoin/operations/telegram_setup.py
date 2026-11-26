"""Asistente local: el token se escribe con entrada oculta, nunca como argumento."""

import argparse
import asyncio
import getpass
import json
import os
import sys
from dataclasses import replace
from pathlib import Path

import httpx

from ..config import HealthConfig, load_config, load_env_file
from .telegram import Outbox, send

KEYS = (
    "MEMECOIN__HEALTH__TELEGRAM_BOT_TOKEN",
    "MEMECOIN__HEALTH__TELEGRAM_CHAT_ID",
    "MEMECOIN__HEALTH__TELEGRAM_ENABLED",
)


def save_settings(path, token, chat):
    if any(c in token + chat for c in "\r\n") or not chat.isdecimal() or ":" not in token:
        raise ValueError("token o chat privado inválido")
    path = Path(path)
    lines = path.read_text(encoding="utf-8-sig").splitlines() if path.exists() else []
    lines = [line for line in lines if line.partition("=")[0].strip() not in KEYS]
    lines.extend(f"{key}={value}" for key, value in zip(KEYS, (token, chat, "true"), strict=True))
    temporary = path.with_name(path.name + f".{os.getpid()}.tmp")
    try:
        with temporary.open("w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


async def setup(path):
    if not sys.stdin.isatty():
        raise ValueError("ejecutar en una terminal interactiva para ocultar el token")
    token = getpass.getpass("Token de BotFather (entrada oculta): ").strip()
    if ":" not in token or any(c.isspace() for c in token):
        raise ValueError("formato de token inválido")
    async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
        base = f"https://api.telegram.org/bot{token}"
        me = await client.post(base + "/getMe")
        if me.status_code != 200 or me.json().get("ok") is not True:
            raise ValueError("Telegram no aceptó el token")
        print("Bot verificado. Abre su chat privado y pulsa Iniciar (/start).")
        input("Pulsa Enter después de hacerlo: ")
        response = await client.post(base + "/getUpdates", json={"timeout": 0, "limit": 100})
        body = response.json()
        if response.status_code != 200 or body.get("ok") is not True:
            raise ValueError("no se pudo consultar el chat; usa un bot dedicado sin webhook")
        chats = {
            str(u["message"]["chat"]["id"])
            for u in body.get("result", [])
            if u.get("message", {}).get("chat", {}).get("type") == "private"
        }
        if not chats:
            raise ValueError("no aparece /start en un chat privado; envíalo y ejecuta de nuevo")
        print("Chats privados disponibles: " + ", ".join(sorted(chats)))
        print("Al elegir tu chat se activan avisos de fallos y recuperación y se envía una prueba.")
        chat = input("Escribe el ID de TU chat de la lista: ").strip()
        if chat not in chats:
            raise ValueError("elige un chat de la lista")
        cfg = replace(
            HealthConfig(), telegram_enabled=True, telegram_bot_token=token, telegram_chat_id=chat
        )
        result = await send(
            client, cfg, "Memecoin: prueba de avisos recibida. No se ejecutan compras."
        )
        if result.status != "sent":
            raise ValueError("no se confirmó el envío; configuración sin modificar")
        save_settings(path, token, chat)
        Outbox("data/operations/telegram.sqlite3").retry_blocked()
        # Review reloads only these notification settings on its next cycle.
        print("Guardado. El monitor cargará Telegram en el próximo ciclo (aprox. un minuto).")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("command", choices=("setup", "status", "test"))
    ap.add_argument("--env-file", default=".env")
    args = ap.parse_args(argv)
    try:
        if args.command == "setup":
            asyncio.run(setup(args.env_file))
        else:
            load_env_file(args.env_file)
            cfg = load_config().health
            if args.command == "status":
                print(
                    json.dumps(
                        {
                            "enabled": cfg.telegram_enabled,
                            "token_present": bool(cfg.telegram_bot_token),
                            "chat_present": bool(cfg.telegram_chat_id),
                        }
                    )
                )
            else:

                async def test():
                    async with httpx.AsyncClient(timeout=15) as client:
                        result = await send(client, cfg, "Memecoin: prueba de avisos del sistema.")
                        print(json.dumps({"status": result.status}))

                asyncio.run(test())
    except Exception as exc:
        # Never include HTTP exceptions or response bodies: their URL contains the token.
        print(
            json.dumps(
                {
                    "status": "error",
                    "type": type(exc).__name__,
                    "detail": str(exc)
                    if isinstance(exc, ValueError) and not isinstance(exc, httpx.HTTPError)
                    else "Revisar conexión o acceso local.",
                }
            )
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
