# Avisos del harness

`scripts/notify.sh` carga `config.sh` (privado) y envía por el canal configurado. Acepta
`HARNESS_NOTIFY_*`; para instalaciones existentes también acepta `INFRA_NOTIFY_*`. El modo `webhook`
envía el mismo JSON que usan los deploys (`project`, `status`, `commit`, `actor`, `message`). Los modos
`evolution-bot` y `mcp-whatsapp` usan el bot de WhatsApp configurado. `evolution-direct` envía los
avisos normales al `HARNESS_NOTIFY_GROUP_JID` mediante una instancia conectada de Evolution API.
Antes de enviar, comprueba que el ID y `HARNESS_NOTIFY_GROUP_SUBJECT` coincidan con el grupo que
devuelve Evolution; si no coinciden, el aviso falla sin enviarse.
Con `--test-personal`, envía la prueba solo a `HARNESS_NOTIFY_PHONE`. Exige un ID de mensaje saliente
y el destinatario esperado en la respuesta, y lee la API key de un archivo privado. Ver
`config.example.sh`.

Los mensajes de WhatsApp empiezan con `*Reporte del harness*` y se dirigen al usuario según `communication.address_as` de
`memory/user_profile.json` (o `HARNESS_ADDRESS_AS`).
El resumen diario se entrega en un párrafo breve que indica qué se revisó, si hubo hallazgos y
el ticket confirmado en el gestor de proyectos cuando existe. El detalle de backups, rotación, salud y vulnerabilidades
queda en `memory/infra/daily-summary.log`. Los demás avisos incluyen fecha ART, origen y estado.

El webhook de deploy de esta instalación aplica su propia plantilla (`Deploy Exitoso`) aunque el
JSON incluya un campo `message`. Para avisos personalizados al grupo, usar `evolution-direct`.

```bash
# Aviso custom de deploy, después de verificar el resultado real:
scripts/notify.sh --project "Mi servicio" --status success \
  --commit "$(git rev-parse --short HEAD)" --actor deploy --message "Deploy OK: Mi servicio"

# Resumen de un script o cron; usar archivo para mensajes largos:
scripts/notify.sh --project "Mantenimiento" --status failure --message-file /ruta/resumen.txt

# Revisar el payload sin enviarlo:
scripts/notify.sh --project "Mantenimiento" --message "Prueba" --dry-run

# Enviar una prueba al número personal, nunca al grupo:
scripts/notify.sh --project "Harness" --message "Prueba del canal" --test-personal

# Reutilizar un payload JSON existente:
scripts/notify.sh --payload-file memory/infra/last-notify.json
```

Los comandos devuelven código distinto de cero ante falta de configuración o error de envío. No
imprimen tokens, URLs privadas ni el cuerpo de errores HTTP. Evitar poner datos sensibles en los
mensajes: el webhook/bot es un sistema externo.

## Resumen diario

`python3 scripts/daily_summary.py` muestra el chequeo de backups de hoy, la revisión tridiaria
de copias, el relevamiento de las VPS y el cruce de vulnerabilidades. `--send` envía el resumen breve
al grupo configurado solo después de verificar que ese ID corresponde al grupo de deploys.
Los datos vencidos y las VPS sin acceso automático se indican como cobertura pendiente.
Antes del envío, `scripts/daily_tickets.py` compara el relevamiento actual con el anterior. Solo
considera hallazgos altos **nuevos** en VPS con alcance `maintained`, busca un ticket abierto con el
mismo host y hallazgo, y crea uno en el sprint activo si falta. Omite los hosts `audit-only` y no
crea tickets si el relevamiento está vencido o no hay un sprint activo único. El resumen solo
menciona tickets guardados tras confirmación del gestor de proyectos; `--dry-run` muestra los candidatos.

El relevamiento diario usa claves SSH separadas en `memory/infra/keys/` por VPS registrada en
`memory/infra/inventory.json`. Cada clave tiene `restrict` y un comando forzado en `authorized_keys` que
ejecuta `~/.local/libexec/harness-collect` en esa VPS. Las entradas anteriores de `authorized_keys`
y las versiones previas del colector quedaron respaldadas en el propio host. El cron no lee
contraseñas. Si cambia `collect.sh`, actualizar también las copias remotas.

`scripts/backup_review.py --run` revisa el dump más nuevo de cada base definida en
`scripts/local/backup_sets.json` (gitignored; `{"nombre": ["dir", "regex"]}`) y conserva las 10 copias automáticas más recientes. Corre cada día a las
07:15, pero solo aplica la revisión y rotación cada tres días calendario ART desde la última revisión
correcta. No toca archivos manuales. Si el dump más nuevo está dañado, no borra copias de esa base.

`scripts/vulnerability_watch.py` consulta OSV para paquetes Ubuntu críticos instalados en esta VPS
y cruza CVE con el catálogo KEV de CISA. Las coincidencias OSV son señales preliminares: el reporte
destaca solo las que también figuran como explotadas. Esta primera cobertura no incluye kernel,
contenedores, aplicaciones ni otras VPS; los parches de kernel siguen en el relevamiento de infra.

Para programarlo, ejecutar el cron **después** de `check-backups.sh`. En este workspace el servidor
usa `America/Argentina/Buenos_Aires` y ese chequeo corre a las 07:00 ART. El resumen corre a las
08:30 ART:

```cron
30 5 * * * /var/www/msoftia/skills/m-infra-clean/run.sh all >> /var/www/msoftia/memory/infra/cron.log 2>&1
15 7 * * * /usr/bin/python3 /var/www/msoftia/scripts/backup_review.py --run >> /var/www/msoftia/memory/infra/backup-review.log 2>&1
40 7 * * * /usr/bin/python3 /var/www/msoftia/scripts/vulnerability_watch.py >> /var/www/msoftia/memory/infra/vulnerability-watch.log 2>&1
15 8 * * * /usr/bin/python3 /var/www/msoftia/scripts/daily_tickets.py >> /var/www/msoftia/memory/infra/daily-tickets.log 2>&1
30 8 * * * /var/www/msoftia/scripts/daily_summary.py --send >> /var/www/msoftia/memory/infra/daily-summary.log 2>&1
```

Antes de cambiar la zona horaria del servidor, revisar y migrar los demás cron para conservar las
horas deseadas de cada tarea. Los cambios de cron y los envíos externos requieren autorización del
usuario salvo que ya esté incluida en el pedido.
