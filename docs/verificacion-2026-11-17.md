# Verificación operativa del 17 de noviembre de 2026

Se verificó directamente la instancia Oracle por SSH, alrededor de las 17:30 de Ciudad de México. El supervisor y sus cuatro procesos están activos. Los eventos crudos tenían un segundo de antigüedad; quedan 57 GB disponibles. El temporizador de simulación está activo y su última ejecución terminó correctamente.

## Prueba prospectiva

Hay seis informes diarios. El último abarca del 11 de noviembre 00:00 UTC al 17 de noviembre 00:00 UTC: 144 horas, todas admitidas por los controles de cobertura. La semana completa termina el 18 de noviembre 00:00 UTC; su ejecución final está programada para el 17 de noviembre a las 18:25 de Ciudad de México.

En la variante en cadena hubo 10 señales y 10 entradas simuladas: 7 cerradas, ninguna ganadora, con resultado neto cerrado de -0.025151442 SOL. Las otras 3 carecen de salida observable. Si estas posiciones valieran cero, la cota del resultado sería -0.055166442 SOL; no es una venta observada.

La referencia tuvo 8 entradas, 6 cerradas, ninguna ganadora y 2 sin salida observable. Su resultado neto cerrado fue -0.023128917 SOL. Las variantes originales de filtros conjuntos siguen sin entradas. Estos resultados no demuestran rentabilidad y no corresponden a operaciones reales.

Informe original descargado: [detalle JSON](../data/exports/paper-forward-v1-1794355200-1794873600.json).

## Corrección durante la revisión

Aunque el proceso de wallets estaba activo, los seis últimos ciclos examinados tenían cero descargas completas y 35 errores cada uno. Una consulta controlada reprodujo el error RPC -32015: transacción versión 1 rechazada porque el cliente solo aceptaba hasta versión 0. La misma consulta con versión máxima 1 respondió correctamente y fue decodificada.

Se actualizó `getTransaction` para admitir hasta v1 manteniendo `jsonParsed`. La [documentación oficial de Solana](https://solana.com/docs/core/transactions/versioned-transactions) describe este requisito. Se validaron 35 pruebas de wallets, incluidas respuestas legacy, v0 y v1, y el análisis estático pasó. Un primer intento de pruebas en el entorno aislado falló; la ejecución con recursos temporales accesibles pasó.

La corrección se instaló en el código fuente y en el paquete utilizado por Oracle, con respaldo en `/opt/memecoin/backups/rpc-v1-20261117T233117Z`. Solo se reinició el recolector de wallets. No se cambiaron cuotas ni reglas de simulación.

El primer ciclo posterior completó 34 descargas con cero errores; terminó al alcanzar su asignación de 34 créditos. El total pasó de 123.444 a 123.478 transacciones completas y la cola bajó de 378 a 344. Descargar una transacción no implica reconocer un swap: 31 de las nuevas quedaron clasificadas como UNKNOWN y 3 como OTHER, sin inventar compras o ganancias.

## Pendientes conocidos

- El corte de siete días todavía no se ha ejecutado al momento de esta revisión.
- La fuente de noticias oficial de Solana mantiene una alerta de error o atraso.
- Hay 10 wallets candidatas y ninguna elegible; 4.735 transacciones estaban marcadas como no disponibles antes de la corrección. No se ha recuperado ni validado todo ese historial.
- Telegram está habilitado y su estado registra 67 mensajes enviados; no se envió una nueva prueba durante esta revisión.
