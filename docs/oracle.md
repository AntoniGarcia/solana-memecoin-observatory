# Migración a Oracle Cloud Always Free

Actualizado el 6 de octubre de 2026. La instancia ya está creada y el historial fue restaurado.
No pegar contraseñas, tarjetas ni claves privadas en el chat.

## Instancia actual y acceso

- Nombre: `memecoin-research`, región principal **Mexico Central (Querétaro)**, `mx-queretaro-1`.
- Ubuntu 24.04 ARM, `VM.Standard.A1.Flex`, 2 OCPU, 6 GB RAM y 80 GB de arranque.
- IP pública actual: `<VPS_PUBLIC_IP>` (efímera); usuario SSH `ubuntu`.
- Aplicación: `/opt/memecoin`; usuario del servicio: `memecoin`.
- Servicio: `memecoin-research.service`, habilitado para arrancar con el servidor.
- Tarea Windows `MemecoinResearch-1_Sistema_memecoin` deshabilitada; estado local `stopped`
  y marcador `data/operations/supervisor.stop` conservado.
- SSH permitido desde `<ADMIN_IP>/32`, actualizado el 2 de noviembre de 2026. Si cambia la IP del PC,
  actualizar esa regla de entrada en la lista de seguridad de `memecoin-public`.
  Esto afecta al acceso de administración; la captura del VPS sigue por su cuenta.
- Clave privada local: `data/operations/oracle-ssh/memecoin-oracle-20261005.key`.
  No subirla a Git, no compartir su contenido y conservar una copia privada segura.

Desde PowerShell, dentro de la carpeta del proyecto:

```powershell
ssh -o StrictHostKeyChecking=yes -o UserKnownHostsFile=data/operations/oracle-ssh/known_hosts -i data/operations/oracle-ssh/memecoin-oracle-20261005.key ubuntu@<VPS_PUBLIC_IP>
```

Dentro del VPS, consultar el estado sin mostrar credenciales:

```bash
cd /opt/memecoin
sudo systemctl is-active memecoin-research.service
sudo -u memecoin .venv/bin/python -m memecoin.operations.supervisor status --root /opt/memecoin
sudo -u memecoin .venv/bin/python -m memecoin.operations.review status
```

El respaldo local del corte es `data/exports/oracle-data-20261005-cutover.tar.gz`.
Su SHA-256 verificado antes de restaurar es
`02f0702190800356b4e791837dad254eb2421862b22de1d04146efe37b0fe907`.
Las cinco bases SQLite pasaron `quick_check`; el contador RPC conservó sus 66 registros y
47 089 créditos consumidos antes del primer arranque remoto. La prueba de Telegram desde
Oracle respondió `sent`. El sistema permanece en observación y simulación.

La comprobación posterior al arranque confirmó los cuatro componentes activos, escritura
nueva en `data/raw`, primer ciclo de wallets y noticias sin errores y monitor sin alertas
activas. Noticias incorporó 32 observaciones en su primer ciclo. Todavía hay cero wallets
elegibles para la evaluación prospectiva; una captura operativa no valida la rentabilidad.
Hubo una interrupción entre la parada del PC y el arranque remoto: los informes de esas
ventanas deben conservar sus exclusiones por cobertura incompleta.

Las secciones siguientes conservan el procedimiento para reinstalar o recuperar el sistema;
no volver a restaurar el respaldo encima de una captura activa.

## Ajuste de recolección del 2 de noviembre de 2026

La revisión encontró saturación de metadatos, cuota diaria de wallets agotada durante el día
y HTTP 429 de la fuente oficial de Solana. Los informes anteriores se conservan: no se
reinterpretan respuestas actuales como si hubieran estado disponibles en octubre.

- Metadatos: muestra determinista del 0,5 %, usando la semilla del screening y nunca una
  probabilidad superior a la de éste. Cada lanzamiento registra selección, probabilidad y
  semilla. Se siguen guardando todos los lanzamientos y sus precios.
- La cola de metadatos admite 64 tareas; el plazo total por tarea es de 180 segundos,
  incluida la espera. Una tarea vencida queda como desconocida. Un HTTP 429 pausa al mismo
  origen entre todos sus workers, sin bloquear servidores distintos.
