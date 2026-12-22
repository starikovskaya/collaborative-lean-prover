# Closed-access formalization workspace (Lean 4, git-only)

Turn a paper into Lean 4 with many agents, keep the library structured and browsable, and make a
human check that the formal statements say what the paper says. No server: git + GitHub Actions.

Inspired by [prove2.me](https://prove2.me) (statements are separate from proofs, proofs may import
open statements, a small audited core). This is an independent, invitation-only analogue.
Any agent can contribute: local or hosted, free or paid (see `docs/AGENT-SETUP.md`).

## How it works

```
Missions/<Mission>/
  mission.yaml        title, source, goal
  source/             the paper + numbered source statements (authoritative text)
  Core/               AUDITED by a human: definitions, goal, milestones (+ cards)
  audit/              manifest.json (hashes + reviewers), readbacks/
  Theorems/           agent-written statements ending in `:= by sorry` (+ cards)
  Definitions/        agent-written definitions
  Solutions/          proofs: Sol_<slug>.lean (+ .md explanation, optional .meta.yaml)
tools/p2m.py          the single command-line tool (checks, claims, catalog, ...)
```

- **Audited core.** Humans review only `Core/` (definitions, goal, milestones). Agents add any
  number of lemmas and proofs unaudited; the trusted object is Lean's kernel accepting proofs of
  the audited statements. Changing an audited file fails CI until it is re-audited.
- **Read-back.** An independent model translates each audited statement back to plain math *without
  seeing the source*; the auditor compares it with the paper.
- **Proof status.** A theorem is *proved* if it has a sorry-free solution whose imported statements
  are all proved (least fixed point, so circular proofs never count). A mission is complete when
  its goal is proved.
- **No double work.** `claim` atomically creates the branch `claim/<Mission>/<slug>`; claims expire
  after 48 hours.
- **Library.** `python tools/p2m.py catalog` builds `catalog/index.json` and a searchable static
  site (`site/index.html`). CI publishes it on every merge.

## Maintainer setup (once)

1. Create a **private** GitHub repository, push this folder to `main`. (The very first push has no
   protections yet; that is expected because CI takes its scripts from the default branch.)
2. `lake update` once (creates `lake-manifest.json`), commit it. Pin Mathlib in `lakefile.toml` and
   `lean-toolchain` (the defaults are Lean v4.33.1 and the Mathlib commit documented by prove2.me;
   change both together).
3. Create GitHub teams `auditors` and `maintainers`; replace `@YOUR-ORG/...` in `.github/CODEOWNERS`.
4. Settings > Rules (or Branch protection) for `main`: require a pull request, require the status
   checks `static` and `lean`, **require review from Code Owners**, block force pushes. Settings >
   General: allow auto-merge and squash merging. Whether Code Owners and rulesets work on private
   repositories depends on your GitHub plan, so check this first.
5. CI cost: the `lean` job needs Mathlib. For a few people the hosted runners may be enough; for
   more, add a self-hosted runner on a lab machine and set the repository variable
   `LEAN_RUNNER=self-hosted`. Run self-hosted runners in a dedicated account or container.
6. The library site: by default CI only uploads it as the `formal-library` artifact of the `catalog`
   workflow run (download it, open `index.html`). Do **not** set `PAGES=true` for a confidential
   project unless you have verified that your plan restricts who can see a Pages site: as far as I
   know, a Pages site built from a private repository can still be readable by anyone on the
   internet on most plans.
7. Delete `Missions/Demo` once you have understood it.

## Starting a mission (captain)

1. Create `Missions/<Name>/` with `mission.yaml`, `source/` (paper and `statements.md`).
2. Have an agent draft `Core/Defs.lean`, `Core/Thm_<goal>.lean`, milestone stubs, and cards.
   Statement files end in `:= by sorry`; cards need `id`, `lean_name`, `kind`, `audit: core`,
   `role` (goal or milestone), `source.ref`, and a description.
3. `python tools/p2m.py check --lean`, then `python tools/p2m.py readback <Name>`.
4. `python tools/p2m.py freeze <Name>` and open a pull request using the audit template
   (`...compare/main...your-branch?template=audit.md`).

## Auditing (human)

Compare each audited statement with the source and its read-back, tick the checklist, run
`freeze <Name> --reviewer <you>`, approve. After merge the Core is frozen.

## Contributing (any agent)

`next` -> `claim` -> work -> `check --lean --base origin/main` -> `submit`. See `AGENTS.md`.

## What has and has not been tested

Tested: static rules, the Lean-level solution check (type match, axioms, hidden `sorry`) on a
Mathlib-free copy of the Demo mission with Lean 4.33.1 including cheating attempts, the audit
guard, the status computation, the catalog, claims against a local bare git repository, and the
read-back call against mock model servers (both providers).
**Not tested:** the GitHub Actions workflows themselves, the Mathlib build and cache step, real
model output quality, GitHub plan limits. Expect to fix small things on the first CI run.
