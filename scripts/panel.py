#!/usr/bin/env python3
"""LLMPanelist — a local host for the three-family v3 panel."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile

import panel_support as support
import panel_v3 as core
import panel_v3_final as final
import panel_v3_vote as vote
from panel_support import Refusal

ROOT = Path(__file__).resolve().parents[1]
NAMES = ["Anthropic", "Claude", "OpenAI", "Codex", "GPT", "ChatGPT", "Google", "Gemini", "AGY"]
STEPS = {"draft": core.cmd_seal, "sealed": core.cmd_review, "review": core.cmd_count,
         "counted": core.cmd_merge, "merge": core.cmd_check, "check": core.cmd_select,
         "selected": core.cmd_deliver}


def source(path):
    path = Path(path)
    if not path.is_file() or path.is_symlink() or path.name.startswith("."):
        raise Refusal("supply a regular, non-hidden UTF-8 file")
    text = path.read_text(encoding="utf-8")
    if not text.strip() or "\x00" in text:
        raise Refusal("empty or binary input")
    return text


def start(session, args):
    scrub = {"names": NAMES, "terms": args.keep_term, "placeholders": {}}
    cleaner = core.scrubber_of(scrub)
    card = support.blind_text(cleaner, source(args.question), "question")
    common = {"question.md": card, "acceptance.md": core.acceptance_text(args.kind, card)}
    for i, path in enumerate(args.evidence, 1):
        common[f"evidence/E{i}.txt"] = support.blind_text(cleaner, source(path), f"E{i}", exact=True)
    rubric = core.rubric_of(args.rubric)
    for row in rubric:
        support.blind_text(cleaner, row["criterion"], "rubric", exact=True)
    families = list(vote.FAMILIES)
    secrets.SystemRandom().shuffle(families)
    limits = ["席位仅按所给材料回答。身份遮盖不能消除文风线索。模型与会话隔离由主持人负责。"]
    if args.keep_term:
        limits.append("保留了指定词语，匿名性可能减弱。")
    if args.command == "demo":
        limits.insert(0, "离线演示，全部回答来自示例脚本，未调用任何模型。")
    session.dir.mkdir(mode=0o700, parents=True, exist_ok=False)
    with core.locked(session.dir):
        state = {"protocol": "v3", "voting": vote.RANKED, "sid": secrets.token_hex(12), "epoch": 1, "phase": "draft",
                 "disposition": "open", "kind": args.kind, "language": args.language,
                 "demo": args.command == "demo", "created_at": core.now(), "rubric": rubric,
                 "common": {k: session.store.put(v.encode()) for k, v in common.items()},
                 "hard": core.hard_constraints(card), "limits": limits, "material": [], "scrub": scrub,
                 "lineup": [{"family": f, "engine": f} for f in vote.FAMILIES],
                 "drafts": {f"d{i}": fam for i, fam in enumerate(families, 1)}, "codes": [], "slots": {},
                 "maps": {}, "pairs": {}, "artifacts": [], "jobs": [], "repairs": 0, "old_reports": [],
                 "freeze": None, "catalog": None, "count": None, "merge": None, "ledger": None,
                 "selection": None, "structural": None, "delivered": None}
        core.open_slots(state, "author", families)
        session.store.commit(state, "init")


def advance(session):
    """Resume deterministic transitions even after an interruption between two commits."""
    state = session.store.load()
    while state["phase"] != "delivered" and not core.open_work(state):
        if state["disposition"] in ("failed", "incomplete"):
            raise Refusal("checks did not clear the plans. Inspect the session before starting again")
        step = core.cmd_deliver if state["disposition"] == "tie" else STEPS[state["phase"]]
        if step(session, state, None):
            raise Refusal("review incomplete. No final plan selected")
    return state


def stage(s):
    if s["mode"] != "main":
        return s["mode"]
    return "compare" if s["role"] == "checker" and not s["seal"] else core.KIND[s["role"]]


def status(state):
    print(f'phase={state["phase"]} disposition={state["disposition"]}')
    for rule in state["hard"]:
        print(rule["id"], rule["rule"])
    for name, s in core.open_work(state).items():
        print(name, s["family"], stage(s), s["why"] or "")


def issue(session, state, slot):
    if slot not in core.open_work(state):
        raise Refusal("choose a pending slot from status")
    s = state["slots"][slot]
    view = core.publish(session, state, slot)
    if view["gate"]:
        s["release"] = {k: vote.digest(v) for k, v in view["gate"]["release"].items()}
    packet = {"instructions": core.fill(view["packet"].decode(), JOB=s["opaque"]),
              "files": {k: v.decode() for k, v in view["files"].items()}}
    raw = json.dumps(packet, ensure_ascii=False, indent=2).encode()
    if s["state"] != "issued":
        s.update(state="issued", job=secrets.token_hex(12), packet=session.store.put(raw))
        session.store.commit(state, "issue", slot)
    elif raw != session.store.raw(s["packet"]):
        raise Refusal("packet changed since dispatch. Restore the original protocol files")
    return raw


def submit(session, state, slot, raw):
    """Accept only the current packet. A comparison commits before we generate part two."""
    s = core.open_work(state).get(slot)
    if not s or s["state"] != "issued":
        raise Refusal("no outstanding packet for this slot")
    raw.decode("utf-8")
    store = session.store
    job = {"slot": slot, "stage": stage(s), "map": state["maps"].get(slot), "raw": store.put(raw),
           **{k: s[k] for k in ("role", "family", "job", "gen", "packet")}}
    if job["stage"] == "compare":
        body = vote._load(raw.decode().strip())
        if not isinstance(body, dict) or body.pop("view", None) != s["view"]:
            raise Refusal("wrong comparison view")
        pair = store.get(state["pairs"][slot])
        seal = final.compare_seal(pair, core.scrub_body(core.scrubber_of(state["scrub"]), body))
        s.update(seal=store.put(seal), receipt=seal["hash"], seal_job=s["job"], state="missing")
    else:
        if s["mode"] != "patch":
            s["raw"] = job["raw"]
            s["raw0"] = s["raw0"] or job["raw"]
        try:
            sub = core.read_answer(session, state, slot, raw)
            result = core.accept(session, state, slot, sub)
        except vote.Bad as error:
            job["outcome"] = "correction"
            state["jobs"].append(job)
            if s["mode"] != "patch" or s["sub"] != store.get(s["correction"])["sub"]:
                s.update(errors=error.errors, mode="patch" if s["sub"] else "resubmit")
                s["correction"] = store.put({"sub": s["sub"]})
            s.update(state="repair", fixes=s["fixes"] + 1, why=str(error)[:500])
            store.commit(state, "correction", slot)
            raise
        s.update(state="sealed", accepted=store.put(result), errors=[], why=None, mode="main")
        state["artifacts"].append({"id": s["accepted"], "kind": core.KIND[s["role"]]})
    state["jobs"].append(dict(job, outcome="ok"))
    store.commit(state, "submit", slot)


def run(session, adapter, budget):
    """The adapter receives exactly one role packet on stdin. No shell interpolation."""
    for _ in range(budget):
        state = advance(session)
        if state["delivered"]:
            return 0
        slot, s = next(iter(core.open_work(state).items()))
        raw = issue(session, state, slot)
        print(slot, s["family"], stage(s), flush=True)
        with tempfile.TemporaryDirectory() as cwd:
            proc = subprocess.run([sys.executable, str(adapter), s["family"], stage(s)],
                                  cwd=cwd, input=raw, stdout=subprocess.PIPE, timeout=1800)
        if proc.returncode or not proc.stdout.strip():
            raise Refusal(f"adapter failed for {slot}. The packet is still pending")
        submit(session, state, slot, proc.stdout)
    state = advance(session)
    status(state)
    return 0 if state["delivered"] else 1


def verify(session, state):
    if not state["delivered"]:
        raise Refusal("no delivery yet")
    events = list(session.store.history())
    if events[-1]["parent"] is not None or events[0]["state"] != state:
        raise Refusal("inconsistent history")
    core.check_inputs(session, state)
    for j in state["jobs"]:
        for k in ("packet", "raw"):
            session.store.raw(j[k])
    folder = session.dir / "results"
    data = {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}
    if state["disposition"] == "tie":
        if core.tie_files(session, state) != data:
            raise Refusal("tie report changed")
    else:
        final.verify_delivery(core.bundle_of(session, state), data)
    if {k: vote.digest(v) for k, v in data.items()} != state["delivered"]["files"]:
        raise Refusal("result files changed")
    print(f"verified {len(data)} files and {len(events)} events")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    commands = ap.add_subparsers(dest="command", required=True)
    for name in ("init", "status", "packet", "submit", "run", "verify", "demo"):
        sub = commands.add_parser(name, allow_abbrev=False)
        sub.add_argument("directory", type=Path, help="private session directory (new for init or demo)")
        if name == "demo":
            sub.set_defaults(question=ROOT / "examples/question.md", evidence=[], rubric=None,
                             kind="design", language="Chinese", keep_term=[])
        if name == "init":
            sub.add_argument("--question", required=True)
            sub.add_argument("--evidence", action="append", default=[])
            sub.add_argument("--rubric", type=Path)
            sub.add_argument("--kind", choices=support.QUESTION_KINDS, default="design")
            sub.add_argument("--language", default="Chinese")
            sub.add_argument("--keep-term", action="append", default=[])
        if name in ("packet", "submit"):
            sub.add_argument("slot")
        if name == "submit":
            sub.add_argument("answer", type=Path)
        if name == "run":
            sub.add_argument("--adapter", required=True, type=Path, help="trusted Python adapter")
            sub.add_argument("--max-calls", type=int, default=11)
    args = ap.parse_args(argv)
    session = core.Session(args.directory)
    try:
        if args.command in ("init", "demo"):
            start(session, args)
        with core.locked(session.dir):
            if args.command == "demo":
                return run(session, ROOT / "examples/scripted.py", 11)
            if args.command == "run":
                return run(session, args.adapter.resolve(strict=True), args.max_calls)
            if args.command == "packet":
                raw = issue(session, session.store.load(), args.slot)
                sys.stdout.buffer.write(raw + b"\n")
                return 0
            if args.command == "submit":
                submit(session, session.store.load(), args.slot, args.answer.read_bytes())
            state = advance(session) if args.command != "verify" else session.store.load()
            if args.command == "verify":
                verify(session, state)
            else:
                status(state)
    except FileExistsError:
        print("Choose a fresh directory for a new panel", file=sys.stderr)
        return 2
    except (Refusal, ValueError, OSError, subprocess.TimeoutExpired) as exc:
        print("panel:", exc, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
