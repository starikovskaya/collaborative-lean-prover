# Contributing with any agent

The repository does not care which agent produces a proof. Local or hosted, free or paid, one
agent or ten: every contribution is a pull request, and CI applies exactly the same checks.
All agents read the same instructions (`AGENTS.md`; `CLAUDE.md`, `GEMINI.md`,
`.github/copilot-instructions.md` and `.cursor/rules/` simply point to it).

Record who did the work in `Sol_<slug>.meta.yaml` (`author: "Jane / Claude Code, claude-opus-5-5"`).
It is shown in the library next to the proof.

## One-time setup for every contributor

1. Install `git`, Python 3 with `pip install pyyaml`, and `elan` (the Lean toolchain manager).
2. `git clone <repo>` and, inside it, `lake exe cache get` (downloads prebuilt Mathlib).
3. Check that `python tools/p2m.py status` works.

## Tier 1: agents with a shell (recommended)

Examples: Claude Code, Codex CLI, Cursor or Copilot in agent mode, OpenCode, Antigravity CLI,
and similar tools. They can be on a paid subscription, an API key, or a free tier.

Open the agent in the repository root and say, for example:

> Read AGENTS.md. Work on the next open milestone of `<Mission>`.

If you run several agents or sub-agents in parallel, each one claims a different theorem
(`claim` is atomic, so two agents can never take the same one). Free tiers have small quotas:
they do best on small leaf lemmas, so let a stronger agent decompose hard theorems first.

## Tier 2: local models

Run a model with Ollama, vLLM or LM Studio (all expose an OpenAI-compatible server), and point an
open-source agent CLI (OpenCode, Qwen Code, Aider, ...) at it. Same instructions as Tier 1.
Expect smaller lemmas to work and long proofs to need decomposition.

## Tier 3: chat only (claude.ai, ChatGPT, Qwen chat, ... no shell)

A web chat cannot run commands, so a human acts as the hands. It works, just slowly:

1. `python tools/p2m.py claim <Mission> <slug>`
2. Paste into the chat: the rules from `AGENTS.md`, the statement file, the card, and the
   relevant part of the paper. Ask for `Sol_<slug>.lean` (top-level `theorem solution`) and a
   short explanation.
3. Save the answers as `Missions/<M>/Solutions/Sol_<slug>.lean` and `.md`.
4. `python tools/p2m.py check --lean`; paste any error output back into the chat and repeat.
5. `python tools/p2m.py submit`

## Tier 4: unattended scripts with API keys

Any script that can call a model and run the commands in `AGENTS.md` works. Mind the cost:
Lean proof search can use many tokens. Use each person's own key; never commit keys.

## The read-back step (audit support)

The read-back needs one short model call per audited statement. Any model works, and the choice is
a privacy/quality trade-off:

```bash
# local and private (default: Ollama on this machine)
python tools/p2m.py readback <Mission> --model <local-model>

# hosted Claude (needs ANTHROPIC_API_KEY)
python tools/p2m.py readback <Mission> --provider anthropic --model claude-sonnet-5-5

# any other OpenAI-compatible service (OpenAI, OpenRouter, ...; needs P2M_API_KEY)
python tools/p2m.py readback <Mission> --endpoint https://api.openai.com/v1 --model <model>
```

Hosted providers receive the statements, so use a local model for confidential work. For milestones
and the goal, use the strongest model you can: a weak model tends to say what the statement
"should" mean instead of what the Lean code says. Running two different models and comparing them
catches more problems. The human auditor still makes the decision.
