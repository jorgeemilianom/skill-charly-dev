---
name: m-ads
description: Use /m-ads para consultar, planificar y gestionar publicidad en Meta Ads para los proyectos del workspace, con cuentas y presupuestos separados.
---

# Meta Ads del workspace

Usar esta skill cuando el pedido trate de campañas, anuncios, rendimiento o presupuestos de Meta Ads. El mapa privado de cuentas está en `config.sh` (`META_ADS_ACCOUNT_*`); no poner identificadores de cuentas, importes ni datos del negocio en esta skill pública.

## Flujo

1. Resolver el proyecto y la cuenta desde el pedido y el mapa privado. Verificar la cuenta contra `ads_get_ad_accounts` en cada sesión antes de consultar o proponer cambios. Si el nombre, el ID, el estado o el acceso no coinciden, detener la operación sobre esa cuenta y aclarar la discrepancia.
2. Usar las herramientas Meta Ads disponibles para leer campañas y métricas. Seguir los requisitos de verificación de campos, paginación y acciones de continuación que indiquen las herramientas. Si el conector no está disponible en el runtime actual, decirlo; no simular cifras ni una conexión.
3. Informar por proyecto y cuenta, con moneda, período y nivel de atribución explícitos. En una cuenta compartida por varios proyectos, clasificar por campañas verificadas y señalar las campañas sin asignación. No atribuir todo el gasto de la cuenta a un solo proyecto.
4. Si un proyecto está marcado como financieramente independiente (lista privada en `CLAUDE.local.md`), su gasto se cubre con ingresos propios: nunca sumar su presupuesto al disponible de otros proyectos, ni sugerir transferir excedentes entre ellos sin una decisión explícita del usuario. Para afirmar rentabilidad, contrastar gasto publicitario con ingresos y costos reales del servicio; los resultados de Meta por sí solos no prueban que se autosustente.
5. Para una recomendación de presupuesto, mostrar el estado actual verificado, el cambio propuesto en ARS y su efecto por día y por mes, aclarando si el presupuesto vive en campaña o conjunto. No crear, activar, pausar ni modificar anuncios, audiencias, pagos o presupuestos sin autorización concreta para ese cambio. Tras un cambio autorizado, volver a leer el estado y reportar el resultado.
6. Si el pedido incluye mandar el resumen por WhatsApp a un número, eso ya es la autorización de ese envío: escribir el texto en un archivo y `scripts/notify.sh --project "Meta Ads" --message-file <archivo> --to <número>` (resuelve `config.sh` solo, también desde un worktree; `--dry-run` muestra el destino). No buscar otro canal ni leer `notify.py`.

El pedido actual de integración no autoriza cambios en campañas ni gasto. Para trabajo de gestión de clientes o infraestructura fuera de Ads, usar las skills correspondientes.
