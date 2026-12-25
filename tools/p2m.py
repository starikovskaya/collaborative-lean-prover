#!/usr/bin/env python3
"""p2m - tooling for the closed-access Lean formalization repository.

Commands (run `python tools/p2m.py <command> -h` for options):

  check      static rule checks (+ Lean-level checks with --lean)
  status     proof status of every theorem (least fixed point) and the frontier
  next       list open theorems that nobody has claimed yet
  claim      claim a theorem (atomic: creates a remote branch claim/<Mission>/<slug>)
  release    give a claim back
  new        scaffold a new theorem statement + card
  submit     run the checks, push the branch and open a pull request
  freeze     record hashes of the audited Core files in audit/manifest.json
  guard      verify the audit manifest (Core files unchanged since audit)
  readback   blind read-back of audited statements by a (local) model
  catalog    generate catalog/index.json and a static browsing site
  search     keyword search over the library (search before you add a statement)

Only the Python standard library and PyYAML are needed.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover
    sys.exit("PyYAML is required:  pip install pyyaml")

__version__ = "0.2"
CLAIM_PREFIX = "claim"
CLAIM_TTL_HOURS = 48

# Tokens that are never allowed in proofs, definitions or (except `sorry`) statements.
FORBIDDEN = [
    r"\bsorry\b", r"\badmit\b", r"\baxiom\b", r"\bnative_decide\b", r"\bunsafe\b",
    r"\bimplemented_by\b", r"\bextern\b", r"\brun_cmd\b", r"\brun_elab\b", r"\brun_meta\b",
    r"#eval\b", r"#exit\b", r"\belab\b", r"\bmacro\b", r"\bsyntax\b", r"\binitialize\b",
    r"\bdeclare_syntax_cat\b", r"\bopaque\b", r"debug\.", r"\bpartial\b",
]
ALLOWED_EXTERNAL_PREFIXES = (
    "Mathlib", "Lean", "Std", "Init", "Batteries", "Aesop", "Qq", "Plausible",
    "ProofWidgets", "ImportGraph", "LeanSearchClient",
)
MISSION_MODULE = re.compile(r"^Missions\.(\w+)\.(Core|Theorems|Definitions|Solutions)\.(\w+)$")
THM_STEM = re.compile(r"^Thm_(.+)$")
SOL_STEM = re.compile(r"^Sol_(?P<slug>.+?)(?:__(?P<n>\d+))?$")


# --------------------------------------------------------------------------- Lean text utils
def strip_lean(src: str) -> str:
    """Remove comments (line, nested block, doc) and blank out string literal contents."""
    out, i, n, depth = [], 0, len(src), 0
    while i < n:
        two = src[i:i + 2]
        if depth > 0:
            if two == "/-":
                depth += 1
                i += 2
            elif two == "-/":
                depth -= 1
                i += 2
            else:
                if src[i] == "\n":
                    out.append("\n")
                i += 1
        elif two == "/-":
            depth = 1
            i += 2
        elif two == "--":
            while i < n and src[i] != "\n":
                i += 1
        elif src[i] == '"':
            out.append('""')
            i += 1
            while i < n and src[i] != '"':
                i += 2 if src[i] == "\\" else 1
            i += 1
        else:
            out.append(src[i])
            i += 1
    return "".join(out)


def squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def parse_imports(code: str) -> list[str]:
    return re.findall(r"^\s*import\s+([\w.«»]+)", code, flags=re.M)


def parse_theorem(code: str):
    """Return (full_name, signature) of the single `theorem` in a stripped stub, or None."""
    ns: list[str] = []
    for line in code.splitlines():
        m = re.match(r"\s*namespace\s+([\w.]+)", line)
        if m:
            ns.append(m.group(1))
            continue
        m = re.match(r"\s*end\s+([\w.]+)\s*$", line)
        if m and ns and ns[-1] == m.group(1):
            ns.pop()
            continue
        m = re.match(r"\s*(?:@\[[^\]]*\]\s*)?(?:private\s+|protected\s+)?theorem\s+([^\s:({\[⦃]+)", line)
        if m:
            name = m.group(1)
            start = code.index(line)
            rest = code[start + line.index(name) + len(name):]
            sig = rest.split(":=", 1)[0]
            full = ".".join(ns + [name]) if ns else name
            return full, squash(sig)
    return None


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def load_yaml(path: Path):
    try:
        return yaml.safe_load(read(path)) or {}
    except yaml.YAMLError as e:
        return {"__error__": str(e)}


def file_hash(path: Path) -> str:
    """Hash of the *meaning-relevant* content: code without comments/whitespace, or YAML as JSON."""
    if path.suffix == ".lean":
        data = squash(strip_lean(read(path)))
    elif path.suffix in (".yaml", ".yml"):
        data = json.dumps(load_yaml(path), sort_keys=True, ensure_ascii=False, default=str)
    else:
        data = read(path)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- repository model
class Report:
    def __init__(self):
        self.errors: list[str] = []
        self.warnings: list[str] = []

    def err(self, msg):
        self.errors.append(msg)

    def warn(self, msg):
        self.warnings.append(msg)

    def show(self) -> int:
        for w in self.warnings:
            print(f"warning: {w}")
        for e in self.errors:
            print(f"ERROR: {e}")
        print(f"\n{len(self.errors)} error(s), {len(self.warnings)} warning(s)")
        return 1 if self.errors else 0


class Repo:
    def __init__(self, root: str):
        self.root = Path(root).resolve()
        self.theorems: dict[tuple[str, str], dict] = {}
        self.solutions: list[dict] = []
        self.definitions: list[dict] = []
        self.missions: dict[str, dict] = {}
        self.scan()

    def rel(self, p: Path) -> str:
        return p.relative_to(self.root).as_posix()

    def scan(self):
        mroot = self.root / "Missions"
        if not mroot.is_dir():
            return
        for mdir in sorted(p for p in mroot.iterdir() if p.is_dir()):
            m = mdir.name
            meta = load_yaml(mdir / "mission.yaml") if (mdir / "mission.yaml").exists() else {}
            self.missions[m] = meta
            for sub in ("Core", "Theorems", "Definitions", "Solutions"):
                d = mdir / sub
                if not d.is_dir():
                    continue
                for f in sorted(d.glob("*.lean")):
                    raw = read(f)
                    code = strip_lean(raw)
                    stem = f.stem
                    module = f"Missions.{m}.{sub}.{stem}"
                    imports = parse_imports(code)
                    base = {"mission": m, "dir": sub, "path": self.rel(f), "file": f,
                            "module": module, "raw": raw, "code": code, "imports": imports}
                    tm = THM_STEM.match(stem)
                    sm = SOL_STEM.match(stem)
                    if sub in ("Core", "Theorems") and tm:
                        slug = tm.group(1)
                        card_path = f.with_suffix(".card.yaml")
                        card = load_yaml(card_path) if card_path.exists() else None
                        self.theorems[(m, slug)] = {**base, "slug": slug, "card": card,
                                                    "card_path": card_path,
                                                    "decl": parse_theorem(code)}
                    elif sub == "Solutions" and sm and stem.startswith("Sol_"):
                        meta_p = f.with_suffix(".meta.yaml")
                        smeta = load_yaml(meta_p) if meta_p.exists() else {}
                        md = f.with_suffix(".md")
                        self.solutions.append({**base, "slug": sm.group("slug"),
                                               "proof_type": smeta.get("proof_type", "prove"),
                                               "author": smeta.get("author", ""),
                                               "md": md if md.exists() else None})
                    else:
                        card_path = f.with_suffix(".card.yaml")
                        self.definitions.append({**base, "card": load_yaml(card_path) if card_path.exists() else None})

    def stub_key(self, module: str):
        mm = MISSION_MODULE.match(module)
        if mm and mm.group(2) in ("Core", "Theorems"):
            t = THM_STEM.match(mm.group(3))
            if t:
                return (mm.group(1), t.group(1))
        return None


# --------------------------------------------------------------------------- static checks
def forbidden_hits(code: str, allow_sorry=False):
    hits = []
    for pat in FORBIDDEN:
        if allow_sorry and pat == r"\bsorry\b":
            continue
        if re.search(pat, code):
            hits.append(pat.replace("\\b", ""))
    return hits


def check_imports(item, repo: Repo, rpt: Report, forbid_self=None):
    for imp in item["imports"]:
        mm = MISSION_MODULE.match(imp)
        if mm:
            if mm.group(2) == "Solutions":
                rpt.err(f"{item['path']}: must not import a solution module ({imp}).")
            elif repo.stub_key(imp) and repo.stub_key(imp) not in repo.theorems:
                rpt.err(f"{item['path']}: imports unknown statement {imp}.")
            if forbid_self and repo.stub_key(imp) == forbid_self:
                rpt.err(f"{item['path']}: must never import its own target ({imp}).")
        elif imp.startswith("Missions"):
            rpt.err(f"{item['path']}: unrecognised Missions import {imp}.")
        elif not imp.startswith(ALLOWED_EXTERNAL_PREFIXES):
            rpt.err(f"{item['path']}: import {imp} is not allowed.")


CARD_REQUIRED = ["id", "lean_name", "kind", "audit", "description"]


def static_checks(repo: Repo, rpt: Report):
    for (m, slug), t in sorted(repo.theorems.items()):
        p = t["path"]
        code = t["code"]
        bad = forbidden_hits(code, allow_sorry=True)
        if bad:
            rpt.err(f"{p}: forbidden construct(s) in statement file: {', '.join(bad)}")
        if len(re.findall(r"^\s*(?:@\[[^\]]*\]\s*)?(?:private\s+|protected\s+)?(?:theorem|lemma)\b", code, flags=re.M)) != 1:
            rpt.err(f"{p}: a statement file must contain exactly one `theorem`.")
        tail = squash(re.sub(r"\bend\s+[\w.]+\s*$", "", squash(code)))
        if not re.search(r":=\s*by\s+sorry\s*$", tail):
            rpt.err(f"{p}: the statement must end with `:= by sorry`.")
        if t["decl"] is None:
            rpt.err(f"{p}: could not parse the theorem declaration.")
        check_imports(t, repo, rpt, forbid_self=(m, slug))
        card = t["card"]
        if card is None:
            rpt.err(f"{p}: missing card {Path(p).with_suffix('.card.yaml').name}.")
            continue
        if "__error__" in card:
            rpt.err(f"{t['card_path'].name}: invalid YAML: {card['__error__']}")
            continue
        for k in CARD_REQUIRED:
            if not card.get(k):
                rpt.err(f"{t['card_path'].name}: missing field `{k}`.")
        if card.get("id") and card["id"] != slug:
            rpt.err(f"{t['card_path'].name}: id `{card['id']}` must equal file slug `{slug}`.")
        if "TODO" in str(card.get("description", "")):
            rpt.err(f"{t['card_path'].name}: description still contains TODO.")
        exp_audit = "core" if t["dir"] == "Core" else "agent"
        if card.get("audit") and card["audit"] != exp_audit:
            rpt.err(f"{t['card_path'].name}: audit must be `{exp_audit}` for files in {t['dir']}/.")
        if t["decl"] and card.get("lean_name") and card["lean_name"] != t["decl"][0]:
            rpt.err(f"{t['card_path'].name}: lean_name `{card['lean_name']}` != declared `{t['decl'][0]}`.")
        if t["dir"] == "Theorems" and ((m, slug) in repo.theorems and
                                       (repo.root / "Missions" / m / "Core" / f"Thm_{slug}.lean").exists()):
            rpt.err(f"{p}: slug `{slug}` already exists in Core/.")

    for d in repo.definitions:
        bad = forbidden_hits(d["code"])
        if bad:
            rpt.err(f"{d['path']}: forbidden construct(s): {', '.join(bad)}")
        check_imports(d, repo, rpt)

    by_target: dict[tuple[str, str], list] = {}
    for s in repo.solutions:
        p = s["path"]
        key = (s["mission"], s["slug"])
        by_target.setdefault(key, []).append(s)
        if key not in repo.theorems:
            rpt.err(f"{p}: no statement Thm_{s['slug']} in this mission.")
            continue
        bad = forbidden_hits(s["code"])
        if bad:
            rpt.err(f"{p}: forbidden construct(s): {', '.join(bad)}")
        if not re.search(r"^theorem\s+solution\b", s["code"], flags=re.M):
            rpt.err(f"{p}: needs a top-level `theorem solution ...` (no namespace around it).")
        if s["proof_type"] not in ("prove", "disprove"):
            rpt.err(f"{p}: proof_type must be prove or disprove.")
        check_imports(s, repo, rpt, forbid_self=key)
        if s["md"] is None or not read(s["md"]).strip():
            rpt.err(f"{p}: missing natural-language explanation {Path(p).with_suffix('.md').name}.")
        decl = repo.theorems[key]["decl"]
        sol_sig = parse_theorem(s["code"])
        if decl and sol_sig and s["proof_type"] == "prove" and decl[1] != sol_sig[1]:
            rpt.warn(f"{p}: signature text differs from the statement (the Lean check is decisive).")

    # status-level sanity: circular imports between solutions and contradictions
    st = compute_status(repo)
    for cyc in st["cycles"]:
        rpt.warn("circular dependency (never counts as proved): " + " -> ".join(f"{a}/{b}" for a, b in cyc))
    for key in st["contradictions"]:
        rpt.err(f"{key[0]}/{key[1]} is both proved and disproved - one statement is wrong.")


def git(root: Path, *args, check=True):
    r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)
    if check and r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {r.stderr.strip()}")
    return r


def _parse_name_status(text: str):
    out = []
    for line in text.splitlines():
        parts = line.split("\t")
        out.append((parts[0][0], parts[-1], parts[1] if len(parts) > 2 else None))
    return out


def changed_files(repo: Repo, base: str, filt="AMDR"):
    """Files changed relative to `base`: commits on this branch, plus staged, unstaged and
    untracked work in the working tree (so local checks see what CI will see)."""
    merged: dict[str, tuple] = {}

    def add(status, path, old):
        prev = merged.get(path)
        if prev:
            if prev[0] == "A" and status == "M":
                status = "A"
            elif prev[0] == "A" and status == "D":
                del merged[path]
                return
        merged[path] = (status, path, old)

    committed = git(repo.root, "diff", "--name-status", f"{base}...HEAD").stdout
    for st, path, old in _parse_name_status(committed):
        add(st, path, old)
    worktree = git(repo.root, "diff", "--name-status", "HEAD").stdout
    for st, path, old in _parse_name_status(worktree):
        add(st, path, old)
    untracked = git(repo.root, "ls-files", "--others", "--exclude-standard").stdout.splitlines()
    for path in untracked:
        if path not in merged:
            merged[path] = ("A", path, None)
    return [v for v in merged.values() if v[0] in filt]


IMMUTABLE = re.compile(r"^Missions/[^/]+/(Theorems|Solutions|Definitions)/[^/]+\.(lean|md)$")


def mission_gone(repo: Repo, m: str) -> bool:
    d = repo.root / "Missions" / m
    return not d.exists() or not any(p.is_file() and p.name != ".DS_Store" for p in d.rglob("*"))


def immutability_checks(repo: Repo, rpt: Report, base: str):
    removed = set()
    for status, path, old in changed_files(repo, base):
        for pth in {path, old} - {None}:
            if IMMUTABLE.match(pth) and status in ("M", "D", "R"):
                m = pth.split("/")[1]
                if status == "D" and mission_gone(repo, m):
                    removed.add(m)
                    continue
                rpt.err(f"{pth}: statements, definitions and solutions are immutable ({status}). "
                        f"Add a new file instead.")
        if re.match(r"^(tools/|\.github/|lakefile|lean-toolchain|lake-manifest|AGENTS\.md)", path):
            rpt.warn(f"{path}: protected path - needs maintainer review.")
        if re.match(r"^Missions/[^/]+/(Core|audit|source)/", path) or path.endswith("mission.yaml"):
            rpt.warn(f"{path}: audited zone - needs auditor review.")
    for m in sorted(removed):
        rpt.warn(f"mission {m} is being removed entirely (needs auditor review).")


# --------------------------------------------------------------------------- status
def compute_status(repo: Repo):
    proved, disproved = set(), set()
    sols = []
    for s in repo.solutions:
        key = (s["mission"], s["slug"])
        deps = {repo.stub_key(i) for i in s["imports"]} - {None}
        sols.append((key, deps, s))
    changed = True
    while changed:
        changed = False
        for key, deps, s in sols:
            if key not in repo.theorems or not deps <= proved:
                continue
            target = proved if s["proof_type"] == "prove" else disproved
            if key not in target:
                target.add(key)
                changed = True
    graph = {}
    for key, deps, s in sols:
        if s["proof_type"] == "prove":
            graph.setdefault(key, set()).update(deps)
    cycles, seen = [], set()

    def dfs(node, stack):
        if node in stack:
            cyc = stack[stack.index(node):] + [node]
            if frozenset(cyc) not in seen:
                seen.add(frozenset(cyc))
                cycles.append(cyc)
            return
        for nxt in graph.get(node, ()):
            dfs(nxt, stack + [node])

    for node in list(graph):
        dfs(node, [])
    solved_keys = {k for k, _, _ in sols}
    used_by: dict[tuple, set] = {}
    for key, deps, _ in sols:
        for d in deps:
            used_by.setdefault(d, set()).add(key)
    info = {}
    for key, t in repo.theorems.items():
        card = t["card"] or {}
        if key in proved:
            status = "proved"
        elif key in disproved:
            status = "disproved"
        elif card.get("deprecated"):
            status = "deprecated"
        else:
            status = "open"
        info[key] = {"status": status, "has_solution": key in solved_keys,
                     "used_by": sorted(used_by.get(key, [])),
                     "depends_on": sorted({d for k, ds, _ in sols if k == key for d in ds})}
    frontier = [k for k, v in info.items() if v["status"] == "open" and not v["has_solution"]]
    rank = {"goal": 0, "milestone": 1}
    frontier.sort(key=lambda k: (rank.get((repo.theorems[k]["card"] or {}).get("role"), 2), k))
    return {"info": info, "frontier": frontier, "cycles": cycles,
            "contradictions": sorted(proved & disproved)}


def cmd_status(args):
    repo = Repo(args.root)
    st = compute_status(repo)
    counts: dict[str, dict[str, int]] = {}
    for (m, _), v in st["info"].items():
        counts.setdefault(m, {}).setdefault(v["status"], 0)
        counts[m][v["status"]] += 1
    for m, c in sorted(counts.items()):
        goal = (repo.missions.get(m) or {}).get("goal")
        gs = st["info"].get((m, goal), {}).get("status", "?") if goal else "?"
        print(f"{m}: goal={goal} [{gs}]  " + ", ".join(f"{k}={v}" for k, v in sorted(c.items())))
        if gs == "proved":
            print(f"  -> mission {m} is COMPLETE (goal proved).")
    print(f"\nfrontier: {len(st['frontier'])} open theorem(s) without any solution")
    return 0


# --------------------------------------------------------------------------- Lean-level checks
def lake_run(repo: Repo, cmd: list[str]):
    return subprocess.run(cmd, cwd=repo.root, capture_output=True, text=True)


def lean_checks(repo: Repo, rpt: Report, base: str | None):
    if base:
        files = {p for s, p, _ in changed_files(repo, base, "AMR") if p.startswith("Missions/") and p.endswith(".lean")}
    else:
        files = {i["path"] for i in repo.solutions + list(repo.theorems.values()) + repo.definitions}
    items = [i for i in repo.solutions + list(repo.theorems.values()) + repo.definitions if i["path"] in files]
    if not items:
        print("lean: nothing to build")
        return
    mods = sorted(i["module"] for i in items)
    print(f"lean: building {len(mods)} module(s) ...")
    r = lake_run(repo, ["lake", "build", *mods])
    if r.returncode != 0:
        rpt.err("lake build failed:\n" + (r.stdout + r.stderr)[-4000:])
        return
    tmpl = read(Path(__file__).parent / "lean" / "CheckSolution.lean.tmpl")
    tmp = repo.root / ".p2m_tmp"
    tmp.mkdir(exist_ok=True)
    for s in (i for i in items if i in repo.solutions):
        key = (s["mission"], s["slug"])
        t = repo.theorems.get(key)
        if not t or not t["decl"]:
            continue
        text = (tmpl.replace("@SOL_MODULE@", s["module"]).replace("@STMT_MODULE@", t["module"])
                .replace("@TARGET@", t["decl"][0]).replace("@KIND@", s["proof_type"]))
        f = tmp / f"check_{s['module'].replace('.', '_')}.lean"
        f.write_text(text, encoding="utf-8")
        r = lake_run(repo, ["lake", "env", "lean", str(f)])
        if r.returncode != 0 or "P2M_OK" not in r.stdout:
            msg = (r.stdout + r.stderr).strip().replace(str(tmp), ".p2m_tmp")
            rpt.err(f"{s['path']}: Lean-level check failed:\n{msg[-1500:]}")
        else:
            print(f"lean: OK  {s['path']}")


def cmd_check(args):
    repo = Repo(args.root)
    rpt = Report()
    static_checks(repo, rpt)
    if args.base:
        immutability_checks(repo, rpt, args.base)
    if args.lean and not rpt.errors:
        lean_checks(repo, rpt, args.base)
    elif args.lean:
        print("lean: skipped because static checks failed")
    return rpt.show()


# --------------------------------------------------------------------------- audit manifest
def core_files(repo: Repo, mission: str):
    d = repo.root / "Missions" / mission / "Core"
    return sorted(p for p in d.glob("*") if p.suffix in (".lean", ".yaml", ".yml")) if d.is_dir() else []


def manifest_path(repo: Repo, mission: str) -> Path:
    return repo.root / "Missions" / mission / "audit" / "manifest.json"


def cmd_freeze(args):
    repo = Repo(args.root)
    mp = manifest_path(repo, args.mission)
    old = json.loads(read(mp)) if mp.exists() else {"version": 1, "files": {}}
    new = {"version": 1, "files": {}}
    for f in core_files(repo, args.mission):
        rel = f.relative_to(repo.root / "Missions" / args.mission).as_posix()
        h = file_hash(f)
        prev = old["files"].get(rel)
        entry = {"sha256": h, "reviewed_by": [], "reviewed_at": None}
        if prev and prev["sha256"] == h:
            entry = prev
        if args.reviewer and h != (prev or {}).get("sha256") or (args.reviewer and not entry["reviewed_by"]):
            entry["reviewed_by"] = sorted(set(entry["reviewed_by"]) | {args.reviewer})
            entry["reviewed_at"] = dt.date.today().isoformat()
        new["files"][rel] = entry
    mp.parent.mkdir(parents=True, exist_ok=True)
    mp.write_text(json.dumps(new, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    pending = [k for k, v in new["files"].items() if not v["reviewed_by"]]
    print(f"manifest written: {len(new['files'])} file(s); awaiting review: {len(pending)}")
    for k in pending:
        print(f"  pending: {k}")
    return 0


def cmd_guard(args):
    repo = Repo(args.root)
    rpt = Report()
    for m in repo.missions:
        files = core_files(repo, m)
        mp = manifest_path(repo, m)
        if not files:
            continue
        if not mp.exists():
            rpt.err(f"Missions/{m}: Core/ has files but audit/manifest.json is missing (run `freeze`).")
            continue
        man = json.loads(read(mp))["files"]
        on_disk = {f.relative_to(repo.root / "Missions" / m).as_posix(): f for f in files}
        for rel, f in on_disk.items():
            ent = man.get(rel)
            if ent is None:
                rpt.err(f"Missions/{m}/{rel}: not in the audit manifest.")
            elif ent["sha256"] != file_hash(f):
                rpt.err(f"Missions/{m}/{rel}: changed since it was recorded - re-audit and `freeze`.")
            elif args.require_reviewed and not ent.get("reviewed_by"):
                rpt.err(f"Missions/{m}/{rel}: no reviewer recorded.")
        for rel in man:
            if rel not in on_disk:
                rpt.err(f"Missions/{m}/{rel}: listed in manifest but missing on disk.")
    return rpt.show()


# --------------------------------------------------------------------------- claims
def git_user(repo: Repo) -> str:
    r = git(repo.root, "config", "user.name", check=False)
    return r.stdout.strip() or os.environ.get("USER", "unknown")


def remote_claims(repo: Repo) -> dict[str, float]:
    """Return {'Mission/slug': committer-timestamp} for claim branches on origin."""
    r = git(repo.root, "fetch", "origin", f"+refs/heads/{CLAIM_PREFIX}/*:refs/remotes/origin/{CLAIM_PREFIX}/*", check=False)
    out = {}
    refs = git(repo.root, "for-each-ref", "--format=%(refname:short) %(committerdate:unix)",
               f"refs/remotes/origin/{CLAIM_PREFIX}/", check=False).stdout.splitlines()
    for line in refs:
        name, ts = line.rsplit(" ", 1)
        out[name.split(f"origin/{CLAIM_PREFIX}/", 1)[1]] = float(ts)
    return out


def cmd_next(args):
    repo = Repo(args.root)
    st = compute_status(repo)
    claims = {} if args.no_remote else remote_claims(repo)
    now = time.time()
    shown = 0
    for (m, slug) in st["frontier"]:
        if args.mission and m != args.mission:
            continue
        card = repo.theorems[(m, slug)]["card"] or {}
        c = claims.get(f"{m}/{slug}")
        if c is not None and now - c < CLAIM_TTL_HOURS * 3600:
            continue
        tag = card.get("role", card.get("audit", ""))
        print(f"{m}/{slug}  [{tag}]  {str(card.get('description', '')).strip().splitlines()[0][:90]}")
        shown += 1
        if shown >= args.limit:
            break
    if not shown:
        print("nothing unclaimed on the frontier")
    return 0


def cmd_claim(args):
    repo = Repo(args.root)
    key = (args.mission, args.slug)
    if key not in repo.theorems:
        print(f"unknown theorem {args.mission}/{args.slug}")
        return 1
    ref = f"{CLAIM_PREFIX}/{args.mission}/{args.slug}"
    git(repo.root, "fetch", "origin", args.main)
    claims = remote_claims(repo)
    old = claims.get(f"{args.mission}/{args.slug}")
    if old is not None:
        if time.time() - old < CLAIM_TTL_HOURS * 3600:
            print(f"already claimed (less than {CLAIM_TTL_HOURS}h ago): {ref}")
            return 1
        print("existing claim is stale; taking it over")
        git(repo.root, "push", "origin", "--delete", ref)
    tree = git(repo.root, "rev-parse", f"origin/{args.main}^{{tree}}").stdout.strip()
    parent = git(repo.root, "rev-parse", f"origin/{args.main}").stdout.strip()
    msg = f"claim {args.mission}/{args.slug} by {git_user(repo)} at {now_iso()}"
    sha = git(repo.root, "commit-tree", tree, "-p", parent, "-m", msg).stdout.strip()
    r = git(repo.root, "push", "origin", f"{sha}:refs/heads/{ref}", check=False)
    if r.returncode != 0:
        print("claim failed (someone else was first):\n" + r.stderr.strip())
        return 1
    git(repo.root, "checkout", "-B", ref, sha)
    git(repo.root, "branch", "--set-upstream-to", f"origin/{ref}", check=False)
    print(f"claimed. You are now on branch {ref}. Work, then run: python tools/p2m.py submit")
    return 0


def cmd_release(args):
    repo = Repo(args.root)
    ref = f"{CLAIM_PREFIX}/{args.mission}/{args.slug}"
    r = git(repo.root, "push", "origin", "--delete", ref, check=False)
    print(r.stderr.strip() or "released")
    return r.returncode


# --------------------------------------------------------------------------- scaffolding / submit
STUB_TMPL = """import Mathlib.Tactic  -- TODO: replace with targeted imports

