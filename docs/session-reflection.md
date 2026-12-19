# Reflexión de sesiones

`scripts/session_reflect.py` revisa de forma incremental las sesiones de Claude Code y Codex del
workspace. Usa las rutas de transcripts que ya descubre `scripts/correction_miner.py`, espera diez
minutos sin cambios antes de leer una sesión y guarda un offset por archivo. No lee resultados de
herramientas ni guarda el transcript original en `memory/`.

Cada corrida analiza hasta seis fragmentos, alternando Claude y Codex. Claude en modo `--restricted`
y sin herramientas produce una reflexión estructurada con presupuesto máximo de USD 0,05 por
fragmento. El script exige que la cita de evidencia aparezca literalmente en la sesión y omite
texto que parece contener credenciales o datos de contacto. Guarda el resumen y hasta tres
aprendizajes candidatos en `memory/reflections/`, mediante `memory_store.py`.
Las sesiones del helper que solo pone título al chat, las consultas read-only de `delegate.py ask` se cierran mecánicamente, sin invocar al modelo. Los fragmentos sin respuesta del asistente esperan el siguiente ciclo, sin costo de IA. Si el filtro de datos sensibles deja el fragmento sin respuesta analizable, tampoco se llama al modelo.

Las correcciones explícitas del usuario pasan por el recolector existente. Una regla solo entra en
`memory/global_rules.json` si la corrección tiene evidencia del usuario, confianza alta y no se
parece a una regla activa. Entra como retrospectiva con confianza 0,6, para que deba reforzarse
antes de aparecer en el digest por defecto. Las sesiones con un único ticket MSOF también agregan
los aprendizajes comprobados a `memory/tickets/<ticket>.json`. El job no toca tickets, repos ni VPS.

El servidor usa `America/Argentina/Buenos_Aires`. El cron corre tres veces al día, con `flock`:

```cron
0 9,15,21 * * * /usr/bin/flock -n /var/www/msoftia/memory/reflections/.cron.lock /usr/bin/python3 /var/www/msoftia/scripts/session_reflect.py >> /var/www/msoftia/memory/reflections/cron.log 2>&1
```

Revisión manual sin costos ni escrituras: `python3 scripts/session_reflect.py --dry-run`.
Las corridas fallidas dejan el offset sin avanzar y se reintentan en el siguiente horario.
