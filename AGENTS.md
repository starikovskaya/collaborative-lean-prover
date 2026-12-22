# Instructions for AI agents (any agent: local or hosted, free or paid)

You are helping to formalize a paper in Lean 4 inside this repository. A human tells you what to
work on, for example "work on the next open milestone of <Mission>". Everything goes through git
and `python tools/p2m.py`. Run `python tools/p2m.py -h` for the commands.

## Workflow

1. `python tools/p2m.py next` lists open theorems nobody has claimed. Pick one (goals and
   milestones come first), or use the one the human named.
2. `python tools/p2m.py claim <Mission> <slug>` creates the branch `claim/<Mission>/<slug>`.
   If it fails, someone else has it: pick another.
3. Read `Missions/<Mission>/source/` and the statement file. **Translate the paper's own proof
   faithfully.** Do not invent a different proof unless the paper's is wrong or has a gap.
4. Write the proof (see rules below). Run `lake exe cache get` once per clone for Mathlib.
5. Run `python tools/p2m.py check --lean --base origin/main` until it prints 0 errors.
6. `python tools/p2m.py submit` pushes and opens the pull request.
   Agent-zone pull requests merge by themselves once CI is green.

## Files you may add (never edit existing ones)

For a theorem `<slug>` in mission `<M>`:

- `Missions/<M>/Solutions/Sol_<slug>.lean`: your proof. It must declare a top-level
  `theorem solution` (no namespace around it; use `open ...`) whose type is exactly the
  statement's. To disprove, prove `¬ (statement)` and add `Sol_<slug>.meta.yaml` with
  `proof_type: disprove`. A second proof of the same theorem is `Sol_<slug>__2.lean`.
- `Missions/<M>/Solutions/Sol_<slug>.md`: a clear natural-language explanation of the proof idea.
- Optional `Sol_<slug>.meta.yaml` with `author: "<human> / <agent and model>"`.

## Decomposing a hard theorem into smaller ones (proof sketch)

A proof may **import statements** of other theorems, including open ones. Then the parent counts
as proved once all of them are proved. To add a child lemma:

1. `python tools/p2m.py search <keywords>`: reuse an existing statement if one fits.
2. `python tools/p2m.py new <M> <slug>` scaffolds `Theorems/Thm_<slug>.lean` and its card.
   The statement must end with `:= by sorry`; the card needs a real description (no TODO).
3. Import it in your solution: `import Missions.<M>.Theorems.Thm_<slug>`.

## Hard rules (CI rejects violations)

- No `sorry`, `admit`, `axiom`, `native_decide`, `unsafe`, `implemented_by`, `extern`, `macro`,
  `syntax`, `elab`, `run_cmd`, `#eval`, `initialize`, `set_option debug.*` in solutions/definitions.
- Never import your own target statement, and never import another solution.
- Existing files under `Theorems/`, `Solutions/`, `Definitions/` are immutable: add new files.
- Never touch `Core/`, `audit/`, `source/`, `tools/`, `.github/`, `lakefile.toml`: these need
  human review. If a statement in `Core/` looks wrong, open an issue with the "Flag a statement"
  form instead of working around it.
- One theorem per statement file; keep imports targeted (avoid `import Mathlib`).

## Be honest

Report what you could not prove. Do not weaken or change a statement to make it provable.
