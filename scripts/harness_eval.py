#!/usr/bin/env python3
"""Evaluar el router con delegaciones reales revisadas, sin invocar agentes.

`build` crea/actualiza un dataset privado en memory/evals/routing_cases.json. Los veredictos se usan
como etiquetas proxy; `label` permite sustituirlos por juicios humanos. `run` evalúa con historial
leave-one-out congelado en el dataset y separa ambos tipos de etiqueta.
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import memory_store as ms  # noqa: E402
import route_task  # noqa: E402
import delegate  # noqa: E402

DATASET = "evals/routing_cases.json"


def reviewed_cases():
    root = os.path.join(ms.MEM, "delegations")
    cases = []
    for rid in sorted(os.listdir(root)) if os.path.isdir(root) else []:
        folder = os.path.join(root, rid)
        try:
            with open(os.path.join(folder, "meta.json")) as f:
                meta = json.load(f)
        except (OSError, ValueError):
            continue
        verdict = (meta.get("verdict") or {}).get("value")
        if verdict not in ("accepted", "reworked", "rejected"):
            continue
        title = (meta.get("title") or "").strip()[:160]
        kind = meta.get("task_kind") or "other"
        if kind == "other":
            kind = route_task.infer_kind(title)
        if kind == "other":
            kind = "investigation" if meta.get("mode") == "read" else "implementation"
        results = sorted(name for name in os.listdir(folder) if name.startswith("result-") and name.endswith(".json"))
        validation = False
        validation_passed = None
        open_questions = 0
        if results:
            try:
                with open(os.path.join(folder, results[-1])) as f:
                    result = json.load(f)
                validation = bool((result.get("validation") or {}).get("command"))
                validation_passed = (result.get("validation") or {}).get("passed")
                open_questions = len(result.get("open_questions") or [])
            except (OSError, ValueError):
                pass
        usage = meta.get("usage") or {}
        cases.append({"id": rid, "task": title, "repo": os.path.basename((meta.get("worktree") or {}).get("repo") or ""),
                      "kind": kind, "mode": meta.get("mode"), "validation_present": validation,
                      "validation_passed": validation_passed, "open_questions": open_questions,
                      "observed_verdict": verdict, "expected_route": "codex" if verdict == "accepted" else "claude",
                      "label_quality": "outcome_proxy", "label_reason": "Veredicto histórico; no prueba causalidad",
                      "route_id": meta.get("route_id"), "duration_s": meta.get("duration_s", 0),
                      "codex_input_uncached": max(0, usage.get("input", 0) - usage.get("cached_input", 0)),
                      "codex_input_cached": usage.get("cached_input", 0),
                      "codex_output": delegate.output_tokens(meta) if meta.get("agent") == "codex" else 0,
                      "review_minutes": (meta.get("verdict") or {}).get("review_minutes")})
    return cases


def build():
    fresh = reviewed_cases()

    def merge(doc):
        old = {c["id"]: c for c in doc.get("cases", [])}
        for case in fresh:
            previous = old.get(case["id"])
            if previous and previous.get("label_quality") == "human":
                case.update(expected_route=previous["expected_route"], label_quality="human",
                            label_reason=previous.get("label_reason", ""))
        doc["cases"] = fresh
        doc["schema_version"] = 1

    ms.update_json(DATASET, merge, default={"schema_version": 1, "cases": []}, compile_after=False)
    print(f"{len(fresh)} casos reales revisados en memory/{DATASET} (etiquetas humanas preservadas)")


def label(case_id, expected, reason):
    if not reason.strip():
        raise SystemExit("--reason es obligatorio para una etiqueta humana")

    def change(doc):
        for case in doc.get("cases", []):
            if case["id"] == case_id:
                case.update(expected_route=expected, label_quality="human", label_reason=reason.strip())
                return
        raise SystemExit(f"caso desconocido: {case_id}")

    ms.update_json(DATASET, change, compile_after=False)
    print(f"{case_id}: etiqueta humana {expected}")


def evaluate():
    cases = ms.read_json(DATASET, default={"cases": []}).get("cases", [])
    if not cases:
        raise SystemExit("sin casos: correr `python3 scripts/harness_eval.py build`")
    results = []
    for case in cases:
        history = [{"id": other["id"], "kind": other["kind"], "repo": other.get("repo", ""),
                    "verdict": other["observed_verdict"]} for other in cases if other["id"] != case["id"]]
        proposal = route_task.propose(case["task"], repo=case.get("repo", ""), kind=case["kind"],
                                      validation="registrada" if case.get("validation_present") else "",
                                      history=history)
        results.append({"case": case["id"], "label_quality": case["label_quality"],
                        "expected": case["expected_route"], "predicted": proposal["proposed_agent"],
                        "match": proposal["proposed_agent"] == case["expected_route"],
                        "reasons": proposal["reasons"], "required_checks": proposal["required_checks"]})
    for quality in ("human", "outcome_proxy"):
        group = [r for r in results if r["label_quality"] == quality]
        if group:
            print(f"{quality}: {sum(r['match'] for r in group)}/{len(group)} coincidencias")
    accepted = sum(c["observed_verdict"] == "accepted" for c in cases)
    known_validation = [c for c in cases if c.get("validation_passed") is not None]
    print(f"resultado observado: {accepted}/{len(cases)} aceptadas, "
          f"{sum(c.get('validation_passed') is True for c in known_validation)}/{len(known_validation)} "
          f"validaciones reportadas en verde, {sum(c.get('open_questions', 0) for c in cases)} preguntas abiertas")
    print(f"Codex en estos casos: {sum(c.get('codex_input_uncached', 0) for c in cases)} input sin caché, "
          f"{sum(c.get('codex_input_cached', 0) for c in cases)} cacheado, "
          f"{sum(c.get('codex_output', 0) for c in cases)} output; "
          f"revisión declarada en {sum(c.get('review_minutes') is not None for c in cases)} casos")
    for r in results:
        if not r["match"]:
            checks = f"; checks: {', '.join(r['required_checks'])}" if r["required_checks"] else ""
            print(f"  {r['case']}: esperado {r['expected']}, propuesto {r['predicted']} "
                  f"({', '.join(r['reasons'])}{checks})")
    print("Las etiquetas outcome_proxy indican resultado observado, no la mejor ruta contrafactual.")
    return results


def routing_outcomes():
    proposals = ms.read_json("routing/proposals.json", default={"proposals": []}).get("proposals", [])
    runs = {}
    root = os.path.join(ms.MEM, "delegations")
    for rid in os.listdir(root) if os.path.isdir(root) else []:
        try:
            with open(os.path.join(root, rid, "meta.json")) as f:
                meta = json.load(f)
        except (OSError, ValueError):
            continue
        if meta.get("route_id"):
            runs[meta["route_id"]] = meta
    decided = [p for p in proposals if p.get("chosen_agent")]
    overrides = [p for p in decided if p["chosen_agent"] != p["proposed_agent"]]
    linked = [runs[p["id"]] for p in decided if p["id"] in runs]
    reviewed = [m for m in linked if (m.get("verdict") or {}).get("value")]
    accepted = sum((m.get("verdict") or {}).get("value") == "accepted" for m in reviewed)
    print(f"routing: {len(proposals)} propuestas · {len(decided)} decisiones · {len(overrides)} overrides · "
          f"{len(linked)} delegaciones vinculadas · {accepted}/{len(reviewed)} aceptadas revisadas")
    return {"proposals": len(proposals), "decisions": len(decided), "overrides": len(overrides),
            "delegations": len(linked), "reviewed": len(reviewed), "accepted": accepted}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("build")
    sub.add_parser("run")
    sub.add_parser("routes")
    lab = sub.add_parser("label")
    lab.add_argument("case_id")
    lab.add_argument("--expected", choices=("claude", "codex"), required=True)
    lab.add_argument("--reason", required=True)
    a = p.parse_args()
    if a.cmd == "build":
        build()
    elif a.cmd == "label":
        label(a.case_id, a.expected, a.reason)
    elif a.cmd == "routes":
        routing_outcomes()
    else:
        evaluate()


if __name__ == "__main__":
    main()
