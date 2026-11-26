# Noticias y anuncios en observación

El recolector añade contexto. No considera que una noticia garantice una subida ni asigna
dinero real. Funciona con `httpx`, SQLite y bibliotecas estándar ya disponibles, sin servicios
de IA de pago ni nuevas dependencias.

## Fuentes iniciales y límites

- CoinDesk: su RSS público, título, enlace y extracto de hasta 500 caracteres.
- Solana: títulos y enlaces de anuncios en su página oficial. Si no hay fecha o contrato
  explícitos, permanecen sin confirmar y fuera del brazo de noticias de la simulación.
- DEX Screener: promociones recientes, siempre marcadas como publicidad, y consultas de mercado
  para un máximo de cuatro tokens por ciclo. Los pares se aceptan solo si red y token base coinciden.

Las fuentes están fijadas en `src/memecoin/news/runner.py`. No se visitan enlaces recibidos,
sitios del token ni URLs arbitrarias. No se siguen redirecciones; un cambio de fuente se revisa
explícitamente. El parser rechaza declaraciones XML/entidades y limita el tamaño descargado.

Un ciclo cada diez minutos, solicitudes secuenciales y respuestas de hasta 2 MB. Las cuotas
persistentes son 1,000 solicitudes al día y 25,000 al mes calendario UTC, separadas del RPC.
Las respuestas 304 y los intentos fallidos también cuentan. ETag/Last-Modified reducen descargas;
no se cachea una respuesta que no se pudo interpretar. Agotar una cuota deja una marca visible.

## Qué se guarda

`data/news/observations.sqlite3` conserva observaciones inmutables, respuestas crudas comprimidas,
estado de fuentes, caché y consumo. No se actualiza retroactivamente la primera hora de detección.
Un contenido editado crea otra observación. La fecha publicada puede faltar o ser incorrecta;
se conserva separada del instante en que el sistema lo recibió.

Una asociación requiere un único contrato con formato Solana indicado como CA/contract/mint o
mediante un enlace explícito de token en Solscan. No se asocia por nombre ni ticker. Eso identifica
la dirección mencionada, pero no autentica al emisor ni garantiza que el anuncio sea verdadero.
Las promociones del proveedor se registran aparte y no califican como noticias de compra.

Las capturas de mercado guardan los datos ofrecidos por DEX Screener: precio, liquidez, volumen,
variaciones y conteos de compras/ventas cuando están disponibles. **Un conteo de compras no es
un conteo de compradores únicos.** Estos snapshots son contexto; no sustituyen las cotizaciones
de curva utilizadas por el simulador. Para medir una subida desde la noticia se necesitan
observaciones posteriores; no se inventa un precio anterior que no fue capturado.

## Ejecutar y consultar

El supervisor inicia este módulo. No ejecutar `collect` ni otro `watch` si ya está activo.
`status` es una consulta local permitida en paralelo:

```powershell
.\.venv\Scripts\python.exe -m memecoin.news.runner status
# Una captura acotada, cuando no hay otro recolector de noticias activo:
.\.venv\Scripts\python.exe -m memecoin.news.runner collect
```

`sources` muestra el último intento, éxito y tipo de error de cada fuente. Un ciclo puede
completar parcialmente aunque una fuente falle. Las noticias generales pueden no mencionar
ninguna de nuestras memecoins; eso no significa que falten datos del mercado completo.

## Probar filtros sin esperar wallets

```powershell
.\.venv\Scripts\python.exe -m memecoin.wallets.runner compare-filters --start 2026-09-17T15:00:00Z --end 2026-09-17T16:00:00Z --output data/wallets/filters-example.json
```

Elegir un periodo pasado con datos capturados. Esta ejecución guarda política, hash de entradas,
eventos de interrupción conocidos y resultados. Una ausencia de eventos de interrupción no
certifica continuidad. Un resultado sin señales o sin salidas observables se marca insuficiente.
Los huecos no se rellenan con precios supuestos.

Con noticias capturadas durante el periodo, añadir `--news`. Se comparan `filters` y
`filters_news` con el mismo capital, comisiones y modelo de ejecución. El segundo brazo exige
la noticia conocida, una referencia explícita al contrato, no estar marcada como promoción y
tener como máximo 24 horas desde su publicación cuando se detectó. La entrada ocurre cuando
se conocen tanto la noticia como los filtros; nunca en la hora publicada retrospectivamente.

La identificación de publicidad editorial por texto es limitada: una promoción no declarada
puede escapar al detector. No interpretar el brazo como una fuente de anuncios verificados.
Noticias más filtros es una hipótesis nueva que se debe evaluar con datos posteriores, no una
estrategia ganadora. La prueba conjunta con wallets sigue exigiendo una cohorte aprobada.

Desde esta mejora se agrega el checkpoint 17 minutos para observar salidas de posiciones
simuladas de 15 minutos abiertas cerca del primer checkpoint. Esto no reconstruye precios
anteriores ni garantiza una salida: las migraciones y otras ausencias quedan explícitas.

## Fuentes técnicas

- [RSS de CoinDesk](https://www.coindesk.com/coindesk-news/2021/09/17/coindesk-rss).
- [Anuncios de Solana](https://solana.com/news).
- [API DEX Screener](https://docs.dexscreener.com/api/reference).
- [Promociones pagadas de DEX Screener](https://docs.dexscreener.com/boosting).
