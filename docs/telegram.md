# Activar avisos en Telegram

El monitor ya prepara avisos de fallos y recuperación. El envío se mantiene desactivado hasta
configurar tu bot y tu chat privado. No hace falta una clave de wallet ni un servicio de pago.

1. Abre [@BotFather](https://t.me/BotFather) en Telegram, envía `/newbot` y elige el nombre y
   el nombre de usuario que te pida. Conserva el token; introdúcelo sólo en el asistente local.
2. Abre el chat privado del bot que acabas de crear y pulsa **Iniciar** o envía `/start`.
3. Desde PowerShell, en la carpeta del proyecto, ejecuta:

   ```powershell
   .\scripts\configure-telegram.ps1
   ```

4. El asistente pide el token con entrada oculta, comprueba el bot y muestra los ID de chats
   privados disponibles. Elige el tuyo. Enviará una prueba y guardará la configuración sólo
   después de que Telegram confirme el envío. Si no aparece tu chat, vuelve a enviar `/start`.

El monitor carga la configuración nueva en el próximo ciclo, aproximadamente un minuto.
No requiere reiniciar el listener para activar los avisos del monitor. Utiliza un bot dedicado
al sistema, sin webhook ni otro programa consumiendo sus mensajes.

Documentación oficial: [creación con BotFather](https://core.telegram.org/bots/features#botfather),
[getUpdates](https://core.telegram.org/bots/api#getupdates) y
[sendMessage](https://core.telegram.org/bots/api#sendmessage).

## Qué se guarda y qué se envía

El asistente modifica únicamente estas claves de `.env`, que está excluido de Git:

```text
MEMECOIN__HEALTH__TELEGRAM_BOT_TOKEN=<token privado>
MEMECOIN__HEALTH__TELEGRAM_CHAT_ID=<tu chat privado>
MEMECOIN__HEALTH__TELEGRAM_ENABLED=true
```

No pegues el token en el chat de Codex ni lo incluyas en comandos o capturas. El asistente no
lo imprime y los errores de envío no registran la URL que lo contiene. El archivo `.env`
contiene secretos en texto local; conserva el acceso privado de tu usuario de Windows.

Se envían códigos y descripciones de incidencias, y su resolución. No se envían claves RPC,
wallets privadas ni noticias como órdenes de compra. El monitor usa una cola SQLite durable:
no crea otro mensaje mientras el aviso siga igual; reintenta fallos temporales con espera,
respeta `retry_after` y procesa como máximo tres mensajes por ciclo. Un aviso pendiente de
más de 24 horas caduca. Una respuesta 400/401/403/404 lo marca bloqueado; corrige el bot/chat
y ejecuta de nuevo el asistente para verificarlo y reintentar. Cambiar bot o destinatario
descarta los envíos pendientes del destino anterior.

Un corte de red después de que Telegram acepte el mensaje puede dejar su confirmación sin
recibir. El reintento podría duplicarlo; su número de aviso permite reconocerlo. No se promete
entrega exactamente una vez. Si el PC está apagado o sin red, no puede avisar en ese momento.
Para detectar también esos apagados hace falta configurar un monitor externo de ausencia de
latidos; no se ha creado ninguna cuenta externa para ello.

## Consultar o desactivar

```powershell
# Sólo muestra presencia de configuración, sin revelar sus valores:
.\.venv\Scripts\python.exe -m memecoin.operations.telegram_setup status
# Muestra fallos activos y estado de la cola de envío:
.\.venv\Scripts\python.exe -m memecoin.operations.review status
# Envía explícitamente una nueva prueba al chat configurado:
.\.venv\Scripts\python.exe -m memecoin.operations.telegram_setup test
```

Para detener los avisos del monitor cambia `MEMECOIN__HEALTH__TELEGRAM_ENABLED=false` en `.env`.
Se aplica en el siguiente ciclo. Los avisos directos del listener, si éste arrancó con Telegram
habilitado, cargan la configuración al arrancar: para desactivarlos también, reinicia el
supervisor completo de forma ordenada, renovando así el entorno de sus procesos hijos.
Se conserva el registro local de incidencias.

El filtro `no_telegram` de los tokens es independiente: significa que, al resolver la metadata,
no se encontró un enlace a su comunidad. Configurar tu bot no cambia ese filtro ni aprueba tokens.
