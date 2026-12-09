#!/usr/bin/env python3
"""Recorre los links internos de un sitio y reporta páginas rotas o listados vacíos, sin IA.

Por qué existe (auditoría de sesiones 2026-12-09): en una tienda nueva el agente dio la web por revisada
con capturas de 3 páginas (portada, una categoría, una ficha) y el usuario encontró dos veces lo que un
recorrido mecánico habría visto: categorías del menú sin productos («Hay categorías que no muestran nada.
Valida») y «Ver todo» / «Ver catálogo completo» que llevaban a listados que no correspondían o a una
búsqueda vacía. Las capturas validan diseño; los links se validan recorriéndolos todos.

Uso:
  python3 scripts/site_check.py https://tienda.dev/ [--depth 2] [--max 400] [--json]
  python3 scripts/site_check.py URL --from-page        # solo los links de esa página (p. ej. la portada)
  python3 scripts/site_check.py URL --header "Cookie: x=y" --insecure

Reporta: estado HTTP ≠ 200, páginas con texto de «sin resultados» (--empty-regex) y listados con 0 ítems
(contenedor de listado presente, --list-regex, sin --item-regex). Por cada problema lista desde qué
página y con qué texto de link se llega, para ubicar el link en el código. No sigue links de carrito,
login, logout ni acciones (--exclude). Exit 0 sin problemas, 1 con problemas, 2 error de uso/red inicial.
"""
import argparse
import collections
import html
import json
import re
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser

EMPTY = (r"no hay productos|no se encontraron|sin resultados|no products|there are no products|"
         r"no results|(?<![\d.,])0 productos|no hay resultados|categor[ií]a vac[ií]a")
LISTING = r'id="js-product-list"|class="[^"]*\bproducts\b[^"]*"|class="[^"]*product-grid'
ITEM = r'class="[^"]*\b(product-miniature|product-card|product-item|js-product-miniature)\b'
EXCLUDE = (r"logout|login|mi-cuenta|my-account|/cart|carrito|add-to-cart|[?&]add=|[?&]token=|"
           r"/module/|wp-admin|/admin|order|pedido|checkout|\.(jpg|jpeg|png|webp|gif|svg|pdf|zip|css|js)(\?|$)")


class Links(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links, self._href, self._text = [], None, []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self._href = dict(attrs).get("href")
            self._text = []

    def handle_data(self, data):
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._href is not None:
            self.links.append((self._href, " ".join("".join(self._text).split())[:60]))
            self._href = None


def extract_links(body, base):
    p = Links()
    try:
        p.feed(body)
    except Exception:
        pass
    out = []
    for href, text in p.links:
        href = html.unescape(href or "").strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:", "whatsapp:")):
            continue
        u = urllib.parse.urljoin(base, href)
        u = urllib.parse.urldefrag(u)[0]
        out.append((u, text))
    return out


def classify(status, body, empty_re, list_re, item_re):
    """→ motivo del problema o None."""
    if status != 200:
        return f"HTTP {status}"
    m = empty_re.search(body)
    if m:
        return f"vacía: «{m.group(0)}»"
    if list_re.search(body) and not item_re.search(body):
        return "listado con 0 ítems"
    return None


def fetch(url, headers, ctx, timeout):
    req = urllib.request.Request(url, headers={"User-Agent": "site-check/1.0", **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
            ctype = r.headers.get("Content-Type", "")
            body = r.read(3_000_000).decode("utf-8", "replace") if "html" in ctype else ""
            return r.status, body, r.geturl()
    except urllib.error.HTTPError as e:
        return e.code, "", url
    except Exception as e:  # red, TLS, timeout
        return f"error {type(e).__name__}", "", url


def crawl(start, depth=2, limit=400, from_page=False, headers=None, insecure=False, timeout=20,
          empty=EMPTY, listing=LISTING, item=ITEM, exclude=EXCLUDE, fetcher=None):
    empty_re, list_re, item_re = (re.compile(x, re.I) for x in (empty, listing, item))
    excl = re.compile(exclude, re.I)
    ctx = ssl._create_unverified_context() if insecure else None
    get = fetcher or (lambda u: fetch(u, headers or {}, ctx, timeout))
    host = urllib.parse.urlparse(start).netloc
    seen, refs = {start}, collections.defaultdict(list)
    queue = collections.deque([(start, 0)])
    pages, problems = 0, []
    while queue and pages < limit:
        url, d = queue.popleft()
        status, body, final = get(url)
        pages += 1
        why = classify(status, body, empty_re, list_re, item_re)
        if why:
            problems.append({"url": url, "problem": why, "from": refs[url][:3]})
        if not body or d >= (1 if from_page else depth):
            continue
        for u, text in extract_links(body, final):
            pu = urllib.parse.urlparse(u)
            if pu.netloc != host or pu.scheme not in ("http", "https") or excl.search(u):
                continue
            if len(refs[u]) < 3 and all(r["page"] != url for r in refs[u]):
                refs[u].append({"page": url, "text": text})
            if u not in seen:
                seen.add(u)
                queue.append((u, d + 1))
    return {"start": start, "pages": pages, "pending": len(queue), "problems": problems}


def render(R):
    L = [f"site_check {R['start']}: {R['pages']} páginas revisadas, {len(R['problems'])} con problemas"
         + (f" (quedaron {R['pending']} sin revisar: subir --max)" if R["pending"] else "")]
    for p in R["problems"]:
        L.append(f"- {p['problem']}: {p['url']}")
        for f in p["from"]:
            L.append(f"    ← «{f['text']}» en {f['page']}")
    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("url")
    ap.add_argument("--depth", type=int, default=2)
    ap.add_argument("--max", type=int, default=400)
    ap.add_argument("--from-page", action="store_true", help="revisar solo los links de la página dada")
    ap.add_argument("--header", action="append", default=[], help="'Nombre: valor' (repetible)")
    ap.add_argument("--insecure", action="store_true", help="no verificar TLS (dev con cert propio)")
    ap.add_argument("--timeout", type=int, default=20)
    ap.add_argument("--empty-regex", default=EMPTY)
    ap.add_argument("--list-regex", default=LISTING)
    ap.add_argument("--item-regex", default=ITEM)
    ap.add_argument("--exclude", default=EXCLUDE)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    headers = dict(h.split(":", 1) for h in a.header if ":" in h)
    headers = {k.strip(): v.strip() for k, v in headers.items()}
    R = crawl(a.url, a.depth, a.max, a.from_page, headers, a.insecure, a.timeout,
              a.empty_regex, a.list_regex, a.item_regex, a.exclude)
    if R["pages"] == 1 and R["problems"] and not str(R["problems"][0]["problem"]).startswith("vac"):
        print(render(R))
        return 2
    print(json.dumps(R, ensure_ascii=False, indent=2) if a.json else render(R))
    return 1 if R["problems"] else 0


if __name__ == "__main__":
    sys.exit(main())
