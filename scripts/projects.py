#!/usr/bin/env python3
"""Cliente del gestor de proyectos propio (módulo m_projects del backoffice CloudHubCorp).

Reemplaza a Jira en el harness: habla con las tools MCP `projects_*` del backoffice
(POST JSON-RPC `tools/call` a PROJECTS_MCP_URL con una API key MCP del business) y devuelve
salida compacta — sin nulls ni listas vacías — para no gastar tokens.

Config (en este orden): variables de entorno → config.sh del workspace → defaults.
  PROJECTS_MCP_URL       default https://msoftia.com/api/index.php/mcp
  PROJECTS_WEB_URL       default https://msoftia.com (links a /Projects?issue=KEY)
  PROJECT_KEY            proyecto por defecto (ej. MSOF)
  PROJECTS_MCP_KEY       API key; si no está, se lee de PROJECTS_MCP_KEY_FILE
  PROJECTS_MCP_KEY_FILE  default ~/.env.projects (línea PROJECTS_MCP_KEY=..., chmod 600)

Uso rápido:
  projects.py check
  projects.py search --sprint active --category in_progress
  projects.py get MSOF-12 [--full | --brief]
  projects.py create --summary "..." --type task --parent MSOF-1 --assignee me [--dry-run]
  projects.py update MSOF-12 --summary "..." --labels a,b
  projects.py transition MSOF-12 "In Progress"     (transitions MSOF-12 lista las disponibles)
  projects.py comment MSOF-12 --body-file nota.md [--client]
  projects.py weblink MSOF-12 https://github.com/org/repo/pull/1 --title "PR #1"
  projects.py worklog MSOF-12 90 --comment "..."
  projects.py link MSOF-12 MSOF-13 --type blocks
  projects.py metadata | sprints [--status active] | url MSOF-12
  projects.py attachment MSOF-12 27 --out /tmp/x     (descarga un adjunto; ids en `get`)
  projects.py tool <tool_name> --args '{"...": "..."}'   (cualquier tool MCP, crudo)

Exit: 0 ok · 1 error de la tool/API · 2 uso/config.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from live_ws import live_ws  # noqa: E402

# config.sh vive en el workspace vivo: desde un worktree de corrida autónoma no hace falta `cd /var/www/msoftia`.
ROOT = Path(live_ws())
DEFAULT_MCP_URL = 'https://msoftia.com/api/index.php/mcp'
DEFAULT_WEB_URL = 'https://msoftia.com'
DEFAULT_KEY_FILE = '~/.env.projects'
TIMEOUT = 60

# Campos de un issue que no le sirven al agente (ids internos, orden, timestamps de borrado).
ISSUE_NOISE = {
    'business_id', 'project_id', 'state_id', 'assignee_user_id', 'reporter_user_id', 'parent_id',
    'sprint_id_fk', 'sort_order', 'deleted_at', 'creator_name',
}


class ConfigError(Exception):
    pass


class ToolError(Exception):
    pass


# ── config ──────────────────────────────────────────────────────────────────

def _config_sh() -> dict[str, str]:
    path = Path(os.environ.get('WS', ROOT)) / 'config.sh'
    values: dict[str, str] = {}
    try:
        text = path.read_text(encoding='utf-8')
    except OSError:
        return values
    for line in text.splitlines():
        m = re.match(r'\s*(?:export\s+)?([A-Z_][A-Z0-9_]*)=(.*)$', line)
        if not m:
            continue
        raw = m.group(2).strip()
        raw = re.sub(r'\s+#.*$', '', raw) if not raw.startswith(('"', "'")) else raw
        if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in '"\'':
            raw = raw[1:-1]
        elif raw[:1] in '"\'':
            end = raw.find(raw[0], 1)
            raw = raw[1:end] if end > 0 else raw[1:]
        values[m.group(1)] = raw
    return values


def setting(name: str, default: str = '') -> str:
    value = os.environ.get(name)
    if value:
        return value
    return _config_sh().get(name) or default


def api_key() -> str:
    key = os.environ.get('PROJECTS_MCP_KEY') or _config_sh().get('PROJECTS_MCP_KEY')
    if key:
        return key.strip()
    path = Path(os.path.expanduser(os.path.expandvars(setting("PROJECTS_MCP_KEY_FILE", DEFAULT_KEY_FILE))))
    try:
        for line in path.read_text(encoding='utf-8').splitlines():
            m = re.match(r'\s*(?:export\s+)?PROJECTS_MCP_KEY=["\']?([^"\'\s]+)', line)
            if m:
                return m.group(1)
    except OSError:
        pass
    raise ConfigError(
        f'Falta la API key MCP del backoffice. Generarla en el backoffice (Admin → MCP, business dueño del '
        f'proyecto) y guardarla a mano en {path} como PROJECTS_MCP_KEY=<key> (chmod 600). Nunca por el chat.'
    )


def self_email() -> str:
    """Email del dueño del harness: PROJECTS_SELF_EMAIL o communication.self_email de memory/user_profile.json."""
    email = setting('PROJECTS_SELF_EMAIL')
    if email:
        return email.strip()
    try:
        profile = json.loads((Path(os.environ.get('WS', ROOT)) / 'memory' / 'user_profile.json').read_text(encoding='utf-8'))
        return str((profile.get('communication') or {}).get('self_email') or '').strip()
    except (OSError, ValueError, AttributeError):
        return ''


def resolve_assignee(value: str | None) -> str | None:
    """La API key MCP es de servicio (sin usuario en sesión): 'me' se traduce al email del dueño."""
    if value is None or value.strip().lower() != 'me':
        return value
    email = self_email()
    if not email:
        raise ConfigError("--assignee me: la key MCP no tiene usuario en sesión y no hay PROJECTS_SELF_EMAIL "
                          "ni communication.self_email en memory/user_profile.json; pasar el email o el id")
    return email


def default_project(args_project: str | None) -> str:
    project = args_project or setting('PROJECT_KEY')
    if not project:
        raise ConfigError('Falta el proyecto: pasar --project o definir PROJECT_KEY en config.sh')
    return project


# ── transporte ──────────────────────────────────────────────────────────────

def call_tool(name: str, arguments: dict) -> object:
    url = setting('PROJECTS_MCP_URL', DEFAULT_MCP_URL)
    body = json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                       'params': {'name': name, 'arguments': arguments}}).encode()
    req = urllib.request.Request(url, data=body, method='POST', headers={
        'Content-Type': 'application/json',
        'Accept': 'application/json, text/event-stream',
        'Authorization': f'Bearer {api_key()}',
        'User-Agent': 'harness-projects-client/1.0',
    })
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            raw = resp.read().decode('utf-8', 'replace')
    except urllib.error.HTTPError as e:
        raw = e.read().decode('utf-8', 'replace')
        if not raw.strip():
            raise ToolError(f'HTTP {e.code} desde {url}') from None
    except urllib.error.URLError as e:
        raise ToolError(f'No se pudo conectar con {url}: {e.reason}') from None
    return _parse_response(raw)


# Bloques binarios (resource/image) de la última respuesta: _parse_response solo devuelve el texto.
LAST_BLOBS: list[dict] = []


def _parse_response(raw: str) -> object:
    text = raw.strip()
    if text.startswith('event:') or text.startswith('data:'):  # respuesta en formato SSE
        data = [ln[5:].strip() for ln in text.splitlines() if ln.startswith('data:')]
        text = data[-1] if data else ''
    try:
        msg = json.loads(text)
    except json.JSONDecodeError:
        raise ToolError(f'Respuesta no JSON del MCP: {text[:300]}') from None
    if 'error' in msg:
        err = msg['error']
        raise ToolError(f"MCP {err.get('code')}: {err.get('message')}")
    result = msg.get('result') or {}
    content = result.get('content') or []
    LAST_BLOBS[:] = [c.get('resource', c) for c in content
                     if c.get('type') in ('resource', 'image') and (c.get('resource', c).get('blob') or c.get('data'))]
    payload = '\n'.join(c.get('text', '') for c in content if c.get('type') == 'text')
    if result.get('isError'):
        raise ToolError(payload.removeprefix('Error: ') or 'La tool devolvió error')
    try:
        return json.loads(payload)
    except json.JSONDecodeError:
        return payload


# ── salida ──────────────────────────────────────────────────────────────────

def prune(obj):
    if isinstance(obj, dict):
        return {k: prune(v) for k, v in obj.items() if v not in (None, '', [], {})}
    if isinstance(obj, list):
        return [prune(x) for x in obj]
    return obj


def slim_issue(issue: dict, full: bool = False) -> dict:
    out = {k: v for k, v in issue.items() if k not in ISSUE_NOISE}
    if not full:
        out.pop('changelog', None)
        for c in out.get('comments') or []:
            if isinstance(c, dict):
                for k in ('business_id', 'issue_id', 'updated_at', 'deleted_at', 'author_user_id'):
                    c.pop(k, None)
    return prune(out)


def emit(data) -> None:
    if isinstance(data, str):
        print(data)
    else:
        print(json.dumps(prune(data), indent=2, ensure_ascii=False))


def issue_line(i: dict) -> str:
    parts = [
        i.get('issue_key', '?'),
        i.get('state_name') or '-',
        i.get('type') or '-',
        i.get('priority') or '-',
        i.get('assignee_name') or 'sin asignar',
        f"upd {(i.get('updated_at') or '')[:10]}",
    ]
    parent = f" ⟵{i['parent_key']}" if i.get('parent_key') else ''
    return ' | '.join(parts) + f" | {i.get('summary', '')}{parent}"


def issue_url(key: str) -> str:
    return f"{setting('PROJECTS_WEB_URL', DEFAULT_WEB_URL).rstrip('/')}/Projects?issue={key}"


# ── helpers de argumentos ───────────────────────────────────────────────────

def read_text(value: str | None, path: str | None) -> str | None:
    if path:
        return sys.stdin.read() if path == '-' else Path(path).read_text(encoding='utf-8')
    return value


def labels(value: str | None) -> list[str] | None:
    if value is None:
        return None
    return [x.strip() for x in value.split(',') if x.strip()]


def resolve_sprint(value: str | None, project: str) -> int | None:
    """'active' → id del sprint activo; 'none'/'0' → 0 (sacar del sprint); número → número."""
    if value is None:
        return None
    if value in ('none', '0'):
        return 0
    if value.isdigit():
        return int(value)
    if value == 'active':
        sprints = call_tool('projects_sprint_list', {'project_key': project})
        rows = sprints.get('sprints', sprints) if isinstance(sprints, dict) else sprints
        active = [s for s in rows or [] if isinstance(s, dict) and s.get('status') == 'active']
        if not active:
            raise ToolError(f'El proyecto {project} no tiene sprint activo')
        return int(active[0]['id'])
    raise ConfigError(f"--sprint inválido: {value} (usar active, none o un id)")


def issue_fields(a, project: str) -> dict:
    fields = {
        'summary': a.summary,
        'description': read_text(a.description, a.description_file),
        'type': a.type,
        'priority': a.priority,
        'parent_key': a.parent,
        'assignee': resolve_assignee(a.assignee),
        'due_date': a.due_date,
        'labels': labels(a.labels),
        'sprint_id': resolve_sprint(a.sprint, project),
    }
    if a.client_visible is not None:
        fields['client_visible'] = a.client_visible
    return {k: v for k, v in fields.items() if v is not None}


def add_issue_args(p, creating: bool) -> None:
    p.add_argument('--summary', required=creating)
    p.add_argument('--description')
    p.add_argument('--description-file', help="Archivo markdown ('-' = stdin)")
    p.add_argument('--type', help='epic, story, task, bug, idea, subtask')
    p.add_argument('--priority', help='lowest, low, medium, high, highest')
    p.add_argument('--parent', help='Key de la épica/padre (vacío lo quita en update)')
    p.add_argument('--assignee', help="email, id, 'me' o 'unassigned'")
    p.add_argument('--labels', help='Lista separada por comas (en update reemplaza todas)')
    if not creating:
        p.add_argument('--add-labels', help='Agrega labels conservando las existentes')
    p.add_argument('--sprint', help="active, none o id")
    p.add_argument('--due-date')
    vis = p.add_mutually_exclusive_group()
    vis.add_argument('--client-visible', dest='client_visible', action='store_true', default=None)
    vis.add_argument('--internal', dest='client_visible', action='store_false')


# ── comandos ────────────────────────────────────────────────────────────────

def cmd_check(a):
    project = default_project(a.project)
    meta = call_tool('projects_metadata', {'project_key': project})
    states = [s.get('name') for s in (meta.get('states') or [])] if isinstance(meta, dict) else []
    print(f"OK · {setting('PROJECTS_MCP_URL', DEFAULT_MCP_URL)} · proyecto {project} · estados: {', '.join(states)}")


def cmd_search(a):
    project = a.project or (None if a.keys or a.all_projects else default_project(None))
    args = {
        'project': project, 'state': a.state, 'status_category': a.category, 'type': a.type,
        'assignee': resolve_assignee(a.assignee), 'label': a.label, 'parent': a.parent, 'sprint': a.sprint,
        'text': a.text, 'keys': a.keys, 'order': a.order, 'limit': a.limit, 'offset': a.offset,
    }
    if a.client_business_id:
        args['client_business_id'] = a.client_business_id
    res = call_tool('projects_issue_search', {k: v for k, v in args.items() if v is not None})
    issues = res.get('issues', []) if isinstance(res, dict) else []
    if a.json:
        emit({'total': res.get('total'), 'issues': [slim_issue(i) for i in issues]})
        return
    print(f"{res.get('total', len(issues))} issue(s)" + (f" · mostrando {len(issues)}" if len(issues) < (res.get('total') or 0) else ''))
    for i in issues:
        print(issue_line(i))


def brief_issue(i: dict, n_comments: int = 3, width: int = 700) -> str:
    """Texto compacto: línea de estado, transiciones, links, descripción y últimos comentarios recortados.
    Auditoría 2026-12-09: `get` fue el comando más repetido (29 usos/11 sesiones) y casi siempre iba
    seguido de un `| python3 -c "json…"` a mano para sacar estos campos (con KeyError de por medio)."""
    def cut(t):
        t = (t or '').strip()
        return t if len(t) <= width else t[:width] + f' … [+{len(t) - width} chars, usar get sin --brief]'
    out = [issue_line(i)]
    tr = [t.get('name') for t in i.get('transitions') or [] if isinstance(t, dict)]
    if tr:
        out.append('Transiciones: ' + ', '.join(tr))
    for l in i.get('links') or []:
        out.append(f"Link: {l.get('label') or l.get('link_type')} {l.get('issue_key')} — {l.get('summary', '')}")
    if i.get('time_spent_minutes'):
        out.append(f"Tiempo cargado: {i['time_spent_minutes']} min")
    out += ['', 'Descripción:', cut(i.get('description')) or '(vacía)']
    comments = [c for c in i.get('comments') or [] if isinstance(c, dict)]
    if comments:
        shown = sorted(comments, key=lambda c: c.get('created_at') or '')[-n_comments:]
        out += ['', f'Comentarios: {len(comments)} (últimos {len(shown)})']
        for c in shown:
            who = c.get('author_name') or c.get('author') or ''
            vis = f" [{c['visibility']}]" if c.get('visibility') else ''
            out.append(f"— #{c.get('id')} {(c.get('created_at') or '')[:16]} {who}{vis}\n{cut(c.get('body'))}")
    return '\n'.join(out)


def cmd_get(a):
    # Varias keys → una lista JSON en una sola llamada al script (las corridas hacían un for con N procesos).
    issues = [slim_issue(call_tool('projects_issue_get', {'issue_key': k}), full=a.full) for k in a.key]
    if a.brief:
        print('\n\n'.join(brief_issue(i) for i in issues))
        return
    emit(issues[0] if len(issues) == 1 else issues)


def cmd_create(a):
    project = default_project(a.project)
    args = {'project_key': project, **issue_fields(a, project)}
    if a.dry_run:
        print('DRY-RUN — no se creó nada. Argumentos para projects_issue_create:')
        emit(args)
        return
    issue = call_tool('projects_issue_create', args)
    key = issue.get('issue_key') if isinstance(issue, dict) else None
    print(f"Creado {key} · {issue_url(key)}" if key else json.dumps(issue, ensure_ascii=False))


def cmd_update(a):
    project = a.project or a.key.split('-')[0]
    fields = issue_fields(a, project)
    if a.add_labels:
        current = call_tool('projects_issue_get', {'issue_key': a.key}).get('labels') or []
        names = [x.get('name', x) if isinstance(x, dict) else x for x in current]
        fields['labels'] = list(dict.fromkeys([*names, *(fields.get('labels') or []), *labels(a.add_labels)]))
    if not fields:
        raise ConfigError('Nada para actualizar: pasar al menos un campo')
    if a.dry_run:
        emit({'issue_key': a.key, **fields})
        return
    issue = call_tool('projects_issue_update', {'issue_key': a.key, **fields})
    print(f"Actualizado {a.key}: {', '.join(fields)}" if isinstance(issue, dict) else issue)


def cmd_transitions(a):
    issue = call_tool('projects_issue_get', {'issue_key': a.key})
    print(f"{a.key} está en: {issue.get('state_name')}")
    for t in issue.get('transitions') or []:
        print(f"  {t.get('id')}: {t.get('name')} → {t.get('to_state')}")


def cmd_transition(a):
    issue = call_tool('projects_issue_transition', {'issue_key': a.key, 'transition': a.transition})
    state = issue.get('state_name') if isinstance(issue, dict) else None
    print(f"{a.key} → {state or a.transition}")


def cmd_comment(a):
    body = read_text(a.body, a.body_file)
    if not body or not body.strip():
        raise ConfigError('Comentario vacío: pasar --body o --body-file')
    res = call_tool('projects_comment_add', {'issue_key': a.key, 'body': body,
                                             'visibility': 'client' if a.client else 'internal'})
    cid = res.get('id') if isinstance(res, dict) else None
    print(f"Comentario {'visible al cliente' if a.client else 'interno'} agregado a {a.key}" + (f" (id {cid})" if cid else ''))


def cmd_weblink(a):
    args = {'issue_key': a.key, 'url': a.url}
    if a.title:
        args['title'] = a.title
    call_tool('projects_weblink_add', args)
    print(f"Weblink agregado a {a.key}: {a.url}")


def cmd_worklog(a):
    args = {'issue_key': a.key, 'minutes_spent': a.minutes, 'billable': not a.no_billable}
    if a.comment:
        args['comment'] = a.comment
    if a.started_at:
        args['started_at'] = a.started_at
    call_tool('projects_worklog_add', args)
    print(f"{a.minutes} min cargados en {a.key}")


def cmd_link(a):
    call_tool('projects_issue_link', {'issue_key': a.key, 'target_issue_key': a.target, 'link_type': a.type})
    print(f"{a.key} {a.type} {a.target}")


def cmd_metadata(a):
    emit(call_tool('projects_metadata', {'project_key': default_project(a.project)}))


def cmd_sprints(a):
    res = call_tool('projects_sprint_list', {'project_key': default_project(a.project)})
    rows = res.get('sprints', res) if isinstance(res, dict) else res
    rows = [s for s in rows or [] if not a.status or s.get('status') == a.status]
    if a.json:
        emit(rows)
        return
    for s in rows:
        dates = ' → '.join(x for x in (s.get('start_date'), s.get('end_date')) if x)
        print(f"{s.get('id')} | {s.get('status')} | {s.get('name')} | {dates} | {s.get('goal') or ''}".rstrip(' |'))


def cmd_url(a):
    print(issue_url(a.key))


def cmd_attachment(a):
    import base64
    meta = call_tool('projects_attachment_get', {'issue_key': a.key, 'attachment_id': a.id})
    if not LAST_BLOBS:
        raise ToolError('La tool no devolvió contenido binario para ese adjunto')
    name = Path((meta or {}).get('file_name') or f'{a.key}-attachment-{a.id}').name if isinstance(meta, dict) else f'{a.key}-attachment-{a.id}'
    out = Path(a.out or '.')
    out.mkdir(parents=True, exist_ok=True)
    dest = out / name
    blob = LAST_BLOBS[0]
    dest.write_bytes(base64.b64decode(blob.get('blob') or blob.get('data')))
    print(dest)


def cmd_tool(a):
    try:
        args = json.loads(a.args) if a.args else {}
    except json.JSONDecodeError as e:
        raise ConfigError(f'--args no es JSON válido: {e}') from None
    emit(call_tool(a.name, args))


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog='projects.py', description='Gestor de proyectos del backoffice (m_projects) vía MCP.')
    sub = ap.add_subparsers(dest='cmd', required=True)

    p = sub.add_parser('check', help='Verifica URL, API key y acceso al proyecto')
    p.add_argument('--project')
    p.set_defaults(fn=cmd_check)

    p = sub.add_parser('search', help='Busca issues')
    p.add_argument('--project')
    p.add_argument('--all-projects', action='store_true')
    p.add_argument('--state')
    p.add_argument('--category', choices=['todo', 'in_progress', 'done'])
    p.add_argument('--type')
    p.add_argument('--assignee')
    p.add_argument('--label')
    p.add_argument('--parent', help='Key de la épica')
    p.add_argument('--sprint', help="active, none o id")
    p.add_argument('--text')
    p.add_argument('--keys', help='MSOF-1,MSOF-2')
    p.add_argument('--client-business-id', type=int)
    p.add_argument('--order', choices=['manual', 'updated_desc', 'created_desc', 'priority_desc', 'key_asc'])
    p.add_argument('--limit', type=int)
    p.add_argument('--offset', type=int)
    p.add_argument('--json', action='store_true')
    p.set_defaults(fn=cmd_search)

    p = sub.add_parser('get', help='Detalle de un issue (sin changelog salvo --full)')
    p.add_argument('key', nargs='+', help='una o más keys (MSOF-1 MSOF-2 …)')
    p.add_argument('--full', action='store_true')
    p.add_argument('--brief', action='store_true',
                   help='texto compacto: estado, transiciones, links, descripción y últimos 3 comentarios recortados')
    p.add_argument('--json', action='store_true', help='sin efecto: get siempre emite JSON (aceptado para no fallar)')
    p.set_defaults(fn=cmd_get)

    p = sub.add_parser('create', help='Crea un issue')
    p.add_argument('--project')
    add_issue_args(p, creating=True)
    p.add_argument('--dry-run', action='store_true')
    p.set_defaults(fn=cmd_create)

    p = sub.add_parser('update', help='Edita campos de un issue')
    p.add_argument('key')
    p.add_argument('--project')
    add_issue_args(p, creating=False)
    p.add_argument('--dry-run', action='store_true')
    p.set_defaults(fn=cmd_update)

    p = sub.add_parser('transitions', help='Estado actual y transiciones disponibles')
    p.add_argument('key')
    p.set_defaults(fn=cmd_transitions)

    p = sub.add_parser('transition', help='Mueve un issue (nombre de estado destino o transición)')
    p.add_argument('key')
    p.add_argument('transition')
    p.set_defaults(fn=cmd_transition)

    p = sub.add_parser('comment', help='Agrega un comentario (interno por defecto)')
    p.add_argument('key')
    p.add_argument('--body')
    p.add_argument('--body-file', help="Archivo markdown ('-' = stdin)")
    p.add_argument('--client', action='store_true', help='Visible en el portal del cliente')
    p.set_defaults(fn=cmd_comment)

    p = sub.add_parser('weblink', help='Agrega un link externo (PR, doc)')
    p.add_argument('key')
    p.add_argument('url')
    p.add_argument('--title')
    p.set_defaults(fn=cmd_weblink)

    p = sub.add_parser('worklog', help='Carga tiempo trabajado')
    p.add_argument('key')
    p.add_argument('minutes', type=int)
    p.add_argument('--comment')
    p.add_argument('--started-at', help='YYYY-MM-DD HH:MM')
    p.add_argument('--no-billable', action='store_true')
    p.set_defaults(fn=cmd_worklog)

    p = sub.add_parser('link', help='Vincula dos issues (origen <tipo> destino)')
    p.add_argument('key')
    p.add_argument('target')
    p.add_argument('--type', default='relates', choices=['blocks', 'relates', 'duplicates', 'clones'])
    p.set_defaults(fn=cmd_link)

    p = sub.add_parser('metadata', help='Estados, transiciones, sprints, usuarios, tipos y prioridades')
    p.add_argument('--project')
    p.set_defaults(fn=cmd_metadata)

    p = sub.add_parser('sprints', help='Lista sprints')
    p.add_argument('--project')
    p.add_argument('--status', choices=['planned', 'active', 'closed'])
    p.add_argument('--json', action='store_true')
    p.set_defaults(fn=cmd_sprints)

    p = sub.add_parser('url', help='Link del issue en el backoffice')
    p.add_argument('key')
    p.set_defaults(fn=cmd_url)

    p = sub.add_parser('attachment', help='Descarga un adjunto (attachments[].id de get) a un archivo')
    p.add_argument('key')
    p.add_argument('id', type=int)
    p.add_argument('--out', help='Directorio destino (default: actual)')
    p.set_defaults(fn=cmd_attachment)

    p = sub.add_parser('tool', help='Invoca cualquier tool MCP con argumentos JSON')
    p.add_argument('name')
    p.add_argument('--args', default='{}')
    p.set_defaults(fn=cmd_tool)
    return ap


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    try:
        a.fn(a)
    except ConfigError as e:
        print(f'projects.py: {e}', file=sys.stderr)
        return 2
    except ToolError as e:
        print(f'projects.py: {e}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
