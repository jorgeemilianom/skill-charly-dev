---
name: m-social
description: Use /m-social para consultar y gestionar contenido orgánico, comentarios, mensajes y estadísticas de Facebook Pages e Instagram mediante el MCP Meta del workspace. Usar para redes sociales; para publicidad paga usar m-ads.
---

# Redes sociales orgánicas

Usar el servidor MCP `meta-organic` para Facebook Pages e Instagram. Los perfiles conectados y sus claves de cuenta se listan en `CLAUDE.local.md` (privado). No inferir que otros negocios están conectados. Para campañas, anuncios o presupuestos, usar `skills/m-ads/SKILL.md`.

## Flujo

1. Resolver el negocio y confirmar la identidad del perfil con `facebook_get_page` o `get_account_info` antes de operar. Cargar el contexto de marca disponible siguiendo `Business/Agent.md` y el manual del cliente, si existen. Mantener separados contenido, métricas y credenciales de cada negocio.
2. Para analizar actividad, usar `facebook_get_posts`, `get_recent_posts` y las herramientas de comentarios o insights según el pedido. Indicar red, perfil, período y métrica. Un resultado vacío no demuestra alcance cero. No inventar cifras ni extrapolar resultados de Facebook a Instagram.
3. Para contenido nuevo, preparar el texto, formato, destino y material visual revisables. `facebook_publish` con `published: false` también crea un borrador en Meta: tratarlo como una escritura externa. Publicar, programar, enviar mensajes, responder, ocultar o borrar comentarios solo con autorización concreta para esa acción; luego releer y reportar el ID/estado. Borrar comentarios es irreversible.
4. Verificar permisos efectivos cuando una función falle o antes de prometer automatización. En la validación del 28/11/2026 funcionaron las lecturas básicas de Página, perfil y posts de Instagram, y los insights de Facebook; los insights de cuenta de Instagram devolvieron error de permisos. Publicaciones, mensajes y moderación no se probaron. Ese estado puede cambiar con un token nuevo: comprobarlo, no asumirlo.
5. Si el MCP no está disponible o Meta deniega una llamada, informar la operación y el permiso faltante si Meta lo indica. No simular publicación ni conexión. La configuración de credenciales está fuera del repo, en `~/.config/meta-mcp/accounts.env`; nunca mostrar, copiar o guardar tokens en el harness, memoria, logs o respuestas. El launcher es `~/.codex/helpers/meta_organic_launcher.sh`.

En esta instalación Instagram usa Facebook Login unificado y una cuenta profesional vinculada a una Página. Las operaciones salen mediante Graph API y el token de Página configurado. La disponibilidad de cada herramienta depende de los permisos efectivos de Meta y del acceso a esa Página.
