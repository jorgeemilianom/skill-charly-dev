#!/usr/bin/env python3
"""Proponer una ruta Claude/Codex sin ejecutar la tarea.

El modo normal registra solo metadatos y un hash del pedido en memory/routing/proposals.json.
`--dry-run` permite evaluar la política sin escritura. Claude conserva la decisión final.
"""
import argparse
import hashlib
import json
import os
import re
import secrets
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import memory_store as ms  # noqa: E402
import model_policy  # noqa: E402

POLICY_VERSION = "observe-1"
SPLIT_MINUTES = 30
KINDS = ("investigation", "implementation", "tests", "review", "mechanical", "other")
HIGH_RISK = re.compile(r"\b(prod(?:ucci[oó]n)?|deploy|desplegar|ssh|vps|credencial(?:es)?|"
                       r"secretos?|contrase[nñ]a|push|merge|jira|tickets?|base de datos|database)\b", re.I)
VISUAL_TASK = re.compile(r"\b(tema|theme|css|estilos?|colores?|oscuro|dark|visual|ui)\b", re.I)
VISUAL_CHECK = re.compile(r"\b(visual|captura|screenshot|playwright|chromatic|imagen)\b", re.I)


def infer_kind(task):
    low = task.lower()
    if re.search(r"\b(tests?|pruebas|cobertura|testear)\b", low):
        return "tests"
    if re.search(r"\b(implementar|crear|arreglar|corregir|agregar|fix)\b", low):
        return "implementation"
    if re.search(r"\b(review|revisar|auditar|code review)\b", low):
        return "review"
    if re.search(r"\b(d[oó]nde|investigar|encontrar|buscar|explicar|c[oó]mo funciona)\b", low):
        return "investigation"
    if re.search(r"\b(renombrar|migrar|reemplazar|formatear|repetir)\b", low):
        return "mechanical"
    return "other"


def delegation_history(exclude_id=None):
    root = os.path.join(ms.MEM, "delegations")
    out = []
    for rid in os.listdir(root) if os.path.isdir(root) else []:
        if rid == exclude_id:
            continue
        path = os.path.join(root, rid, "meta.json")
        try:
            with open(path) as f:
                meta = json.load(f)
        except (OSError, ValueError):
            continue
        verdict = (meta.get("verdict") or {}).get("value")
        if verdict not in ("accepted", "reworked", "rejected"):
            continue
        kind = meta.get("task_kind") or "other"
        if kind == "other":
            kind = infer_kind(meta.get("title") or "")
        out.append({"id": rid, "kind": kind, "repo": os.path.basename((meta.get("worktree") or {}).get("repo") or ""),
                    "verdict": verdict})
    return out


def propose(task, repo="", kind="auto", risk="auto", validation="", estimated_minutes=None,
            requires_conversation=False, history=None):
    repo = os.path.basename(os.path.normpath(repo)) if repo else ""
    kind = infer_kind(task) if kind == "auto" else kind
    risk = ("high" if HIGH_RISK.search(task) else "low") if risk == "auto" else risk
    history = delegation_history() if history is None else history
    relevant = [h for h in history if h["kind"] == kind and (not repo or h.get("repo") in ("", repo))]
    reviewed = len(relevant)
    accepted = sum(h["verdict"] == "accepted" for h in relevant)
    reasons = []
    if risk == "high":
        reasons.append("riesgo_externo_o_produccion")
    if requires_conversation:
        reasons.append("requiere_conversacion")
    if estimated_minutes is not None and estimated_minutes <= 5:
        reasons.append("tarea_corta")
    if kind in ("implementation", "mechanical", "tests", "other") and not validation.strip():
        reasons.append("falta_validacion")
    if reviewed >= 5 and accepted / reviewed < 0.6:
        reasons.append("historial_con_retrabajo")
    agent = "claude" if reasons else "codex"
    if not reasons:
        reasons.append("alcance_verificable")
    required_checks = []
    if VISUAL_TASK.search(task) and not VISUAL_CHECK.search(validation):
        required_checks.append("comparacion_visual")
    # Una tarea larga no la hace una sola IA: se divide y se reparte con scripts/orchestrate.py.
    split = bool(estimated_minutes is not None and estimated_minutes > SPLIT_MINUTES and risk != "high")
    tier, tier_reason = model_policy.choose_tier(kind, "write", estimated_minutes, risk,
                                                 bool(validation.strip()), agent, history)
    return {"policy": POLICY_VERSION, "proposed_agent": agent, "kind": kind, "risk": risk,
            "tier": tier, "tier_reason": tier_reason,
            "split": split, "split_hint": ("dividir en subtareas ≤30 min y correr orchestrate.py "
                                           "(reparto Codex/Claude en paralelo)") if split else "",
            "verification": "command" if validation.strip() else "file_references",
            "reasons": reasons, "required_checks": required_checks,
            "history": {"reviewed": reviewed, "accepted": accepted},
            "decision_owner": "claude"}


def record(proposal, task, repo):
    rid = "route-" + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(3)
    entry = dict(proposal, id=rid, at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                 task_sha256=hashlib.sha256(task.encode()).hexdigest(),
                 repo=os.path.basename(os.path.normpath(repo)) if repo else "")
    ms.update_json("routing/proposals.json", lambda d: d.setdefault("proposals", []).append(entry),
                   default={"proposals": []}, compile_after=False)
    return rid


def decide(route_id, agent, reason=""):
    selected = {}

    def change(doc):
        for item in doc.get("proposals", []):
            if item["id"] == route_id:
                if agent != item["proposed_agent"] and not reason.strip():
                    raise SystemExit("al cambiar la propuesta, --reason es obligatorio")
                item.update(chosen_agent=agent, decision_reason=reason.strip(),
                            decided_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
                selected.update(item)
                return
        raise SystemExit(f"propuesta desconocida: {route_id}")

    ms.update_json("routing/proposals.json", change, compile_after=False)
    return selected


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "decide":
        p = argparse.ArgumentParser(description="Registrar la decisión de Claude sobre una propuesta")
        p.add_argument("route_id")
        p.add_argument("--agent", choices=("claude", "codex"), required=True)
        p.add_argument("--reason", default="")
        a = p.parse_args(sys.argv[2:])
        selected = decide(a.route_id, a.agent, a.reason)
        print(f"{selected['id']}: {selected['proposed_agent']} → {selected['chosen_agent']}")
        return
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--task", required=True, help="pedido o - para stdin")
    p.add_argument("--repo", default="")
    p.add_argument("--kind", choices=("auto",) + KINDS, default="auto")
    p.add_argument("--risk", choices=("auto", "low", "medium", "high"), default="auto")
    p.add_argument("--validation", default="", help="comando de validación previsto")
    p.add_argument("--estimated-minutes", type=float)
    p.add_argument("--requires-conversation", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    a = p.parse_args()
    task = sys.stdin.read().strip() if a.task == "-" else a.task.strip()
    if not task:
        p.error("--task vacío")
    if a.estimated_minutes is not None and a.estimated_minutes < 0:
        p.error("--estimated-minutes debe ser >= 0")
    result = propose(task, a.repo, a.kind, a.risk, a.validation, a.estimated_minutes,
                     a.requires_conversation)
    if not a.dry_run:
        result["route_id"] = record(result, task, a.repo)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