- Los enlaces públicos canónicos de IPFS se resuelven mediante `ipfs.filebase.io`, conservando
  el CID y la ruta. Cada resolución guarda el URI original y `metadata_gateway`. Los enlaces
  con credenciales o parámetros no se trasladan a otro proveedor. Filebase figura en la
  [lista pública de IPFS](https://github.com/ipfs/public-gateway-checker/blob/main/gateways.json)
  y una prueba desde Oracle resolvió el contenido sin cuenta. No ofrece aquí una garantía
  de disponibilidad; siguen vigentes el muestreo y la espera ante límites.
- Wallets: `watch` distribuye las cuotas restantes entre los ciclos del día UTC y los días
  del mes. Los topes originales de 3 000 diarios, 100 000 mensuales y el global permanecen.
  Si la cuota del día ya se consumió, informa `budget_wait` hasta disponer de presupuesto.
  Los comandos manuales siguen sujetos a los límites duros, pero no al reparto de `watch`.
- Noticias: consultas cada 15 minutos, con espera persistente por URL tras fallos y respeto
  de `Retry-After`. Los fallos reiterados alargan la espera hasta seis horas o el plazo mayor
  que indique el servidor. No se convierte publicidad en señales válidas.
- El monitor recibe `listener-status.json` y avisa por cola saturada, resolución insuficiente
  o diagnóstico atrasado. `wallet-status.json` muestra el presupuesto del último ciclo.

La actualización no modifica los criterios de selección de wallets ni de entrada simulada.
Comprobar durante las siguientes 24 horas la cobertura de la muestra, errores y cola; después
evaluar señales y resultados prospectivos. Cero señales no equivale a rentabilidad cero medida.

### Despliegue verificado el 3 de noviembre de 2026

Versión final empaquetada en `data/exports/oracle-code-20261102-v3.tar.gz`, SHA-256
`e765d0cbf17242750ee5b59addd9487e297e1f8140c08f75c566c40aef929221`.
Wheel SHA-256 `ddce9d6d9104584d9347310589d61a8c02a8b5ffb6bff3c76dde934945ed7b36`.
Validación local: 249 pruebas aprobadas y Ruff sin errores. Instalación sin nuevas
dependencias de ejecución, con reinicio ordenado y conservación de datos y cuotas.

Respaldo anterior al último despliegue:
`/opt/memecoin/backups/collection-20261103T140946Z/` (`code-before.tar.gz` y
`state-before.tar.gz`). La primera copia de esta serie, anterior a los cambios, se conserva
en `/opt/memecoin/backups/collection-20261102T191933Z/`. No restaurar una copia antigua de
las cuotas ni del historial sobre una captura nueva para revertir solamente código.

La prueba controlada con el paquete final resolvió metadatos en aproximadamente 394 ms;
su respuesta se mantuvo fuera del historial. El reparto de wallets completó ciclos reales
de 32 créditos sin errores durante la noche. La fuente `solana_official` todavía devuelve
HTTP 429 y su espera persistente llegó a seis horas; la alerta no se oculta. Los otros
componentes continúan funcionando. La prueba no certifica rentabilidad ni disponibilidad
futura de un gateway público.

```bash
cd /opt/memecoin
sudo -u memecoin cat data/operations/listener-status.json
sudo -u memecoin cat data/operations/wallet-status.json
sudo -u memecoin .venv/bin/python -m memecoin.news.runner status
```

El estado del listener se renueva cada cinco minutos. En wallets, `budget_limit` con
`run_credits_spent == cycle_credit_limit` puede indicar el final normal del presupuesto de
ese ciclo; revisar también `daily_remaining` y `monthly_remaining` antes de interpretar
que se agotó la cuota del día. `budget_wait` indica que el reparto no permite gastar aún.

## 1. Cuenta y servidor

Regístrate en [Oracle Cloud Free Tier](https://www.oracle.com/cloud/free/).
La región principal de esta cuenta ya es Querétaro. La disponibilidad de Ampere no está
garantizada. Si aparece falta de capacidad al reinstalar,
esperar o probar otro dominio de disponibilidad dentro de la región; no cambiar a una forma
de pago para completar estos pasos.

La documentación oficial consultada indica un total gratuito de **2 OCPU, 12 GB de RAM Ampere
y 200 GB de volúmenes** por cuenta, dentro de sus condiciones. Nuestra configuración inicial:

- Imagen **Ubuntu 24.04**, arquitectura ARM, marcada como elegible para Always Free.
- Forma **VM.Standard.A1.Flex**, **2 OCPU y 6 GB de RAM**.
- Un volumen de arranque de **80 GB**, dentro de la cuota gratuita total de la cuenta.
- Una VCN/subred pública con salida a Internet y una IP pública para administrar la instancia.
- Entrada SSH (TCP 22) limitada a tu IP pública actual `/32`; no abrir puertos de la aplicación.
- Generar un par de claves SSH localmente y guardar la clave privada en un lugar privado.
  Compartir únicamente la clave pública cuando la consola la solicite.

Antes de crear, comprobar la etiqueta Always Free y el coste estimado de todos los recursos.
No actualizar a Pay As You Go ni depender de los US$300 temporales. Oracle puede recuperar
instancias gratuitas consideradas inactivas: el VPS requiere respaldo y no garantiza disponibilidad.
Fuente: [límites y condiciones oficiales](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm).

Al terminar esta fase basta con indicar la región y la IP pública de la instancia. El acceso
SSH se configura usando la ruta local de la clave; no se comparte su contenido.

## 2. Preparación del código, con el PC todavía capturando

El paquete de código contiene los cambios locales actuales; no requiere publicar un repositorio
ni hacer commits. Excluye `.env`, claves, datos y el entorno Windows `.venv`.

```powershell
.\.venv\Scripts\python.exe -m memecoin.operations.migration code --output data/exports/oracle-code.tar.gz
```

Se genera también un archivo SHA-256. No reemplaza un paquete existente: usar un nombre nuevo
para otra versión. Transferir ambos por `scp` a la cuenta `ubuntu` del servidor, una vez
verificada la identidad del servidor SSH. Las siguientes rutas son ejemplos para la sesión
SSH; el despliegue actual ya ejecutó estos pasos con paquetes fechados:

```bash
cd ~
sha256sum -c oracle-code.tar.gz.sha256
sudo install -d -m 755 /opt/memecoin
sudo tar -xzf oracle-code.tar.gz -C /opt/memecoin
sudo bash /opt/memecoin/deploy/oracle/install.sh
```

El instalador comprueba Ubuntu 24.04, instala Python 3.12, prepara un entorno independiente
para ARM y verifica importaciones y la unidad systemd. Usa dependencias binarias; si no están
disponibles para ARM, falla antes de activar la captura. El servicio **queda preparado, sin
arrancar ni habilitar**. No instalar además las antiguas unidades individuales de `deploy/`.

## 3. Corte y transferencia del historial

Sólo después de validar SSH, disco y el runtime del VPS:

1. Solicitar la parada local con `memecoin.operations.supervisor stop` y esperar estado
   `stopped` y liberación de los bloqueos. Confirmar que no hay un listener Docker activo.
2. Crear el paquete de datos:

   ```powershell
   .\.venv\Scripts\python.exe -m memecoin.operations.migration data --output data/exports/oracle-data.tar.gz
   ```

3. El exportador exige el marcador de parada y adquiere los bloqueos de los cuatro componentes
   y del supervisor. Usa copias consistentes de SQLite y verifica su integridad. Incluye datos
   crudos, precios, historial de wallets, noticias, cuotas RPC, calendario de precios, informes
   y cola de Telegram. Excluye PID, logs de procesos, bloqueos y marcadores de parada.
4. Transferir el paquete, su SHA-256 y **por separado** `.env` por SSH al servidor propio.
   No copiar `.env` a servicios de terceros ni incluirlo en el paquete de código.
5. Restaurar en un servidor cuyo directorio `data` todavía esté vacío. No sobrescribir una
   captura remota que ya tenga actividad:

   ```bash
   cd ~
   sha256sum -c oracle-data.tar.gz.sha256
   sudo tar -xzf oracle-data.tar.gz -C /opt/memecoin
   sudo chown -R memecoin:memecoin /opt/memecoin/data
   sudo install -o memecoin -g memecoin -m 600 .env /opt/memecoin/.env
   ```

Mantener el PC detenido desde el corte: los bloqueos locales no coordinan máquinas distintas.
Se conserva su copia para volver atrás. Las cuotas no se reinician por mudarse de servidor.

## 4. Activación y comprobación

```bash
sudo systemctl enable --now memecoin-research.service
sudo systemctl status memecoin-research.service --no-pager
sudo -u memecoin /opt/memecoin/.venv/bin/python -m memecoin.operations.supervisor status --root /opt/memecoin
cd /opt/memecoin
sudo -u memecoin .venv/bin/python -m memecoin.operations.review status
```

Comprobar datos crudos nuevos, un ciclo completo de wallets y noticias, estado reciente del
monitor y un aviso de prueba de Telegram. Ejecutar la prueba desde `/opt/memecoin` con
`sudo -u memecoin .venv/bin/python -m memecoin.operations.telegram_setup test`.
No dar la migración por terminada sólo porque `systemctl` diga `active`.

`systemctl stop memecoin-research` da margen para vaciar los datos. El apagado del sistema
usa SIGTERM y permite volver a arrancar en el siguiente encendido. El comando de la aplicación
`supervisor stop` deja, en cambio, un marcador persistente; para volver a arrancar tras esa
parada explícita se retira únicamente `data/operations/supervisor.stop` y se inicia el servicio.

El servicio no abre una web pública y sólo puede escribir en `data`. Su límite de memoria es
4 GB dentro de los 6 GB de la instancia. La tarea de Windows debe quedar deshabilitada después
de validar el VPS, conservando el marcador de parada local.

## 5. Respaldo y retorno

Conservar el paquete original local y una copia periódica fuera del VPS. Puede configurarse
un respaldo del volumen en OCI, verificando antes la cuota: Always Free incluye hasta cinco
respaldos de volúmenes según la documentación consultada. No se ha creado esa política todavía.
La copia del volumen no sustituye la verificación de recuperación de SQLite.

Si falla la puesta en marcha, detener/deshabilitar primero el servicio remoto antes de
reanudar Windows. Si Oracle ya capturó datos, traer de vuelta su estado y cuotas antes de
reanudar; no restaurar una copia antigua del contador de créditos. Los precios perdidos durante
el corte no se inventan ni se reconstruyen a partir de cotizaciones actuales.
