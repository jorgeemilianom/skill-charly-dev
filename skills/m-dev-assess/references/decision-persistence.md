# Assessment: decision and persistence

## Section C — Technical Assessment

Compact by design: the user reads it to decide, not to audit the exploration. One line per item, omit
any field that has nothing — never write "none"/"no aplica". Findings that don't change the approach
stay out (they go into the ticket comment in Section H if the user wants docs).

```
## Assessment — <TICKET_ID> · confianza 0.XX

**Problema:** <una línea>
**Enfoque:** <1-2 líneas: qué se cambia y dónde — archivos/capas clave; si hay una alternativa mejor que lo que pide el ticket, va acá con el porqué en media línea>
**Repos:** <repo: capas> · <repo: capas>
**Memoria aplicada:** <id — qué cambia, una línea cada una; solo errores previos o reglas que alteran el enfoque>
**Riesgos:** ⚠️ <uno por línea>
**Preguntas abiertas:** <una por línea>
**Delego a Codex:** <subtareas acotadas y verificables, una por línea con su validación — omitir la línea si no hay>
```

**Delegation plan — always decide it here, not mid-implementation.** Split the approach into design
work (stays with the main agent: architecture, ambiguous logic, anything needing this conversation) and
bounded work that fits `/m-delegate`'s criteria: investigation with a specific question, implementation
with a clear contract, tests, mechanical edits, or a second-opinion review. Each delegated item needs
a cheap way to verify its result (a command, precise file references, or a small diff). Pass session
decisions and constraints through `--context`. Consult `scripts/route_task.py` for each candidate and
include its `required_checks` in the validation plan; Claude keeps the final decision. Empty is a valid answer for small or design-heavy
tickets — don't force it. **This is the agent's
call, not the user's: never ask whether to delegate.** The line is informative; the user only steps in
if they object.

Internally still weigh everything from Sections E/F/A/B (errors, high-confidence rules, epic overlap):
it shapes the approach; it just isn't narrated.

### Confidence Score — derived, not a free estimate

Do not pick this number by feel. Across this project's actual history, self-estimated confidence
clustered at 0.85–0.97 regardless of how many open questions or concerns an assessment had — a ticket
with 6 open questions scored *higher* than several with zero. An unanchored self-report doesn't
discriminate risk. Compute it instead, from what Section C's own **Riesgos** and **Preguntas abiertas**
already contain by the time you reach this point:

```
score = 0.95
      - 0.08 × (number of items in "Preguntas abiertas")
      - 0.05 × (number of ⚠️ items in "Riesgos")    
score = max(score, 0.3)          # floor — don't report near-zero
score = round(score to nearest 0.05)
```

This is intentionally mechanical: if a reviewer sees a 0.9, they can recompute it themselves by
counting the two lists above — it's not an unaudited vibe. A clean assessment (no open questions, no
concerns) still lands at 0.95; one with real unresolved unknowns drops fast, exactly where the
escalation path below expects it to.

| Range | Meaning |
|-------|---------|
| 0.9 – 1.0 | High certainty — problem and solution completely clear |
| 0.7 – 0.89 | Reasonable certainty — minor unknowns that don't block progress |
| < 0.7 | Low certainty — **dig deeper before continuing** |

If score < 0.7: explore at least one alternative, extend Preguntas abiertas. Do not proceed until user resolves unknowns.

---

## Section D — Single Confirmation Prompt

Right under the assessment, **one** short block the user answers once. Include only lines that apply:

```
¿Arranco con este enfoque? Además: [docs en el ticket (s/n)] [completar descripción: <qué falta>] [pasar a In Progress]
```

With confidence ≥ 0.9 and no questions, the assessment collapses to `**Enfoque**` + `**Repos**` and the
same one-line prompt.

Wait for the user's single reply. Apply all confirmed actions in Section H before proceeding.

---

## Section H — Ticket Documentation (after confirmation, no extra auth needed)

Only if the user confirmed any ticket action in Section D: read and follow `references/ticket-documentation.md` (relative to this skill) — technical comment, thin-description enrichment, In Progress transition.

---

## Section G — Resumed branches (lighter version)

For branches with existing commits, skip sections E–B and present a concise re-assessment:

- Is the current implementation still the right approach?
- Any new concerns from reading existing code?
- Check if a saved assessment exists in `memory/assessments/<TICKET_ID>.json` and use it as base.
- Present condensed assessment and wait for confirmation.

