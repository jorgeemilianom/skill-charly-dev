#!/usr/bin/env python3
"""¿De qué cliente es este mensaje? Ranking mecánico contra Business/<cliente>/ antes de levantar un ticket.

Por qué: el 2026-12-07 (sesión ecbfe00b) un mensaje pegado sin nombre de cliente («no se ha ejecutado las
tareas cron después del 3 de diciembre… mira a ver…») se atribuyó a Carballo; el agente investigó su VPS,
creó MSOF-810 y redactó la respuesta antes de que el usuario corrigiera «No es carballo / Es softcontrols».
Las pistas estaban en el texto (español de España, crons de importación, aviso por mail) y en
Business/SoftControl/context.md. Este script hace esa comparación sin IA y dice cuándo es ambiguo.

Uso:  pbpaste | python3 scripts/client_match.py            (texto por stdin)
      python3 scripts/client_match.py --text "…" [--json] [--include-ex]
Salida: top 3 con términos que matchearon; exit 0 = claro, 3 = AMBIGUO (preguntar al usuario el cliente
antes de crear ticket o entrar a una VPS), 2 = sin datos.
"""
import argparse
import json
import math
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    from live_ws import live_ws  # noqa: E402
    WS = live_ws()
except Exception:  # pragma: no cover - fuera del harness
    WS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

FILES = ("context.md", "client.md", "Agent.md", "CONTEXTO_Y_ACCESOS.md")
EX_CLIENTS = {"QuintaApp", "abbrivoventas"}  # SESSION-2026-12-03-r1
STOP = set("""para pero como esta este esto estos estas porque cuando donde desde hasta sobre entre
también tambien todo todos toda todas tiene tienen hacer hace puede pueda pueden favor gracias buenos buenas
dias días tardes revisa revisar mira mirar saber sería seria tener nuestra nuestro nuestros nuestras forma
manera algo nada solo sólo muy más mismo misma otra otro otros aquí ahora hola jorge emiliano maldonado
msoftia estoy están esté nuevo tengo levantemos avancemos sigue siguiente después despues antes mail correo mensaje cliente ticket""".split())
SPAIN = re.compile(r"\b(vosotros|vuestr[oa]s?|os\s+\w+|mira a ver|ordenador|vale\b|coger|móvil|hab[eé]is|"
                   r"pod[eé]is|quer[eé]is|tenéis|ya está hecho|tarea[s]? cron)\b", re.I)


def tokens(text):
    return [w for w in (x.strip(".-_") for x in re.findall(r"[a-záéíóúñü][a-záéíóúñü0-9_.-]{3,}", text.lower())) if w not in STOP]


def proper_names(text):
    return {w.lower() for w in re.findall(r"(?<![.!?]\s)(?<!^)\b([A-ZÁÉÍÓÚÑ][a-záéíóúñ]{2,})\b", text)} - STOP


def load_clients(ws, include_ex):
    base = os.path.join(ws, "Business")
    out = {}
    for name in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        d = os.path.join(base, name)
        if name.startswith(("_", ".")) or not os.path.isdir(d) or (name in EX_CLIENTS and not include_ex):
            continue
        body = ""
        for f in FILES:
            p = os.path.join(d, f)
            if os.path.isfile(p):
                body += open(p, errors="replace").read().lower() + "\n"
        if body:
            out[name] = body + " " + name.lower()
    return out


def rank(text, clients):
    toks = set(tokens(text))
    names = proper_names(text)
    n = len(clients)
    scores = []
    for c, body in clients.items():
        s, hits = 0.0, []
        for t in toks:
            df = sum(1 for b in clients.values() if t in b)
            if df and t in body and df < n:  # un término presente en todos no distingue
                w = math.log((n + 1) / df) * (3 if t in names else 1)
                s += w
                hits.append((w, t))
        if c.lower() in text.lower():
            s += 20
            hits.append((20, c))
        if SPAIN.search(text) and ("españa" in body or "spain" in body):
            s += 4
            hits.append((4, "español de España"))
        scores.append((round(s, 1), c, [t for _, t in sorted(hits, reverse=True)[:8]]))
    return sorted(scores, reverse=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--text")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--include-ex", action="store_true", help="incluir ex-clientes")
    ap.add_argument("--workspace", default=WS)
    a = ap.parse_args()
    text = a.text if a.text is not None else sys.stdin.read()
    clients = load_clients(a.workspace, a.include_ex)
    if not text.strip() or not clients:
        print("sin texto o sin Business/ legible")
        return 2
    top = rank(text, clients)[:3]
    clear = top[0][0] > 0 and (len(top) < 2 or top[0][0] >= 1.5 * max(top[1][0], 0.1))
    if a.json:
        print(json.dumps({"clear": clear, "ranking": [{"client": c, "score": s, "terms": t} for s, c, t in top]},
                         ensure_ascii=False))
    else:
        for s, c, t in top:
            print(f"{s:6.1f}  {c:<26} {', '.join(t)}")
        print("→ " + (f"probable: {top[0][1]} (confirmalo en el resumen al usuario)" if clear else
                      "AMBIGUO: preguntar al usuario de qué cliente es antes de crear ticket o entrar a una VPS"))
    return 0 if clear else 3


if __name__ == "__main__":
    sys.exit(main())
