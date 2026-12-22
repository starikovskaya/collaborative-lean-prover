## Audit of mission core: <Mission>

Open this PR with `?template=audit.md`. Only members of the auditors team may approve it.

For each statement: compare the **source statement** (`source/statements.md`) with the
**read-back** (`audit/readbacks/<file>.md`, produced from the Lean code alone), and tick the box
only if they say the same mathematics (binders, hypotheses, edge cases, definitions).

- [ ] `Core/Defs.lean` (definitions): faithful, no junk values that change the meaning
- [ ] `Core/Thm_<goal>.lean` (goal)
- [ ] `Core/Thm_<milestone-1>.lean`
- [ ] (one box per statement)

Checks before merging:
- [ ] `python tools/p2m.py freeze <Mission> --reviewer <your-github-name>` was run and the manifest diff is in this PR
- [ ] Mission description and milestones match the paper's structure

Problems found: 
