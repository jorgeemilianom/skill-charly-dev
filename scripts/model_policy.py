#!/usr/bin/env python3
"""Política de modelos por nivel: tareas simples a modelos baratos, las difíciles a los fuertes.

Niveles (tier): light (barato y rápido) · standard · heavy (el más capaz, más caro).
Los modelos de cada nivel por agente se pueden sobreescribir en scripts/local/model_tiers.json
(mismo formato que DEFAULT_TIERS, parcial). Sin argumentos imprime la tabla vigente.

Reglas de elección (choose_tier):
- riesgo alto → heavy; trabajo mecánico o investigación de lectura → light; revisión → standard;
- implementación sin validación ejecutable o > 20 min → heavy; el resto → standard;
- tests/implementación chicos (≤ 10 min) con validación → light;
- si el historial de ese agente+tipo+nivel tiene retrabajo (≥ 3 revisadas, < 60 % aceptadas) → sube un nivel.
Un reintento por resultado insuficiente (no por caída del agente) sube un nivel con escalate().
"""
import json
import os
import sys

TIERS = ("light", "standard", "heavy")
# Codex con cuenta ChatGPT no acepta la serie 6.2 (model_not_found): se usa la 6. Verificado 2026-11-22.
DEFAULT_TIERS = {
    "codex": {"light": {"model": "gpt-6-luna", "effort": "low"},
              "standard": {"model": "gpt-6-sol", "effort": "medium"},
              "heavy": {"model": "gpt-6-astra", "effort": "high"}},
    "claude": {"light": {"model": "haiku", "effort": "low"},
               "standard": {"model": "sonnet", "effort": "medium"},
               "heavy": {"model": "opus", "effort": "high"}},
}
OVERRIDE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "local", "model_tiers.json")


def tiers():
    out = json.loads(json.dumps(DEFAULT_TIERS))
    path = os.environ.get("MODEL_TIERS_FILE") or OVERRIDE
    try:
        with open(path) as f:
            custom = json.load(f)
    except (OSError, ValueError):
        return out
    for agent, levels in custom.items():
        for tier, cfg in (levels or {}).items():
            out.setdefault(agent, {}).setdefault(tier, {}).update(cfg or {})
    return out


def resolve(agent, tier):
    """{model, effort} del nivel para el agente."""
    if tier not in TIERS:
        raise ValueError(f"tier desconocido: {tier}")
    return dict(tiers()[agent][tier])


def escalate(tier):
    return TIERS[min(TIERS.index(tier) + 1, len(TIERS) - 1)]


def tier_acceptance(history, agent, kind, tier):
    rel = [h for h in history or [] if h.get("agent") == agent and h.get("kind") == kind and h.get("tier") == tier]
    if not rel:
        return None, 0
    return sum(h["verdict"] == "accepted" for h in rel) / len(rel), len(rel)


def choose_tier(kind="other", mode="write", estimated_minutes=None, risk="low", has_validation=None,
                agent=None, history=None):
    """Devuelve (tier, motivo)."""
    mins = estimated_minutes
    if risk == "high":
        tier, why = "heavy", "riesgo alto"
    elif kind == "mechanical":
        tier, why = "light", "cambio mecánico"
    elif kind == "investigation" or (mode == "read" and kind not in ("review",)):
        tier, why = "light", "investigación de lectura"
    elif kind == "review":
        tier, why = "standard", "revisión"
    elif kind in ("tests", "implementation") and mins is not None and mins <= 10 and has_validation:
        tier, why = "light", "tarea chica con validación"
    elif kind == "implementation" and (has_validation is False or (mins is not None and mins > 20)):
        tier, why = "heavy", "implementación larga o sin validación ejecutable"
    else:
        tier, why = "standard", "default"
    if agent:
        # Sube de nivel mientras el historial de ese nivel muestre retrabajo.
        while tier != "heavy":
            rate, n = tier_acceptance(history, agent, kind, tier)
            if n < 3 or rate >= 0.6:
                break
            why += f"; {tier} con retrabajo en {kind} ({rate:.0%} de {n})"
            tier = escalate(tier)
    return tier, why


def main():
    t = tiers()
    for agent, levels in t.items():
        print(agent + ": " + " · ".join(f"{k} {v.get('model')}/{v.get('effort')}" for k, v in levels.items()))
    if len(sys.argv) > 1:
        print(f"override: {os.environ.get('MODEL_TIERS_FILE') or OVERRIDE}")


if __name__ == "__main__":
    main()