theorem {name} : True := by sorry
"""
CARD_TMPL = """id: {slug}
lean_name: {name}
kind: theorem
audit: agent
source: {{ref: ""}}
description: |
  TODO: natural-language statement and the intended formulation.
tags: []
"""


def cmd_new(args):
    root = Path(args.root)
    name = args.lean_name or args.slug
    d = root / "Missions" / args.mission / "Theorems"
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"Thm_{args.slug}.lean"
    if f.exists():
        print(f"{f} already exists")
        return 1
    f.write_text(STUB_TMPL.format(name=name), encoding="utf-8")
    f.with_suffix(".card.yaml").write_text(CARD_TMPL.format(slug=args.slug, name=name), encoding="utf-8")
    print(f"created {f} and its card. Replace the TODOs and the `True` placeholder.")
    return 0


ALLOWED_AGENT = re.compile(r"^Missions/[^/]+/(Theorems|Solutions|Definitions)/[^/]+\.(lean|md|yaml)$")
ALLOWED_CORE = re.compile(r"^Missions/[^/]+/(Core/[^/]+|audit/.+|source/.+|mission\.yaml)$")


def porcelain_paths(repo: Repo) -> list[str]:
    paths = []
    for line in git(repo.root, "status", "--porcelain", "-uall").stdout.splitlines():
        p = line[3:]
        if " -> " in p:
            p = p.split(" -> ")[-1]
        paths.append(p.strip('"'))
    return paths


def cmd_submit(args):
    repo = Repo(args.root)
    branch = git(repo.root, "branch", "--show-current").stdout.strip()
    if branch == args.main:
        print(f"You are on `{args.main}`. Create or claim a branch first (see `claim`).")
        return 1
    paths = porcelain_paths(repo)
    allowed = [p for p in paths if ALLOWED_AGENT.match(p) or (args.include_core and ALLOWED_CORE.match(p))]
    stray = [p for p in paths if p not in allowed]
    if stray:
        print("Refusing to submit: these changed files are outside the allowed folders:")
        for p in stray:
            print(f"  {p}")
        print("Delete or restore them (git restore / git clean), or commit them yourself if intended."
              + ("" if args.include_core else "\nAudited files (Core/, audit/, source/) need --include-core."))
        return 1
    git(repo.root, "fetch", "origin", args.main, check=False)
    if not args.force:
        rpt = Report()
        static_checks(repo, rpt)
        immutability_checks(repo, rpt, f"origin/{args.main}")
        if rpt.show():
            print("fix the errors above (or use --force)")
            return 1
    if allowed:
        git(repo.root, "add", "-A", "--", *allowed)
    if git(repo.root, "diff", "--cached", "--quiet", check=False).returncode != 0:
        git(repo.root, "commit", "-m", args.message)
    r = subprocess.run(["git", "-C", str(repo.root), "push", "-u", "origin", "HEAD"])
    if r.returncode != 0:
        return r.returncode
    if subprocess.run(["which", "gh"], capture_output=True).returncode == 0:
        cmd = ["gh", "pr", "create", "--fill", "--base", args.main]
        if args.template:
            cmd += ["--template", args.template]
        subprocess.run(cmd, cwd=repo.root)
        if args.auto_merge:
            subprocess.run(["gh", "pr", "merge", "--auto", "--squash"], cwd=repo.root)
    else:
        print("pushed. Open a pull request on GitHub for this branch.")
    return 0


# --------------------------------------------------------------------------- read-back
READBACK_SYSTEM = (
    "You are an auditor translating Lean 4 code into ordinary mathematics. You see ONLY Lean code. "
    "Do not guess what the author intended; report what the code literally asserts. "
    "For every binder, hypothesis and instance argument say what it means. Unfold every non-standard "
    "definition. Point out explicitly: edge cases (empty sets/types, zero, n = 0), junk values "
    "(division by zero, truncated subtraction on naturals, default values), implicit assumptions "
    "(typeclasses, decidability, coercions), quantifier order, and anything vacuous or trivially true. "
    "Finish with the theorem written in LaTeX."
)


def definition_context(repo: Repo, mission: str, item) -> list[dict]:
    by_module = {i["module"]: i for i in repo.definitions}
    order, seen = [], set()

    def visit(it):
        for imp in it["imports"]:
            dep = by_module.get(imp)
            if dep and imp not in seen:
                seen.add(imp)
                visit(dep)
                order.append(dep)
    visit(item)
    return order


def cmd_readback(args):
    repo = Repo(args.root)
    out_dir = repo.root / "Missions" / args.mission / "audit" / "readbacks"
    out_dir.mkdir(parents=True, exist_ok=True)
    stubs = [t for (m, _), t in sorted(repo.theorems.items()) if m == args.mission and t["dir"] == "Core"]
    if not stubs:
        print("no audited statements found in Core/")
        return 1
    for t in stubs:
        ctx = definition_context(repo, args.mission, t)
        parts = [f"-- FILE {c['path']}\n{squash_blank(c['code'])}" for c in ctx]
        parts.append(f"-- FILE {t['path']}  (the statement to translate)\n{squash_blank(t['code'])}")
        user = "\n\n".join(parts)
        if args.dry_run:
            print("=" * 70, f"\n[{t['path']}]\n", READBACK_SYSTEM, "\n---\n", user)
            continue
        text = call_chat(args, READBACK_SYSTEM, user)
        head = (f"<!-- model: {args.model}; generated: {now_iso()}; "
                f"input-sha256: {hashlib.sha256(user.encode()).hexdigest()[:16]} -->\n")
        (out_dir / f"{t['module'].split('.')[-1]}.md").write_text(
            head + f"# Read-back: {t['path']}\n\n" + text.strip() + "\n", encoding="utf-8")
        print(f"read-back written for {t['path']}")
    return 0


def squash_blank(code: str) -> str:
    return re.sub(r"\n\s*\n+", "\n", code).strip()


def call_chat(args, system: str, user: str) -> str:
    """Call a model. provider=openai: any OpenAI-compatible server (Ollama, vLLM, LM Studio,
    OpenRouter, OpenAI, ...). provider=anthropic: the Anthropic Messages API (ANTHROPIC_API_KEY)."""
    if args.provider == "anthropic":
        key = os.environ.get("ANTHROPIC_API_KEY") or sys.exit("set ANTHROPIC_API_KEY")
        body = json.dumps({"model": args.model, "max_tokens": 4096, "temperature": 0,
                           "system": system, "messages": [{"role": "user", "content": user}]}).encode()
        req = urllib.request.Request(os.environ.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com") + "/v1/messages", data=body,
                                     headers={"Content-Type": "application/json", "x-api-key": key,
                                              "anthropic-version": "2023-06-01"})
        pick = lambda d: "".join(b.get("text", "") for b in d["content"])
    else:
        payload = {"model": args.model, "temperature": 0,
                   "messages": [{"role": "system", "content": system},
                                {"role": "user", "content": user}]}
        if getattr(args, "no_think", False):
            payload["reasoning_effort"] = "none"   # Ollama maps this to think=false for Qwen3-style models
        body = json.dumps(payload).encode()
        req = urllib.request.Request(args.endpoint.rstrip("/") + "/chat/completions", data=body,
                                     headers={"Content-Type": "application/json",
                                              "Authorization": "Bearer " + os.environ.get("P2M_API_KEY", "none")})
        pick = lambda d: d["choices"][0]["message"]["content"]
    try:
        with urllib.request.urlopen(req, timeout=args.timeout) as r:
            return pick(json.loads(r.read()))
    except (urllib.error.URLError, KeyError, ValueError) as e:
        sys.exit(f"model call failed: {e}")


# --------------------------------------------------------------------------- catalog
def build_catalog(repo: Repo) -> dict:
    st = compute_status(repo)
    entries = []
    for (m, slug), t in sorted(repo.theorems.items()):
        card = t["card"] or {}
        info = st["info"][(m, slug)]
        sols = []
        for s in repo.solutions:
            if (s["mission"], s["slug"]) == (m, slug):
                sols.append({"file": s["path"], "proof_type": s["proof_type"], "author": s["author"],
                             "explanation": read(s["md"]).strip() if s["md"] else "",
                             "imports": sorted(f"{a}/{b}" for a, b in
                                               ({repo.stub_key(i) for i in s["imports"]} - {None}))})
        entries.append({
            "id": f"{m}/{slug}", "mission": m, "slug": slug, "kind": "theorem",
            "lean_name": card.get("lean_name"), "audit": card.get("audit"), "role": card.get("role"),
            "status": info["status"], "description": str(card.get("description", "")).strip(),
            "source": card.get("source"), "tags": card.get("tags") or [],
            "statement": t["raw"].strip(), "file": t["path"],
            "depends_on": [f"{a}/{b}" for a, b in info["depends_on"]],
            "used_by": [f"{a}/{b}" for a, b in info["used_by"]], "solutions": sols})
    for d in repo.definitions:
        card = d["card"] or {}
        entries.append({
            "id": f"{d['mission']}/{Path(d['path']).stem}", "mission": d["mission"],
            "slug": Path(d["path"]).stem, "kind": "definition", "lean_name": card.get("lean_name"),
            "audit": "core" if d["dir"] == "Core" else "agent", "role": None, "status": "defined",
            "description": str(card.get("description", "")).strip(), "source": card.get("source"),
            "tags": card.get("tags") or [], "statement": d["raw"].strip(), "file": d["path"],
            "depends_on": [], "used_by": [], "solutions": []})
    missions = []
    for m, meta in sorted(repo.missions.items()):
        goal = (meta or {}).get("goal")
        missions.append({"id": m, "title": (meta or {}).get("title", m), "goal": goal,
                         "goal_status": st["info"].get((m, goal), {}).get("status") if goal else None,
                         "source": (meta or {}).get("source")})
    return {"generated": now_iso(), "missions": missions, "entries": entries}


SITE_HTML = r"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Formal library</title><style>
:root{--bg:#fff;--fg:#1d1d1f;--mut:#6b6b76;--line:#e3e3e8;--card:#f7f7fa;--ok:#1a7f4b;--open:#8a6d00;--bad:#b3261e;--acc:#3b4cca}
@media(prefers-color-scheme:dark){:root{--bg:#131316;--fg:#ececf1;--mut:#9a9aa8;--line:#2b2b33;--card:#1b1b20;--ok:#4cc38a;--open:#e0b84a;--bad:#ff7b72;--acc:#8c98ff}}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.5 system-ui,sans-serif}
main{max-width:980px;margin:0 auto;padding:20px 16px 60px}h1{margin:0 0 4px;font-size:22px}
.sub{color:var(--mut);margin-bottom:16px}.bar{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px}
input,select{background:var(--card);color:var(--fg);border:1px solid var(--line);border-radius:8px;padding:8px 10px;font:inherit}
input{flex:1;min-width:200px}.mis{display:flex;gap:10px;flex-wrap:wrap;margin-bottom:14px}
.m{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:8px 12px;font-size:13px}
details{border:1px solid var(--line);border-radius:10px;margin:8px 0;background:var(--card)}
summary{cursor:pointer;padding:10px 12px;display:flex;gap:8px;align-items:baseline;flex-wrap:wrap}
.b{font-size:11px;border-radius:99px;padding:1px 8px;border:1px solid currentColor}
.proved{color:var(--ok)}.open{color:var(--open)}.disproved{color:var(--bad)}.deprecated,.defined{color:var(--mut)}
.core{color:var(--acc)}.body{padding:0 14px 12px}pre{background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:10px;overflow:auto;font-size:13px}
.k{color:var(--mut);font-size:12px;text-transform:uppercase;letter-spacing:.04em;margin-top:10px}.mono{font-family:ui-monospace,monospace}
</style></head><body><main><h1>Formal library</h1><div class="sub" id="gen"></div>
<div class="mis" id="mis"></div>
<div class="bar"><input id="q" placeholder="Search names, descriptions, tags, Lean code..."><select id="fm"></select>
<select id="fs"><option value="">any status</option><option>proved</option><option>open</option><option>disproved</option><option>deprecated</option><option>defined</option></select>
<select id="fa"><option value="">any audit</option><option value="core">audited core</option><option value="agent">agent-written</option></select></div>
<div id="cnt" class="sub"></div><div id="list"></div></main>
<script id="data" type="application/json">__DATA__</script><script>
const D=JSON.parse(document.getElementById('data').textContent);
const $=id=>document.getElementById(id);
function el(t,c,x){const e=document.createElement(t);if(c)e.className=c;if(x!==undefined)e.textContent=x;return e}
$('gen').textContent='Generated '+D.generated;
D.missions.forEach(m=>{const d=el('div','m');d.textContent=m.title+' - goal: '+(m.goal_status||'n/a');$('mis').append(d)});
const fm=$('fm');fm.append(new Option('all missions',''));D.missions.forEach(m=>fm.append(new Option(m.id,m.id)));
function field(box,label,text,pre){box.append(el('div','k',label));box.append(pre?el('pre','mono',text):el('div','',text))}
function render(){const q=$('q').value.toLowerCase(),m=fm.value,s=$('fs').value,a=$('fa').value;const L=$('list');L.textContent='';let n=0;
D.entries.forEach(e=>{if(m&&e.mission!==m)return;if(s&&e.status!==s)return;if(a&&e.audit!==a)return;
const hay=(e.id+' '+(e.lean_name||'')+' '+e.description+' '+e.tags.join(' ')+' '+e.statement).toLowerCase();if(q&&!hay.includes(q))return;n++;
const d=document.createElement('details'),su=document.createElement('summary');su.append(el('b','mono',e.id));
su.append(el('span','b '+e.status,e.status));if(e.audit==='core')su.append(el('span','b core','audited'));if(e.role)su.append(el('span','b',e.role));d.append(su);
const b=el('div','body');if(e.description)field(b,'Description',e.description);field(b,'Lean',e.statement,true);
if(e.source&&e.source.ref)field(b,'Source',e.source.ref);if(e.tags.length)field(b,'Tags',e.tags.join(', '));
if(e.depends_on.length)field(b,'Proof uses',e.depends_on.join(', '));if(e.used_by.length)field(b,'Used by',e.used_by.join(', '));
e.solutions.forEach(x=>{field(b,x.proof_type+' ('+x.file+')'+(x.author?' by '+x.author:''),x.explanation||'(no explanation)')});
d.append(b);L.append(d)});$('cnt').textContent=n+' entries'}
['q','fm','fs','fa'].forEach(i=>$(i).addEventListener('input',render));render();
</script></body></html>"""