If ticket documentation was never generated for this ticket (no `assessed` label), offer to generate it now.

---

## Decision Gate

After confirmation:

1. Is the approach still valid given the actual code found?
2. Did exploration reveal something new that changes scope or strategy?
3. Did historical context suggest a different direction?

If all "no changes" → proceed to development.

If any answer requires a change: update Assessment, present revised version, wait for confirmation. Max 2 iterations. After 2 cycles with score still < 0.7, escalate with full analysis and unresolved unknowns listed explicitly.

---

## Persist Assessment (always — no user confirmation needed)

After the user confirms direction:

```python
import json, os, subprocess, datetime

def workspace_root():
    try:
        g = subprocess.check_output(['git', 'rev-parse', '--show-toplevel'], text=True).strip()
    except Exception:
        g = os.getcwd()
    d = g
    while d and d != os.path.dirname(d):
        if os.path.exists(os.path.join(d, 'CLAUDE.md')) and os.path.exists(os.path.join(d, 'config.example.sh')):
            return d
        d = os.path.dirname(d)
    return g

WS = workspace_root()
os.makedirs(f'{WS}/memory/assessments', exist_ok=True)

assessment = {
    'ticket_id': '<TICKET_ID>',
    'date': datetime.datetime.utcnow().isoformat() + 'Z',
    'summary': '<problem being solved — one sentence>',
    'repos_affected': ['<detected-repo-name>'],  # list all affected repos
    'recommended_approach': '<confirmed approach>',
    'confidence_score': 0.0,
    'concerns': ['<⚠️ items — empty if none>'],
    'delegation_plan': ['<delegated subtask + validation command — empty if none>'],
    'key_files': ['<most relevant files — relative to workspace root>'],
    'architecture_impact': {
        # one key per affected repo, value describes layers/areas touched (or null)
        '<repo-name>': '<layers touched or null>'
    },
    'ticket_doc_generated': True,
    'open_questions_resolved': ['<question: answer>'],
    'memory_context_used': '<patterns/mistakes that influenced approach — brief or null>',
    'episode_ids': ['<ids returned by the experience registration below — empty if none>']
}

import sys
sys.path.insert(0, f'{WS}/scripts')
from memory_store import locked, write_json_atomic  # lock + atomic replace, never a half-written file
with locked():
    write_json_atomic('assessments/<TICKET_ID>.json', assessment)
```

Overwrite if a saved assessment already exists — confirmed version is always the most current.

**Register the decision as an experience — always, one per ticket** (once the approach is confirmed,
before writing code). Every ticket has at least one checkable bet; if the approach is routine, predict
the delivery itself (e.g. "passes CI and review with no change to the approach", "no rework after the
user tests it"). Add more only for a risk accepted, an experiment, or a choice an earlier memory
changed. This is what feeds recall and beliefs later — with no episodes the loop learns nothing. The prediction must be binary and checkable later by validation, review
or production (e.g. "the fix passes CI and review without changes to the approach"), with an honest
probability; `recalled` lists only the episode ids that actually influenced this decision:

```bash
echo '{"context":"<TICKET_ID>: <one-line problem>","ticket":"<TICKET_ID>","tags":["<repo>","<client>","check:pr-clean"],
  "action":"<confirmed approach, one line>","prediction":"<binary, checkable>","probability":0.7,
  "recalled":["<ep ids that changed the decision>"]}' | python3 $WS/scripts/memory_store.py cognitive experience
```

Add a `check:*` tag when the prediction is one `scripts/evidence.py` can verify on its own (nightly cron):
`check:pr-clean` (merged, no changes requested, CI green, ≤1 rework commit, no revert in 7 days — the
default for delivery predictions), `check:ci-green`, or `check:no-revert` (no-PR flows, e.g. direct to
main). Without one, the prediction waits for a manual evaluation. Calibration per repo/tag is computed
from these outcomes and shown in the session digest when it's off.

Store the returned id in the assessment's `episode_ids`. No retroactive predictions: only register what
is being predicted *now*, before the outcome is known.

**On future sessions**: if Step 0 finds a saved assessment and the branch exists, skip Sections E, F, A, B — go directly to Section G. Only re-run full analysis if `confidence_score < 0.7` or user explicitly requests it.
