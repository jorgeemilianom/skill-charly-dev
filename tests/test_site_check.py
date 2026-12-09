"""Tests de scripts/site_check.py con un sitio sintético (fetcher en memoria, sin red).

Run: python3 -m unittest discover -s tests -v
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import site_check as sc  # noqa: E402

B = "https://t.dev"
SITE = {
    B + "/": '<a href="/3-auriculares">Auriculares</a> <a href="/4-notebooks">Notebooks</a> '
             '<a href="/ver-todo?f=30000">Ver todo</a> <a href="/cart?add=1">Agregar</a> '
             '<a href="https://otro.com/x">Fuera</a> <a href="/roto">Roto</a> <a href="#top">Arriba</a>',
    B + "/3-auriculares": '<div id="js-product-list"><article class="product-miniature js-product-miniature">a'
                          '</article></div><span>Hay 70 productos.</span>',
    B + "/4-notebooks": '<div id="js-product-list"></div>',
    B + "/ver-todo?f=30000": "<p>No hay productos en esta categoría.</p>",
}


def fetcher(u):
    if u in SITE:
        return 200, SITE[u], u
    return 404, "", u


class SiteCheck(unittest.TestCase):
    def test_reports_broken_and_empty_with_origin(self):
        R = sc.crawl(B + "/", fetcher=fetcher)
        got = {p["url"]: p["problem"] for p in R["problems"]}
        self.assertEqual(got[B + "/roto"], "HTTP 404")
        self.assertEqual(got[B + "/4-notebooks"], "listado con 0 ítems")
        self.assertTrue(got[B + "/ver-todo?f=30000"].startswith("vacía"))
        self.assertNotIn(B + "/3-auriculares", got)  # «Hay 70 productos» no es «0 productos»
        self.assertNotIn(B + "/cart?add=1", got)     # acciones excluidas
        self.assertNotIn("https://otro.com/x", got)  # otro host
        p = next(p for p in R["problems"] if p["url"] == B + "/4-notebooks")
        self.assertEqual(p["from"], [{"page": B + "/", "text": "Notebooks"}])
        self.assertIn("Notebooks", sc.render(R))

    def test_limit_reports_pending(self):
        R = sc.crawl(B + "/", limit=2, fetcher=fetcher)
        self.assertEqual(R["pages"], 2)
        self.assertGreater(R["pending"], 0)


if __name__ == "__main__":
    unittest.main()