def cmd_catalog(args):
    repo = Repo(args.root)
    cat = build_catalog(repo)
    out = repo.root / "catalog"
    out.mkdir(exist_ok=True)
    (out / "index.json").write_text(json.dumps(cat, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    site = repo.root / "site"
    site.mkdir(exist_ok=True)
    data = json.dumps(cat, ensure_ascii=False).replace("</", "<\\/")
    (site / "index.html").write_text(SITE_HTML.replace("__DATA__", data), encoding="utf-8")
    print(f"catalog: {len(cat['entries'])} entries -> catalog/index.json, site/index.html")
    return 0


def cmd_search(args):
    cat = build_catalog(Repo(args.root))
    terms = [t.lower() for t in args.terms]
    scored = []
    for e in cat["entries"]:
        hay = {"id": e["id"].lower(), "lean": (e["lean_name"] or "").lower(),
               "desc": e["description"].lower(), "tags": " ".join(e["tags"]).lower(),
               "code": e["statement"].lower()}
        score = sum(3 * (t in hay["id"] or t in hay["lean"]) + 2 * (t in hay["tags"]) +
                    2 * (t in hay["desc"]) + (t in hay["code"]) for t in terms)
        if score:
            scored.append((score, e))
    scored.sort(key=lambda x: -x[0])
    for score, e in scored[: args.limit]:
        first = e["description"].splitlines()[0][:100] if e["description"] else ""
        print(f"{e['id']}  [{e['status']}{', audited' if e['audit'] == 'core' else ''}]  {first}")
    if not scored:
        print("no match - safe to introduce a new statement")
    return 0


# --------------------------------------------------------------------------- main
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", action="version", version=f"p2m {__version__}")
    ap.add_argument("--root", default=str(Path(__file__).resolve().parent.parent), help="repository root")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("check")
    p.add_argument("--base", help="git ref to diff against (e.g. origin/main)")
    p.add_argument("--lean", action="store_true", help="also run lake build and the Lean-level solution check")
    p.set_defaults(fn=cmd_check)

    sub.add_parser("status").set_defaults(fn=cmd_status)

    p = sub.add_parser("next")
    p.add_argument("--mission")
    p.add_argument("--limit", type=int, default=15)
    p.add_argument("--no-remote", action="store_true")
    p.set_defaults(fn=cmd_next)

    for name, fn in (("claim", cmd_claim), ("release", cmd_release)):
        p = sub.add_parser(name)
        p.add_argument("mission")
        p.add_argument("slug")
        p.add_argument("--main", default="main")
        p.set_defaults(fn=fn)

    p = sub.add_parser("new")
    p.add_argument("mission")
    p.add_argument("slug")
    p.add_argument("--lean-name")
    p.set_defaults(fn=cmd_new)

    p = sub.add_parser("submit")
    p.add_argument("-m", "--message", default="Add solution")
    p.add_argument("--main", default="main")
    p.add_argument("--template")
    p.add_argument("--auto-merge", action="store_true")
    p.add_argument("--force", action="store_true", help="skip the rule checks (never skips the folder guard)")
    p.add_argument("--include-core", action="store_true",
                   help="also stage audited files (Core/, audit/, source/, mission.yaml): captains and auditors only")
    p.set_defaults(fn=cmd_submit)

    p = sub.add_parser("freeze")
    p.add_argument("mission")
    p.add_argument("--reviewer", help="record this auditor as having reviewed new/changed files")
    p.set_defaults(fn=cmd_freeze)

    p = sub.add_parser("guard")
    p.add_argument("--require-reviewed", action="store_true")
    p.set_defaults(fn=cmd_guard)

    p = sub.add_parser("readback")
    p.add_argument("mission")
    p.add_argument("--provider", choices=["openai", "anthropic"], default="openai",
                   help="openai = any OpenAI-compatible server (local or hosted); anthropic = Claude API")
    p.add_argument("--endpoint", default="http://localhost:11434/v1",
                   help="base URL for --provider openai (default: local Ollama)")
    p.add_argument("--model", default="qwen2.5:14b", help="e.g. a local model, gpt-..., or claude-sonnet-5-5")
    p.add_argument("--timeout", type=int, default=600)
    p.add_argument("--no-think", action="store_true",
                   help="send reasoning_effort=none (switches off thinking on Ollama/Qwen3; some other servers reject it)")
    p.add_argument("--dry-run", action="store_true", help="print the prompts, call nothing")
    p.set_defaults(fn=cmd_readback)

    sub.add_parser("catalog").set_defaults(fn=cmd_catalog)

    p = sub.add_parser("search", help="keyword search in the library (do this before adding a statement)")
    p.add_argument("terms", nargs="+")
    p.add_argument("--limit", type=int, default=10)
    p.set_defaults(fn=cmd_search)

    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
