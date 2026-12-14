"""Panel v3. Freeze proposals, generate private views, count votes, merge and verify the result."""
from __future__ import annotations

import contextlib
import fcntl
import itertools
import json
import os
from pathlib import Path
import re
import secrets
import unicodedata
import urllib.parse

import panel_support as pn
import panel_v3_final as fin
import panel_v3_vote as vote

Refusal = pn.Refusal
KIND = {"author": "draft", "judge": "ballot", "merger": "merge", "checker": "items"}
PHASES = ("draft", "sealed", "review", "counted", "merge", "check", "selected", "delivered")
WORKING = {"draft": "author", "review": "judge", "merge": "merger", "check": "checker"}
ROLE_LINE = {"author": "You write one of three independent proposals.",
             "judge": "You review three anonymous proposals.",
             "merger": "You merge the best measures into the proposal that won the vote.",
             "checker": "You check a merge made from three anonymous proposals."}
BLOCK = re.compile(r"<!-- p3:([\w-]+) -->\n(.*?)<!-- /p3 -->", re.S)
# no X or Y: those name the checker's pair; no H or S: hard constraints are H1, H2 … and sources S1, S2 …, and a reader
# code equal to one of them would be recoded into a draft name wherever a seat cites that constraint or source
CODE_LETTERS, CODE_DIGITS = "BCDFGJKMPQRTVW", "23456789"

def now():
    return pn.now_utc()


# ------------------------------------------------------------------ store

class Store:
    """Immutable objects by hash, numbered events, HEAD replaced last. An event beyond HEAD is an interrupted write."""

    def __init__(self, session: Path):
        self.dir, self.host = session, session / "host"

    def put(self, obj) -> str:
        raw = obj if isinstance(obj, bytes) else vote.canon(obj)
        name = vote.digest(raw)
        path = self.host / "objects" / name
        if not path.exists():
            pn.write_atomic(path, raw, durable=True)
        return name

    def raw(self, name: str) -> bytes:
        data = (self.host / "objects" / name).read_bytes()
        if vote.digest(data) != name:
            raise Refusal(f"stored object {name[:12]} changed on disk; restore the session from its events")
        return data

    def get(self, name: str):
        return json.loads(self.raw(name))

    def head(self) -> dict:
        path = self.host / "HEAD"
        return json.loads(path.read_bytes()) if path.exists() else {"n": 0, "hash": None}

    def load(self) -> dict:
        head = self.head()
        if not head["n"]:
            raise Refusal(f"no committed state in {self.dir}")
        raw = (self.host / f"events/{head['n']:06d}.json").read_bytes()
        if vote.digest(raw) != head["hash"]:
            raise Refusal(f"event {head['n']} does not match HEAD")
        return json.loads(raw)["state"]

    def history(self):
        """Walk committed events backwards for migration. Ignore abandoned writes past HEAD."""
        head = self.head()
        expected = head["hash"]
        for n in range(head["n"], 0, -1):
            raw = (self.host / f"events/{n:06d}.json").read_bytes()
            if vote.digest(raw) != expected:
                raise Refusal(f"event {n} does not match its successor")
            event = json.loads(raw)
            yield event
            expected = event["parent"]

    def commit(self, state: dict, op: str, note=None) -> None:
        head = self.head()
        n = head["n"] + 1
        path = self.host / f"events/{n:06d}.json"
        if path.exists():       # written before a crash, never reached HEAD: kept aside, the step ran again
            path.rename(path.with_name(f"{n:06d}.abandoned-{secrets.token_hex(4)}.json"))
        raw = vote.canon({"n": n, "parent": head["hash"], "op": op, "at": now(), "note": note, "state": state})
        pn.write_atomic(path, raw, durable=True)
        pn.write_atomic(self.host / "HEAD", vote.canon({"n": n, "hash": vote.digest(raw)}), durable=True)


@contextlib.contextmanager
def locked(session: Path):
    fd = os.open(session, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


class Session:
    """One local, host-only directory per panel."""
    def __init__(self, directory):
        self.dir = Path(directory).resolve()
        self.store = Store(self.dir)

    def common(self, state):
        return {rel: self.store.raw(h) for rel, h in state["common"].items()}

    def common_text(self, state) -> dict:
        return {rel: raw.decode() for rel, raw in self.common(state).items()}


# ------------------------------------------------------------------ init

def rubric_of(path) -> list:
    if not path:
        return [dict(r) for r in vote.RUBRIC]
    rows = json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
    if (not isinstance(rows, list) or len(rows) != 5 or any(
            not isinstance(r, dict) or set(r) != {"criterion", "max"} or not isinstance(r["criterion"], str)
            or type(r["max"]) is not int or r["max"] <= 0 for r in rows) or sum(r["max"] for r in rows) != 100):
        raise Refusal("--rubric needs five {criterion, max} rows with positive whole maxima that add up to 100")
    return rows


def hard_constraints(text: str) -> list:
    """The bullets under the card's hard-constraint heading, else the whole card as one constraint."""
    section = re.search(r"^#{1,6}[ \t]*(?:硬约束|硬性要求|Hard constraints?)[^\n]*\n(.*?)(?=^#{1,6}[ \t]|\Z)", text,
                        re.S | re.M | re.I)
    rows = re.findall(r"^[ \t]{0,3}(?:[-*+]|\d+[.)、])[ \t]*(.+?)(?=\n[ \t]{0,3}(?:[-*+]|\d+[.)、])[ \t]|\n\s*\n|\Z)",
                      section[1], re.S | re.M) if section else []
    rows = [" ".join(r.split()) for r in rows if r.strip()] or ["满足题卡写明的全部要求"]
    return [{"id": f"H{i}", "rule": r, "test": ""} for i, r in enumerate(rows, 1)]

def acceptance_text(kind, question) -> str:
    rule = pn.question_contract(kind)
    rows = "\n".join(f"- {h['id']}: {h['rule']}" for h in hard_constraints(question))
    return (f"# What a good answer to this kind of question shows\n\n{rule['acceptance']}\n\nClose with: "
            f"{rule['closing']}.\n\n# Hard constraints of the question card\n\n{rows}\n")


def scrubber_of(scrub):
    return pn.Scrubber(scrub["names"], [], scrub["terms"], scrub["placeholders"])


def scrub_body(scrubber, obj):
    """One pass over every string of an answer, so that a quote and the text it comes from change alike."""
    if isinstance(obj, str):
        return scrubber.scrub(obj)[0]
    if isinstance(obj, list):
        return [scrub_body(scrubber, v) for v in obj]
    if isinstance(obj, dict):
        return {k: scrub_body(scrubber, v) for k, v in obj.items()}
    return obj


# ------------------------------------------------------------------ slots and views

def generations(state):
    """Seed saved sessions before deleting a slot. Its high-water mark survives even a change of family."""
    gens = state.setdefault("gens", {})
    for name, s in state["slots"].items():
        gens[name] = max(gens.get(name, 0), s["gen"])
    for j in state["jobs"]:
        if type(j.get("gen")) is int:
            gens[j["slot"]] = max(gens.get(j["slot"], 0), j["gen"])
    return gens


def open_slots(state, role, families, names=None, *, cause="substantive"):
    """Fresh slots, or a new generation of existing ones. A generation has its own view, map and codes."""
    gens = generations(state)
    for i, family in enumerate(families, 1):
        name = (names or {}).get(family) or f"{role}-{i}"
        gens[name] = gens.get(name, 0) + 1
        state["pairs"].pop(name, None)
        state["maps"].pop(name, None)
        state["slots"][name] = {"role": role, "family": family, "gen": gens[name], "state": "missing",
                                "opaque": secrets.token_hex(4), "view": None, "job": None, "mode": "main",
                                "accepted": None, "raw": None, "sub": None, "errors": [], "fixes": 0, "why": None,
                                "seal_job": None, "seal": None, "receipt": None, "raw0": None, "cause": cause}


def slots_of(state, role):
    return {k: s for k, s in state["slots"].items() if s["role"] == role}


def remember(state, ref, *, jobs=(), deps=()):
    """Private edges use store references. Two generations may produce identical content."""
    node = state.setdefault("provenance", {}).setdefault(ref, {"jobs": [], "deps": []})
    for key, entries in (("jobs", jobs), ("deps", deps)):
        node[key] = list(dict.fromkeys(node[key] + [v for v in entries if v and v != ref]))
    return ref

def draft_bodies(session, state) -> dict:
    """draft id -> validated body, from the sealed author slots."""
    by_family = {s["family"]: s for s in slots_of(state, "author").values()}
    return {d: session.store.get(by_family[f]["accepted"])["body"] for d, f in state["drafts"].items()}


def seen_texts(session, state) -> list:
    """Every text a later reader or writer may quote besides the drafts: common inputs, sealed ballots, the merge (F11)."""
    store = session.store
    texts = list(session.common_text(state).values())
    texts += [vote.canon(store.get(s["accepted"])["body"]).decode() for s in slots_of(state, "judge").values()
              if s["state"] == "sealed" and s.get("accepted")]
    if state.get("merge"):
        merge = store.get(state["merge"])
        texts += [merge["text"], vote.canon(merge).decode()]     # the merge ledger prose too, not only its text
    return texts


def fresh_codes(state, texts, n) -> list:
    """Codes no reader has seen and no text contains, so recoding between readers can never hit a word."""
    pool = [a + b for a in CODE_LETTERS for b in CODE_DIGITS]
    pool = [c for c in pool if c not in state["codes"]
            and not any(re.search(rf"(?<![A-Za-z0-9]){c}(?![A-Za-z0-9])", t) for t in texts)]
    if len(pool) < n:
        raise Refusal(f"only {len(pool)} unused reader codes remain, {n} needed: the inputs, drafts, ballots or merge "
                      "use most letter-digit words of the code alphabet (" + CODE_LETTERS + " × " + CODE_DIGITS + "). "
                      "Reword code-like tokens in the common inputs (or restart the panel) so fresh codes stay free")
    codes = secrets.SystemRandom().sample(pool, n)
    state["codes"] += codes
    return codes


def reader_map(session, state, slot, stage, labels=None, order=None) -> dict:
    bodies = draft_bodies(session, state)
    cat = session.store.get(state["catalog"])
    docs = [{"id": d, "text": b["text"], "mids": [m["mid"] for m in cat if m["draft"] == d]} for d, b in bodies.items()]
    used = {tuple(v["docs"][k] for k in v["order"]) for v in (session.store.get(h) for h in state["maps"].values())}
    orders = [p for p in itertools.permutations(bodies) if p not in used] or list(itertools.permutations(bodies))
    order = order or list(secrets.choice(orders))
    labels = labels or fresh_codes(state, [b["text"] for b in bodies.values()] + seen_texts(session, state), len(order))
    return vote.make_map({"slot": slot, "basis": state["freeze"], "stage": stage, "docs": docs}, order, labels)


def measures_md(code, body, rows) -> str:
    out = [f"# Measures listed by the author of {code}\n", f"- Basis: {body['basis']}",
           f"- Conditions: {body['conditions']}", f"- Most likely failure: {body['failure']}\n"]
    for item, m in rows:
        out += [f"## {item}", f"- Action: {m['action']}", f"- Place: {code}, line {m['loc']['line']}: “{m['loc']['quote']}”",
                f"- Why: {m['why']}", f"- Conditions: {m['conditions']}", f"- Risk: {m['risk']}\n"]
    return "\n".join(out)


def plan_files(session, state, mp, names=None) -> dict:
    cat = {m["mid"]: m for m in session.store.get(state["catalog"])}
    bodies, files = draft_bodies(session, state), {}
    for code in mp["order"]:
        rows = [(i, cat[mid]) for i, mid in mp["items"].items() if i.rsplit("-", 1)[0] == code]
        files[f"plan/{code}.md"] = bodies[mp["docs"][code]]["text"].encode()
        files[f"plan/{code}.measures.md"] = measures_md(code, bodies[mp["docs"][code]], rows).encode()
    return files


def blocks() -> dict:
    path = Path(__file__).resolve().parents[1] / "references/packets/panel-v3.md"
    return dict(BLOCK.findall(path.read_text(encoding="utf-8")))


def fill(text, **values) -> str:
    for key, value in values.items():
        text = text.replace("{{" + key + "}}", str(value))
    return text


FILE_NOTES = {"question.md": "the question card", "acceptance.md": "what to show, and the hard constraints by number",
              "user-context.md": "how the user works and judges", "lessons.md": "lessons from earlier work"}


NAMED = {"plan/inventory.md": "every measure with its votes, reasons, tests and objections",
         "plan/winner.md": "the winning proposal, the trunk of the merge",
         "plan/winner.measures.md": "the measures the author of the winning proposal listed, with item codes",
         "plan/X.md": "one of the two plans to compare", "plan/Y.md": "the other plan to compare",
         "own/answer.md": "your own earlier answer", "own/plan.md": "your merged plan as it was checked",
         "own/issues.md": "what the two checkers found", "own/form.md": "the form your answer must have",
         "own/ledger.md": "what your merge recorded for every measure, as the checkers read it",
         "ledger.md": "what the merge did with every measure", "diff.md": "the changes between the two plans",
         "nominations.md": "what the judges said about each measure", "instructions.md": "what to do in part 2"}


def file_list(files, prefix="") -> str:
    def note(rel):
        if rel in FILE_NOTES:
            return FILE_NOTES[rel]
        if rel.startswith("evidence/"):
            return "evidence"
        if rel.startswith("b/") and rel[2:] in NAMED:     # the second part of a check, opened at once after a lost answer
            return NAMED[rel[2:]]
        if rel.endswith(".measures.md"):
            return "the measures its author listed, with item codes"
        return NAMED.get(rel, "a proposal")
    return "\n".join(f"- `{prefix}{rel}`: {note(rel)}" for rel in files)


def packet_text(state, slot, files, body_blocks, engine, gated=True, **values) -> bytes:
    """gated=False: a checker job that seals nothing (a correction, or part 1 sealed in an earlier session)."""
    s = state["slots"][slot]
    b = blocks()
    if state.get("voting") != vote.RANKED:
        b["judge"] = b["judge-legacy"]
    material = ("Read-only material for every seat, read in place: "
                + ", ".join(f"`{m['root']}`" for m in state["material"]) + "\n\n") if state["material"] else ""
    text = "\n".join([b["common"], *(b[name] for name in body_blocks)])
    return fill(text, ROLE_LINE=ROLE_LINE[s["role"]], FILES=file_list(files), MATERIAL=material,
                TOOLS="Use only the supplied text. No external tools are required.", LANGUAGE=state["language"], VIEW_ID=s["view"], **values).encode()


def rubric_md(rubric) -> str:
    return "\n".join(f"{i}. {r['criterion']}: 0 to {r['max']}" for i, r in enumerate(rubric, 1))


def inventory_md(state, count, mp, reason_maps, winner) -> str:
    """The inventory as the merger sees it: counts and reasons, never which judge or family."""
    code = {mid: item for item, mid in mp["items"].items()}
    by_id = {d: k for k, d in mp["docs"].items()}
    out = ["# Inventory of measures\n", "`priority` = at least two judges want it kept. `test` = one supporter or a proposed "
           "test. `review` = nobody supports it.\n"]
    t = count["tally"]
    if t.get("rank_changed") or t.get("dissent"):     # the vote and the scores disagree: say so, without who scored what
        out.append("Note on the vote: " + "".join([
            "the ranking by mean score without each author family's own score differs from the ranking by all scores. "
            if t.get("rank_changed") else "",
            "Proposals whose mean score without their author family's own score is not below the winner's: "
            + ", ".join(by_id[d] for d in t.get("dissent") or []) + "." if t.get("dissent") else ""]) + "\n")
    for r in count["inventory"]:
        item = code.get(r["mid"]) or extra_code(mp, r, by_id)
        writer = reason_maps[r["reasons"][0]["family"]] if not r["listed"] and r["reasons"] else None
        action = vote.recode(r["action"], writer, mp) if writer else r["action"]
        out += [f"## {item} ({r['priority']})", f"- Action: {action}",
                f"- Place: {by_id[r['draft']]}, line {r['loc']['line']}: “{r['loc']['quote']}”",
                f"- Keep: {len(r['support'])} · test: {len(r['trial'])} · against: {len(r['against'])}"
                + ("" if r["listed"] else " · added by a judge, not listed by the author")]
        out += [f"- Combines: {by_id.get(c['doc'], c['doc'])}, line {c['line']}: “{c['quote']}”"
                for c in r.get("combination") or []]
        for x in r["reasons"]:
            say = lambda t: vote.recode(t, reason_maps[x["family"]], mp) if t else t
            out.append(f"  - {x['advice']}: {say(x['reason'])}" + "".join(
                f" {label}: {say(x[k])}" for k, label in (("benefit", "Gain"), ("conditions", "When"), ("cost", "Cost"),
                                                         ("insertion", "Where"), ("test", "Test"),
                                                         ("assumption", "Hypothesis")) if x.get(k) and x[k] != "-"))
        out.append("")
    return "\n".join(out)


def extra_code(mp, row, by_id):
    """A measure a judge added has no number from the author. Its code is stable for this reader and kept in the map."""
    extras = mp.setdefault("extras", {})
    for item, mid in extras.items():
        if mid == row["mid"]:
            return item
    item = f"{by_id[row['draft']]}-E{len(extras) + 1}"
    extras[item] = row["mid"]
    return item


def all_items(mp) -> dict:
    return {**mp["items"], **mp.get("extras", {})}


REPAIR_NOTE = ("\nThis is a repair. `own/plan.md` is your merged plan as two independent checkers read it, and "
               "`own/issues.md` is what they found. Clear every material issue or show with evidence why it is "
               "wrong, test the repaired part, leave everything else as it is, and give the complete answer again.\n")


def publish(session, state, slot) -> dict:
    """The complete view of one slot: files, packet body, map and gate. Pure in the state, apart from fresh codes."""
    s, store = state["slots"][slot], session.store
    if s["role"] in ("merger", "checker"):
        check_inputs(session, state)
    files, common = {}, session.common(state)
    files.update(common)
    engine = seat_of(state, s["family"])["engine"]
    s["view"] = s["view"] or vote.digest([slot, s["gen"], state["epoch"], secrets.token_hex(8)])[:12]
    if s["mode"] != "main":
        return publish_fix(session, state, slot, files, engine)
    gate = None
    if s["role"] == "author":
        packet = packet_text(state, slot, files, ["author"], engine)
    elif s["role"] == "judge":
        mp = store.get(state["maps"][slot])
        files.update(plan_files(session, state, mp))
        packet = packet_text(state, slot, files, ["judge"], engine, RUBRIC=rubric_md(state["rubric"]), DOC1=mp["order"][0],
                             DOC2=mp["order"][1], DOC3=mp["order"][2])
    elif s["role"] == "merger":
        count = store.get(state["count"])
        winner = count["tally"]["leaders"][0]
        if slot not in state["maps"]:
            others = [d for d in state["drafts"] if d != winner]
            secrets.SystemRandom().shuffle(others)
            texts = [b["text"] for b in draft_bodies(session, state).values()] + seen_texts(session, state)
            mp = reader_map(session, state, slot, "merge", ["winner", *fresh_codes(state, texts, 2)], [winner, *others])
        else:
            mp = store.get(state["maps"][slot])
        maps = {state["slots"][j]["family"]: store.get(state["maps"][j]) for j in slots_of(state, "judge")}
        files.update(plan_files(session, state, mp))
        files["plan/inventory.md"] = inventory_md(state, count, mp, maps, winner).encode()
        state["maps"][slot] = store.put(mp)
        repair = ""
        if state["repairs"]:
            merge = store.get(state["merge"])
            frame = repair_frame(session, state, mp)
            files["own/plan.md"] = merge["text"].encode()
            files["own/issues.md"] = issues_md(session, state, mp, frame=frame).encode()
            led, src, dst, _, _ = frame
            files["own/ledger.md"] = ledger_md(led, dst,
                                               {"original": "winner (the trunk)", "merged": "own/plan.md"},
                                               count=count, judge_maps=maps, merger_map=src).encode()
            repair = REPAIR_NOTE
        packet = packet_text(state, slot, files, ["merger"], engine, REPAIR=repair, DOC1=mp["order"][1])
    else:
        packet, gate = publish_checker(session, state, slot, files, engine)
    return {"files": files, "packet": packet, "gate": gate, "map": state["maps"].get(slot)}


def publish_checker(session, state, slot, files, engine):
    check_inputs(session, state)
    store, s = session.store, state["slots"][slot]
    merge, led = store.get(state["merge"]), store.get(state["ledger"])
    if slot not in state["pairs"]:
        sides = ["original", "merged"]
        secrets.SystemRandom().shuffle(sides)
        text = {"original": merge["original"]["text"], "merged": merge["text"]}
        pair = {k: {"role": r, "sha": vote.digest(text[r].encode()), "text": text[r]} for k, r in zip("XY", sides)}
        pair["hash"] = vote.digest([slot, s["gen"], pair["X"]["sha"], pair["Y"]["sha"]])
        pair["common"] = session.common_text(state)
        state["pairs"][slot] = store.put(pair)
        mp = reader_map(session, state, slot, "check")
        by_id = {d: k for k, d in mp["docs"].items()}
        for r in store.get(state["count"])["inventory"]:
            if r["mid"] not in mp["items"].values():
                extra_code(mp, r, by_id)
        for i, n in enumerate(led["new"], 1):
            mp.setdefault("extras", {})[f"NEW-{i}"] = n["mid"]
        state["maps"][slot] = store.put(mp)
    pair, mp = store.get(state["pairs"][slot]), store.get(state["maps"][slot])
    files["plan/X.md"], files["plan/Y.md"] = pair["X"]["text"].encode(), pair["Y"]["text"].encode()
    side = {pair[k]["role"]: k for k in "XY"}
    release = plan_files(session, state, mp)
    mmap = merger_map_of(session, state)
    jmaps = {state["slots"][j]["family"]: store.get(state["maps"][j]) for j in slots_of(state, "judge")
             if state["maps"].get(j)}
    release["ledger.md"] = ledger_md(led, mp, side, count=store.get(state["count"]), judge_maps=jmaps,
                                     merger_map=mmap).encode()
    release["nominations.md"] = nominations_md(session, state, mp).encode()
    release["diff.md"] = f"# {side['original']} to {side['merged']}\n\n```diff\n{led['diff']}\n```\n".encode()
    hard = "; ".join(f"{h['id']} {h['rule']}" for h in state["hard"])
    release["instructions.md"] = fill(blocks()["checker-items"], ORIGINAL=side["original"], MERGED=side["merged"],
                                      HARD=hard, VIEW_ID=s["view"],
                                      FILES=file_list([f for f in release], "b/")).encode()
    if s["seal_job"]:          # the comparison is sealed already (a lost second part): the rest opens at once
        if not eligible_seal(session, state, slot, release):
            raise Refusal("unverified comparison or changed release. Restart the checker blind")
        files.update({f"b/{k}": fill(v.decode(), RECEIPT=s["receipt"]).encode() for k, v in release.items()})
        return packet_text(state, slot, files, ["checker-sealed"], engine, gated=False), None
    return packet_text(state, slot, files, ["checker"], engine, SEAL="Include the view ID in the JSON."), {"pair": pair,
                                                                                              "release": release}


def publish_fix(session, state, slot, files, engine):
    """A correction job: the seat's own answer, the exact errors, and the texts it quoted from. Nothing new to judge."""
    s, store = state["slots"][slot], session.store
    if s["role"] == "checker" and not eligible_seal(session, state, slot):
        raise Refusal("no verified comparison for this correction. Restart the checker blind")
    mode, s["mode"] = s["mode"], "main"
    try:
        view = publish(session, state, slot)
    finally:
        s["mode"] = mode
    files = dict(view["files"])
    if view["gate"]:
        raise Refusal("the blind comparison is still open")
    files["own/answer.md"] = store.raw(s["raw"])
    errors = "\n".join(f"- `{e['pointer']}`: {e['detail']}" for e in s["errors"])
    if mode == "resubmit":
        files["own/form.md"] = resubmit_form(session, state, slot, files, view["map"])
        packet = packet_text(state, slot, files, ["resubmit"], engine, gated=False,
                             ERRORS="; ".join(e["detail"] for e in s["errors"]))
    else:
        packet = packet_text(state, slot, files, ["repair"], engine, gated=False, ERRORS=errors,
                             TARGET=vote.digest(store.get(s["sub"])["body"]))
    return {"files": files, "packet": packet, "gate": None, "map": view["map"]}


def resubmit_form(session, state, slot, files, map_ref) -> bytes:
    """The form exactly as the main job showed it (F1): a checker's is its rendered part-2 instructions, receipt
    included; a judge's and a merger's role block take the values publish() gives them."""
    s = state["slots"][slot]
    if s["role"] == "checker":
        return files["b/instructions.md"]
    values = {}
    if s["role"] in ("judge", "merger"):
        mp = session.store.get(map_ref)
        values = ({"RUBRIC": rubric_md(state["rubric"]), "DOC1": mp["order"][0],
                   "DOC2": mp["order"][1], "DOC3": mp["order"][2]} if s["role"] == "judge" else
                  {"REPAIR": REPAIR_NOTE if state["repairs"] else "", "DOC1": mp["order"][1]})
    template = "judge-legacy" if s["role"] == "judge" and state.get("voting") != vote.RANKED else s["role"]
    return fill(blocks()[template], VIEW_ID=s["view"], **values).encode()


def novelty_map(mp, led) -> dict:
    """A temporary copy of a map that also names the merge's own new items (`L.new[].item` -> mid)."""
    work = json.loads(json.dumps(mp))
    known = set(all_items(work).values())
    for i, n in enumerate(led["new"], 1):
        if n["mid"] not in known:
            work.setdefault("extras", {})[n.get("item") or f"N{i}"] = n["mid"]
    return work


def merger_map_of(session, state):
    merger = state["slots"]["merger-1"]
    record = session.store.get(merger["accepted"])
    ref = record.get("map_hash") or state["maps"].get("merger-1")
    if not ref or record["ledger"]["hash"] != session.store.get(state["ledger"])["hash"]:
        raise Refusal("the checker needs the original merger's map and ledger")
    return session.store.get(ref)


def checker_maps(led, merger, checker, merged):
    """Include the merged text alongside the inventory when recoding a merger's reference to self."""
    src = novelty_map(merger, led)
    src["docs"]["self"] = "merged"
    return src, {**checker, "docs": {**checker["docs"], merged: "merged"}}


def ledger_md(led, mp, side, *, count=None, judge_maps=None, merger_map=None) -> str:
    """The merge ledger in one reader's frame (M5): every origin, new item with its assumption, both records and each
    conflict with its evidence; the merger's prose is recoded from the map it wrote in into this reader's map.

    `side` names the original and merged documents for this reader; `merger_map` is the map the ledger was written
    in (default: `mp`, the merger's own view); `judge_maps` ({family: map}) recode judge-written text when present."""
    if merger_map is not None and side["merged"] in ("X", "Y"):
        src, dst = checker_maps(led, merger_map, mp, side["merged"])
    else:
        src = novelty_map(merger_map or mp, led)
        dst = mp if merger_map is not None and merger_map is not mp else src
    say = (lambda t: vote.recode(t, src, dst) if isinstance(t, str) and t and dst is not src else t)
    code = {mid: item for item, mid in all_items(dst).items()}
    code.update({n["mid"]: n.get("item") or f"N{i}" for i, n in enumerate(led["new"], 1) if n["mid"] not in code})
    by_id = {d: k for k, d in dst["docs"].items()}
    winner = (count or {}).get("tally", {}).get("leaders", [None])[0]

    def doc(d):
        if d in ("self", "merged"):
            return side["merged"]
        if d == winner or d == "original":
            return side["original"]
        return by_id.get(d, d)

    def at(ref):
        where = f"line {ref['line']}" if ref.get("line") else "the quoted place"
        return f"{doc(ref.get('doc'))}, {where}: “{ref.get('quote')}”"
    support = {r["mid"]: r.get("support") or [] for r in (count or {}).get("inventory", [])}
    judge_maps, novel = judge_maps or {}, {n["mid"]: n for n in led["new"]}
    # a measure a judge added (listed=False) carries that judge's words and codes: recode from the adding judge's map
    adder = {r["mid"]: next((x.get("family") for x in r.get("reasons") or [] if x.get("family")), None)
             for r in (count or {}).get("inventory", []) if not r.get("listed", True)}

    def action(r):
        fam = adder.get(r["mid"])
        if fam and judge_maps.get(fam) and isinstance(r["action"], str):
            return vote.recode(r["action"], judge_maps[fam], dst)
        return say(r["action"]) if r["mid"] in novel else r["action"]
    out = ["# Ledger of the merge\n"]
    for r in led["rows"]:
        out.append(f"## {code.get(r['mid'], r['mid'][:8])}\n- Action: {action(r)}\n- Judges who want it kept: {r['support']}")
        if r["mid"] in novel:           # a merge-created item: its own words, places and assumption
            out.append(f"- New in the merge. Assumption: {say(novel[r['mid']].get('assumption') or '(none given)')}")
        for o in r.get("origins") or []:
            if isinstance(o, dict):
                out.append(f"- Origin: {at(o)}")
        for fam in support.get(r["mid"], []):
            if isinstance(fam, dict) and fam.get("why") and judge_maps.get(fam.get("family")):
                out.append(f"- A judge's reason: {vote.recode(fam['why'], judge_maps[fam['family']], dst)}")
        for key, name in (("before", side["original"]), ("after", side["merged"])):
            p = r[key]
            dest = f" at line {p['dest']['line']}: “{p['dest']['quote']}”" if p["dest"] else ""
            evidence = [at({**e, "doc": e.get("doc") or ("original" if key == "before" else "self")})
                        for group in p.get("evidence") or [] for e in (group if isinstance(group, list) else [group])
                        if isinstance(e, dict)]
            out.append(f"- {name}: {p['status']}{dest}. {say(p['why'])}" + "".join(
                f" {label}: {say(p[k])}." for k, label in (("implementation", "Implementation"), ("test", "Test"),
                                                          ("result", "Result"), ("missing", "Missing"),
                                                          ("criterion", "Criterion")) if p.get(k))
                       + (" The merger marks it critical: the plan's conclusion depends on it." if p.get("critical") else "")
                       + (f" Evidence: {'; '.join(evidence)}." if evidence else ""))
        out.append("")
    for c in led["conflicts"]:
        out.append("## Conflict " + ", ".join(code.get(i, i) for i in c["items"])
                   + f"\n- Step: {say(c['step'])}\n- Same input: {say(c['input'])}\n- Trade-off: {say(c['tradeoff'])}"
                   + f"\n- Resolution: {say(c['resolution'])}")
        out += [f"- Evidence: {at(e)}" for group in c.get("evidence") or []
                for e in (group if isinstance(group, list) else [group]) if isinstance(e, dict)]
        out.append("")
    return "\n".join(out)


def nominations_md(session, state, mp) -> str:
    count = session.store.get(state["count"])
    maps = {state["slots"][j]["family"]: session.store.get(state["maps"][j]) for j in slots_of(state, "judge")}
    work = json.loads(json.dumps(mp))
    return inventory_md(state, count, work, maps, None).replace("# Inventory of measures", "# What the judges said")


def repair_frame(session, state, mp):
    """A repair has fresh codes. Keep the prior merger's local novelties out of the new inventory."""
    checks = [session.store.get(h) for h in state["last_reports"]]
    led, prior = session.store.get(state["ledger"]), {}
    maps = reader_maps_of(session, state, checks, prior=prior)
    if led["hash"] not in prior or any(c["ledger"] != led["hash"] for c in checks):
        raise Refusal("the repair lacks its original merger ledger and reader maps")
    return led, novelty_map(prior[led["hash"]][1], led), novelty_map(mp, led), checks, maps


def issues_md(session, state, mp, *, frame=None) -> str:
    """Both reports for the merger, without saying which checker wrote what, in the merger's own codes."""
    check_inputs(session, state)
    led, src, mp, checks, maps = frame or repair_frame(session, state, mp)
    code = {mid: item for item, mid in all_items(mp).items()}
    by_id = {d: k for k, d in mp["docs"].items()}
    plan = {"merged": "own/plan.md", "original": "plan/winner.md"}
    # A generated difference quotes the merger's claim and the checker's finding.
    # Rebuild it from the two originals, as in the public rendering.
    judges = {s["family"]: maps["ballots"][s["accepted"]] for s in slots_of(state, "judge").values()}
    added = {r["mid"]: judges[r["reasons"][0]["family"]] for r in session.store.get(state["count"])["inventory"]
             if not r["listed"] and r["reasons"]}
    writer = ({}, lambda t: vote.recode(t, src, mp))
    rows = [{**fin._translate({k: v for k, v in r.items() if k != "action"}, writer),
             "action": vote.recode(r["action"], added.get(r["mid"], src), mp)} for r in led["rows"]]
    shown = {"hash": led["hash"], "rows": rows}
    out = ["# Findings of two independent checkers\n"]
    for i, report in enumerate(checks, 1):
        cmap = maps["reports"][report["hash"]]
        checker = (cmap["docs"], lambda t: vote.recode(t, cmap, mp))
        r = fin._display_check(report, checker, led, shown)

        def where(ref):
            doc = ref.get("doc")
            name = plan.get(doc) or by_id.get(doc, doc)
            return f"{name}, line {ref.get('line')}: “{ref.get('quote')}”"
        out.append(f"## Checker {i}")
        for x in r["issues"]:
            if x["kind"] != "improvement":
                out.append(f"- [{x['impact']}] {x['kind']} in {plan.get(x.get('variant'), x.get('variant'))} "
                           f"{code.get(x.get('mid'), '')}: {x['why']} Fix: {x['fix']}")
                out += [f"  - at {where(ref)}" for ref in x.get("refs") or []]
        for x in r["omissions"]:
            out.append(f"- [{x['impact']}] omission: {x['action']}" + (f" (at {where(x['loc'])})" if x.get("loc") else ""))
        if r.get("disagreement"):
            out.append(f"- Open dispute: {r['disagreement']}")
        out.append("")
    return "\n".join(out)


def seat_of(state, family):
    return next(s for s in state["lineup"] if s["family"] == family)

def open_work(state) -> dict:
    """The current phase's slots that still owe an accepted answer."""
    role = WORKING.get(state["phase"])
    return {k: s for k, s in slots_of(state, role).items() if s["state"] not in ("sealed", "absent")} if role else {}

def read_answer(session, state, slot, raw) -> dict:
    """Parsed submission: a first answer, the same answer given again, or a patch applied to the stored one."""
    s, store = state["slots"][slot], session.store
    if s["mode"] == "patch":
        patch = vote.parse(raw, {"kind": "patch", "view": s["view"]})
        old = store.get(s["sub"])
        allowed = [e["pointer"] for e in s["errors"]]
        sub = dict(old, body=vote.apply_patch(old["body"], vote.validate("patch", patch["body"], {}), allowed))
    else:
        s["sub"] = None
        sub = vote.parse(raw, {"kind": KIND[s["role"]], "view": s["view"]})
        if s["mode"] == "resubmit":     # the first unreadable answer pins every judgment it shows (M4)
            first = store.raw(s["raw0"])
            got = same_content(first, sub["body"], KIND[s["role"]],     # raises on a known change (M4)
                               sources=sub["sources"], view=sub["view"])
            if got is None:             # too broken to compare: a fresh answer, recorded as a replacement
                sub = dict(sub, format_repair={"kind": "replacement", "first": s["raw0"],
                                               "why": "the first answer could not be compared field by field"})
        sub = dict(sub, body=scrub_body(scrubber_of(state["scrub"]), sub["body"]))
    s["sub"] = store.put(sub)
    return sub


def same_content(old: bytes, body, kind: str = "merge", *, sources=None, view=None):
    """Field-by-field resend check (M4): raise on any known changed judgment; None means not comparable.

    `read_answer` calls this with the seat's kind, sources and issued view; the default kind serves offline
    harnesses that check a merger resend."""
    got = vote.changed_fields(old, kind, body, sources=sources, view=view)
    if got:
        raise vote.Bad(got)
    return got


def accept(session, state, slot, sub) -> dict:
    """Validate one parsed answer in its own reader's frame and return the sealed record."""
    s, store = state["slots"][slot], session.store
    common = session.common_text(state)
    head = {"slot": slot, "family": s["family"], "job": s["job"], "gen": s["gen"], "sources": sub["sources"],
            "format_repair": sub.get("format_repair"), "at": now()}
    if s["role"] == "author":
        return dict(head, body=vote.validate("draft", sub["body"], {"common": common}))
    head["map_hash"] = state["maps"][slot]
    mp = store.get(head["map_hash"])
    bodies = draft_bodies(session, state)
    docs = {code: bodies[d]["text"] for code, d in mp["docs"].items()}
    cat = {m["mid"]: m for m in store.get(state["catalog"])}
    if s["role"] == "judge":
        items = {i: {"doc": i.rsplit("-", 1)[0], "action": cat[mid]["action"], "quote": cat[mid]["loc"]["quote"]}
                 for i, mid in mp["items"].items()}
        body = vote.validate("ballot", sub["body"], {"voting": frozen(session, state).get("voting", vote.LEGACY),
                                                     "rubric": state["rubric"], "docs": docs, "items": items,
                                                     "common": common})
        return dict(head, body=body, basis=state["freeze"])
    if s["role"] == "merger":
        count = store.get(state["count"])
        inv = {r["mid"]: r for r in count["inventory"]}
        items = {i: {"doc": i.rsplit("-", 1)[0], "mid": mid, "support": len(inv[mid]["support"]),
                     "priority": inv[mid]["priority"]} for i, mid in all_items(mp).items()}
        body = fin.validate("merge", sub["body"], {"docs": docs, "common": common, "items": items})
        winner = mp["docs"]["winner"]
        merge = dict(fin.decode_merge(body, {**mp, "items": all_items(mp)}), family=s["family"],
                     original={"draft": winner, "version": vote.digest(bodies[winner]), "text": bodies[winner]["text"]})
        merge["hash"] = vote.digest(merge)
        return dict(head, merge=merge, ledger=fin.ledger(count, merge))
    pair, seal, led = store.get(state["pairs"][slot]), store.get(s["seal"]), store.get(state["ledger"])
    ctx = {"X": pair["X"]["text"], "Y": pair["Y"]["text"], "roles": {k: pair[k]["role"] for k in "XY"}, "common": common,
           "docs": docs, "items": all_items(mp), "hard": [h["id"] for h in state["hard"]], "receipt": s["receipt"],
           "ledger": led}
    body = fin.validate("items", sub["body"], ctx)
    # Compare echoed mechanisms in their original vocabulary. A correction is still
    # the checker's wording, so its report must render through the checker's map.
    merged = next(doc for doc, role in ctx["roles"].items() if role == "merged")
    merger, checker = checker_maps(led, merger_map_of(session, state), mp, merged)
    rows = {row["mid"]: row for row in led["rows"]}
    for variant in body["variants"]:
        side = fin.SIDE[ctx["roles"][variant["doc"]]]
        for finding in variant["findings"]:
            name = finding["implementation"]
            original = rows[finding["mid"]][side]["implementation"]
            if name and original and echoes(name, original, merger, checker):
                finding["implementation"] = original
    return dict(head, report=fin.check(led, seal, body, pair, s["family"]))


def echoes(name, original, merger, checker) -> bool:
    """Whether a checker's implementation name repeats the ledger's (M04, F6). First against the value the checker
    was shown, so a literal like impl-X or a merger's own novelty name is kept exactly; else recoded into the
    merger's frame. Wording no map can carry over is the checker's own correction, never an error sent back."""
    normal = lambda text: " ".join(text.split()).casefold()  # same equality as F._carried
    try:
        if normal(name) == normal(vote.recode(original, merger, checker)):
            return True
    except vote.Bad:
        pass
    try:
        return normal(vote.recode(name, checker, merger)) == normal(vote.recode(original, merger, merger))
    except vote.Bad:
        return False

def need(state, phase):
    if state["phase"] != phase:
        raise Refusal(f"this step belongs to phase {phase}; the session is in {state['phase']}")
    gaps = open_work(state)
    if gaps:
        raise Refusal("still open: " + ", ".join(f"{k} ({s['state']})" for k, s in gaps.items()))



def cmd_seal(session, state, args) -> int:
    need(state, "draft")
    store = session.store
    drafts = [{"id": d, "version": vote.digest(b), "family": state["drafts"][d], "body": b}
              for d, b in draft_bodies(session, state).items()]
    cat = vote.catalog(drafts)
    state["catalog"] = store.put(cat)
    freeze = {"epoch": state["epoch"], "question": state["common"]["question.md"], "rubric": vote.digest(state["rubric"]),
              "common": vote.digest(state["common"]), "catalog": state["catalog"],
              "material": [],
              "drafts": {d["id"]: {"version": d["version"], "family": d["family"]} for d in drafts}}
    if "voting" in state:
        freeze["voting"] = state["voting"]
    state["freeze"] = store.put(freeze)
    remember(state, state["freeze"], deps=[s["accepted"] for s in slots_of(state, "author").values()])
    state["phase"] = "sealed"
    store.commit(state, "seal")
    print(f"three drafts sealed, {len(cat)} listed measures")
    return 0


def cmd_review(session, state, args) -> int:
    need(state, "sealed")
    families = [s["family"] for s in state["lineup"]]
    secrets.SystemRandom().shuffle(families)
    open_slots(state, "judge", families)
    for slot in slots_of(state, "judge"):
        state["maps"][slot] = session.store.put(reader_map(session, state, slot, "review"))
    state["phase"] = "review"
    session.store.commit(state, "review")
    return 0


def frozen(session, state):
    data = session.store.get(state["freeze"])
    if data.get("voting", vote.LEGACY) != state.get("voting", vote.LEGACY):
        raise Refusal("voting method differs from the sealed session. Restore the original session")
    return dict(data, hash=state["freeze"])


def ballots_of(session, state) -> list:
    out = []
    for slot, s in slots_of(state, "judge").items():
        rec = session.store.get(s["accepted"])
        out.append(vote.decode({"hash": s["accepted"], "family": s["family"], "basis": rec["basis"],
                                "map_hash": rec["map_hash"], "status": "active", "body": rec["body"]},
                               dict(session.store.get(rec["map_hash"]), hash=rec["map_hash"])))
    return out


def cmd_count(session, state, args) -> int:
    need(state, "review")
    ballots = ballots_of(session, state)
    count = {"tally": vote.tally(frozen(session, state), ballots),
             "inventory": vote.nominations(session.store.get(state["catalog"]), ballots),
             "ballots": sorted(b["hash"] for b in ballots)}
    count["hash"] = vote.digest(count)
    state.update(count=session.store.put(count), phase="counted", disclosed=True)
    remember(state, state["count"], deps=[state["freeze"], *count["ballots"]])
    t = count["tally"]
    if state.get("structural"):
        state["disposition"] = "failed"
    elif len(t["leaders"]) != 1:
        state["disposition"] = "tie"
    else:
        state["disposition"] = "open"
    session.store.commit(state, "count")
    if t.get("voting") == vote.RANKED:
        print(f"{t['status']}: {', '.join(t['leaders'])}; 3-2-1 points "
              + " ".join(f"{r['draft']}={r['points']}" for r in t["rows"]))
    else:
        print(f"{t['status']}: {', '.join(t['leaders'])}; first votes "
              + " ".join(f"{r['draft']}={r['votes']}" for r in t["rows"]) + "; external means "
              + " ".join(f"{r['draft']}={r['external'] / 2:g}" for r in t["rows"]))
    return 0


def cmd_merge(session, state, args) -> int:
    check_inputs(session, state)
    need(state, "counted")
    leaders = session.store.get(state["count"])["tally"]["leaders"]
    if state["disposition"] == "tie" or len(leaders) != 1:
        raise Refusal("the vote is tied: there is no trunk to merge into. Use deliver for the tie report, and take the "
                      "choice to the user when one plan must be carried out")
    leader = leaders[0]
    open_slots(state, "merger", [state["drafts"][leader]])
    state["phase"] = "merge"
    session.store.commit(state, "merge")
    return 0


def cmd_check(session, state, args) -> int:
    check_inputs(session, state)
    need(state, "merge")
    merger = slots_of(state, "merger")["merger-1"]
    rec = session.store.get(merger["accepted"])
    state.update(merge=session.store.put(rec["merge"]), ledger=session.store.put(rec["ledger"]), phase="check")
    remember(state, state["merge"], deps=[merger["accepted"]])
    remember(state, state["ledger"], deps=[merger["accepted"], state["merge"], state["count"]])
    old = {s["family"]: k for k, s in slots_of(state, "checker").items()}
    for k in old.values():
        state["maps"].pop(k, None)
        state["pairs"].pop(k, None)
    open_slots(state, "checker", [s["family"] for s in state["lineup"] if s["family"] != merger["family"]], old)
    session.store.commit(state, "check")
    return 0


def reports_of(session, state) -> list:
    return [session.store.get(s["accepted"])["report"] for s in slots_of(state, "checker").values()
            if s["state"] == "sealed"]


def cmd_select(session, state, args) -> int:
    check_inputs(session, state)
    if state["phase"] != "check" or open_work(state):
        need(state, "check")
    checks = reports_of(session, state)
    eligible = set(state["drafts"].values()) - {state["slots"]["merger-1"]["family"]}
    if any(r["checker"] not in eligible for r in checks) or any(
            session.store.get(s["accepted"])["report"]["checker"] != s["family"]
            for s in slots_of(state, "checker").values() if s["state"] == "sealed"):
        raise Refusal("an ineligible family supplied a checker report")
    sel = selection_of(session, state, checks)
    refs = [session.store.put(c) for c in checks]
    state["selection"] = remember(state, session.store.put(sel), deps=[state["ledger"], *refs])
    out = sel["outcome"]
    for k, sl in slots_of(state, "checker").items():
        if sl["state"] == "sealed" and k in state["maps"]:
            state.setdefault("report_maps", {})[session.store.get(sl["accepted"])["report"]["hash"]] = state["maps"][k]
    if out == "repair":
        state["repairs"] += 1
        state["last_reports"] = refs
        state["old_reports"] += state["last_reports"]
        merger = slots_of(state, "merger")["merger-1"]
        open_slots(state, "merger", [merger["family"]])
        state["phase"] = "merge"
    elif out == "incomplete":
        state["disposition"] = "incomplete"
    elif out == "invalid":
        state["disposition"] = "failed"
    else:
        state["phase"], state["disposition"] = "selected", "pending" if out in ("conditional", "unresolved") else "open"
    session.store.commit(state, "select", out)
    print(f"selection: {out}" + "".join(f"\n- {r}" for r in sel["reasons"]))
    return 0 if out not in ("incomplete", "invalid") else 1


def selection_of(session, state, checks):
    trials = [r["mid"] for r in session.store.get(state["count"])["inventory"] if r["priority"] == "test"]
    return fin.select(session.store.get(state["ledger"]), checks,
                      {"repairs": state["repairs"], "structural": state["structural"], "trialMids": trials})

def bundle_of(session, state) -> dict:
    """Everything the rendered files may say, resolved from sealed records."""
    store = session.store
    led, sel = store.get(state["ledger"]), store.get(state["selection"])
    # reports on earlier versions come along: a defect found there and repaired keeps its finder, stale verdicts do not
    # (a repair that changed nothing has the same ledger: its first reports are replaced by the second ones)
    old = [r for r in map(store.get, state["old_reports"]) if r["ledger"] != led["hash"]]
    count, checks = store.get(state["count"]), reports_of(session, state) + old
    merge = store.get(state["merge"])
    prior = {}
    maps = reader_maps_of(session, state, checks, prior=prior)
    codes = {c: d for h in reader_maps(session, state) for c, d in store.get(h)["docs"].items() if c != "winner"}
    projection = fin.project(sel, led)
    return {"session": state["sid"], "question": session.common(state)["question.md"].decode(), "rubric": state["rubric"], "codes": codes,
            "hard": state["hard"], "selection": sel, "projection": projection, "count": count, "ledger": led,
            "checks": checks, "credit": fin.credit(projection, count, checks, ledger=led, prior_ledgers=prior), "ballots": ballots_of(session, state),
            "readerMaps": maps, "priorLedgers": prior,
            "drafts": {d: {"family": state["drafts"][d], "version": vote.digest(b), "text": b["text"]}
                       for d, b in draft_bodies(session, state).items()},
            "texts": {"original": merge["original"]["text"], "merged": merge["text"]},
            "merge": {k: merge[k] for k in ("family", "original", "constraints", "new", "conflicts")},
            "usage": usage_rows(state), "limits": state["limits"] + accounting_note(state), "repairs": state["repairs"],
            "structural": state["structural"], "trialMids": [r["mid"] for r in count["inventory"] if r["priority"] == "test"],
            "sources": [{"record": s["accepted"], "role": s["role"], "family": s["family"],
                         "sources": session.store.get(s["accepted"]).get("sources") or []}
                        for s in state["slots"].values() if s["state"] == "sealed" and s["accepted"]]}


def reader_maps_of(session, state, checks=None, *, prior=None) -> dict:
    """Private writer maps. A reused slot is evidence only at the original acceptance."""
    store = session.store
    out = {"ballots": {}, "reports": {}, "merger": None, "sources": {}}
    jobs = {j["job"]: j for j in state["jobs"]}
    wanted = {r["hash"] for r in checks} if checks is not None else None
    ledgers = {r["ledger"] for r in checks or ()}
    accepted = {s["accepted"]: s["role"] for s in state["slots"].values()
                if s["state"] == "sealed" and s["accepted"]}
    records = dict.fromkeys((a["id"] for a in state["artifacts"] if a["kind"] == "items"), "checker")
    if prior is not None:
        records.update(dict.fromkeys((a["id"] for a in state["artifacts"] if a["kind"] == "merge"), "merger"))
    records.update(accepted)
    for ref, role in records.items():
        rec = store.get(ref)
        report = rec.get("report", {}).get("hash")
        if ref not in accepted and wanted is not None and report not in wanted and rec.get("ledger", {}).get("hash") not in ledgers:
            continue
        mp = None
        if role != "author":
            job, slot = rec["job"], rec["slot"]
            row = jobs.get(job, {})
            pins = {h for h in (rec.get("map_hash"), state.get("report_maps", {}).get(report),
                                row.get("map"), (row.get("pins") or {}).get("mapHash")) if h}
            if len(pins) != 1:
                raise Refusal(f"missing or conflicting original reader map for {slot}, job {job}")
            mp = store.get(pins.pop())
            if mp.get("slot") != slot or (row and row["slot"] != slot):
                raise Refusal(f"wrong original reader map for {slot}, job {job}")
        if ref in accepted:
            out["sources"][ref] = mp
        if role == "judge":
            out["ballots"][ref] = mp
        elif role == "merger" and ref not in accepted:
            prior[rec["ledger"]["hash"]] = (rec["ledger"], mp)
        elif role == "merger":
            out["merger"] = mp
        elif role == "checker":
            out["reports"][report] = mp
    return out


def reader_maps(session, state) -> list:
    """Maps from current and superseded rounds."""
    return sorted(set(state["maps"].values()) | set(state.get("report_maps", {}).values())
                  | {j["map"] for j in state["jobs"] if j.get("map")})


def usage_rows(state):
    return [dict(role=j["role"], family=j["family"], category=j["stage"], gen=j["gen"],
                 outcome=j["outcome"], run_id=j["job"]) for j in state["jobs"]]


def public_usage(state):
    return [{k: r[k] for k in ("category", "role", "gen", "outcome")} for r in usage_rows(state)]


def accounting_note(state):
    return ["次数按收到的答复统计，模型身份、用量与费用由调用方核对。"]


def export(session, state, files: dict, kind: str) -> Path:
    outer = session.dir / "results"
    for name, raw in files.items():
        pn.write_atomic(outer / name, raw, durable=True)
    for name, raw in files.items():
        if (outer / name).read_bytes() != raw:
            raise Refusal(f"exported file differs from its source: {name}")
    record = {"kind": kind, "dir": "results", "at": now(), "files": {k: vote.digest(v) for k, v in files.items()}}
    state["delivered"] = record
    remember(state, session.store.put(record), deps=[state["selection"], state["count"], *state["old_reports"]])
    return outer


def draft_files(session, state) -> dict:
    names = fin.public_names(state["drafts"], [])["draft"]
    return {f"drafts/{names[d]}.md": b["text"].encode() for d, b in draft_bodies(session, state).items()}


def cmd_deliver(session, state, args) -> int:
    check_inputs(session, state)
    tied = state["count"] and len(session.store.get(state["count"])["tally"]["leaders"]) != 1
    if state["phase"] == "counted" and state["disposition"] == "tie" and tied:
        files = tie_files(session, state)
    else:
        need(state, "selected")
        bundle = bundle_of(session, state)
        files = fin.render(bundle)
        fin.verify_delivery(bundle, files)      # render writes drafts/ and every undelivered candidate itself
    where = export(session, state, files, state["disposition"])
    state["phase"] = "delivered"
    session.store.commit(state, "deliver")
    print(f"delivered: {where}")
    return 0


def tie_files(session, state) -> dict:
    """A tie, in stable names only: no judge family, no reader's private code (M7)."""
    count = session.store.get(state["count"])
    t = count["tally"]
    pub = fin.public_names(state["drafts"], count["inventory"])       # one naming order with delivery and partial
    names = {d: pub["draft"][d] for d in sorted(state["drafts"])}
    ballots = ballots_of(session, state)
    if (vote.tally(frozen(session, state), ballots) != t or len(t["leaders"]) < 2
            or sorted(b["hash"] for b in ballots) != count["ballots"]
            or vote.nominations(session.store.get(state["catalog"]), ballots) != count["inventory"]):
        raise Refusal("the tie does not match the sealed ballots")
    public = public_map(pub)
    judges = {b["hash"]: pub["judge"][b["family"]] for b in ballots}
    family_label = pub["judge"]
    if t.get("voting") == vote.RANKED:
        lines = ["# 会商结果：最高积分并列", "", "并列方案：" + "、".join(names[d] for d in t["leaders"]),
                 "", "每位评委按名次给3、2、1分。最高积分相同，保留并列。", ""]
        lines += fin.rank_table(t, ballots, names, family_label)
        lines += ["", "## 各评委的百分制评分与理由", "", "| 评委 | " + " | ".join(names.values()) + " | 首选 |",
                  "|---|" + "---:|" * len(names) + "---|"]
    else:
        lines = ["# 会商结果：并列，没有唯一主体", "", "并列方案：" + "、".join(names[d] for d in t["leaders"]), "",
                 "| 方案 | 第一票 | 三家均分 | 去本家均分 |", "|---|---:|---:|---:|"]
        lines += [f"| {names[r['draft']]} | {r['votes']} | {r['full'] / 3:.2f} | {r['external'] / 2:.2f} |" for r in t["rows"]]
        lines.append("")
        lines.append("去掉本家评分后名次有变化。" if t.get("rank_changed") else "去掉本家评分后名次没有变化。")
        lines += ["", "## 各评委的总分与理由", "", "| 评委 | " + " | ".join(names.values()) + " | 第一票 |",
                  "|---|" + "---:|" * len(names) + "---|"]
    displayed, reasons = [], []
    for b in ballots:
        mp = session.store.get(session.store.get(b["hash"])["map_hash"])
        say = lambda text: vote.recode(text, mp, public)
        lines.append(f"| {judges[b['hash']]} | " + " | ".join(str(b["scores"][d]["total"]) for d in names)
                     + f" | {names[b['first']]} |")
        row = b["scores"][b["first"]]
        reasons.append(f"- {judges[b['hash']]}首选{names[b['first']]}：{say(b['first_why'])} 主要不足：{say(row['defect'])}")
        ranking = [names[d] for d in b.get("ranking", [])]
        displayed.append({**({"ranking": ranking, "points": dict(zip(ranking, (3, 2, 1)))} if ranking else {}),
                          "judge": judges[b["hash"]], "first": names[b["first"]], "why": say(b["first_why"]),
                          "totals": {names[d]: b["scores"][d]["total"] for d in names},
                          "parts": {names[d]: b["scores"][d]["parts"] for d in names},
                          "scores": {names[d]: {k: say(b["scores"][d][k]) for k in ("strongest", "defect")}
                                     for d in names},
                          "refs": {names[d]: [{"doc": names.get(ref.get("doc"), ref.get("doc")),
                                               **{k: ref[k] for k in ("line", "quote") if k in ref}}
                                              for ref in b["scores"][d].get("refs") or []] for d in names},
                          "none": {names[d]: say(why) for d, why in b["none"].items()}})
    lines += ["", *reasons, "", "## 并列方案里得到支持的措施", ""]
    leaders = [names[d] for d in t["leaders"]]
    inventory = public_inventory(session, state)
    nominations = [r for r in inventory if r["draft"] in leaders and r["reasons"]]
    kept = [r for r in nominations if r["support"] or r["trial"]]
    for r in kept:
        lines.append(f"- {r['name']}：{r['action']}（{len(r['support'])}家要求保留，{len(r['trial'])}家建议试验，"
                     f"{len(r['against'])}家反对）")
        lines.extend(f"  - {x['family']}（{x['advice']}）：{x['reason']}" for x in r["reasons"])
    if not kept:
        lines.append("- 没有措施得到支持")
    tests = [{"item": r["name"], "judge": x["family"], "test": x["test"], "cost": x["cost"]}
             for r in kept for x in r["reasons"] if x["advice"] == "值得试验" and x.get("test") not in (None, "", "-")]
    # Ballots supply proposals and cost descriptions, never verified comparative results.
    lines += ["", "## 候选检验", ""]
    if tests:
        lines.extend(f"- {x['item']}（{x['judge']}）：{x['test']}。成本：{x['cost']}" for x in tests)
        lines.append("尚未验证这些检验能否区分并列方案，也没有可比的成本证据来确定哪项最便宜。")
    else:
        lines.append("评委未提出候选检验，仍缺少区分并列方案的依据。")
    lines += ["", "必须只实施一个方案时，取舍交用户决定。"]
    record = {"tally": {**t, "rows": [{**{k: v for k, v in r.items() if k != "family"}, "draft": names[r["draft"]]}
                                      for r in t["rows"]],
                        "leaders": leaders, "dissent": [names[d] for d in t.get("dissent") or []],
                        "first": {family_label[k]: names[v] for k, v in t["first"].items()}},
              "ballots": displayed, "nominations": inventory, "candidateTests": tests, "verifiedCheapest": None,
              "sources": tie_sources(session, state, pub, public),
              "measures": [{"draft": r["draft"], "name": r["name"], "mid": r["mid"], "action": r["action"],
                            "support": len(r["support"]), "trial": len(r["trial"]), "against": len(r["against"])}
                           for r in kept],
              "usage": public_usage(state)}
    lines.extend(accounting_note(state))
    return {"summary.md": ("\n".join(lines) + "\n").encode(), "record.json": vote.canon(record), **draft_files(session, state)}


TIE_MASK = re.compile(r"〔名隐[0-9]+〕")


def tie_sources(session, state, pub, public):
    """Sealed authors' and judges' sources under public names, judge findings recoded, URLs and paths blinded (M7)."""
    store, rows = session.store, []
    scrubber = scrubber_of(state["scrub"])

    def recoded(t, mp):
        try:
            return vote.recode(t, mp, public)
        except vote.Bad:        # a code that cannot be shown publicly: withhold the note, never the private alias
            return "[source note withheld: it names a code that has no public form]"
    for s in state["slots"].values():
        if s["state"] != "sealed" or s["role"] not in ("author", "judge") or not s.get("accepted"):
            continue
        rec = store.get(s["accepted"])
        if s["role"] == "author":
            label = pub["draft"][next(d for d, f in state["drafts"].items() if f == s["family"])]
            say = lambda t: t
        else:
            label, mp = pub["judge"][s["family"]], store.get(rec["map_hash"])
            say = lambda t, mp=mp: recoded(t, mp)
        # the session's blind-text rules apply to public source prose too: "I am <model>" names no family (W4D 11);
        # the numbered placeholder becomes one fixed word here, so equal numbers cannot pair a judge with a draft
        rows.append({"record": label, "role": s["role"], "family": label,
                     "sources": [{**x, "finding": TIE_MASK.sub("〔名隐〕", scrubber.scrub(say(tie_note(
                         state, scrubber, x.get("finding"))))[0])} for x in rec.get("sources") or []]})
    rows.sort(key=lambda r: (r["role"], r["record"]))
    # AC3 Finding 5: a source's own id, date and locator are free text and can carry a reader code, model or file
    # name. Public ids are sequential (SRC-n in this order; the sealed records in the store are the private lookup),
    # dates are validated and every locator is screened whole.
    n = 0
    for r in rows:
        for x in r["sources"]:
            n += 1
            x.update(id=f"SRC-{n}", date=tie_date(x.get("date")), url=tie_locator(state, scrubber, x.get("url")))
    return fin._sources(rows)


TIE_WITHHELD = "〔来源路径已隐去〕"


def tie_note(state, scrubber, value) -> str:
    """A source note keeps its prose; an embedded link that tie_locator would withhold, and any percent-encoded
    token whose decoded forms name a code, model or family, become TIE_WITHHELD (AC5 3: recoding cannot see a code
    behind %20, so the note is screened as the url field is)."""
    text = str(value or "")
    text = re.sub(r"(?i)https?://\S+",
                  lambda m: TIE_WITHHELD if tie_locator(state, scrubber, m[0]) == TIE_WITHHELD else m[0], text)
    return re.sub(r"\S*%[0-9A-Fa-f]{2}\S*",
                  lambda m: TIE_WITHHELD if tie_names(state, scrubber)(m[0]) else m[0], text)


def tie_date(value) -> str:
    """An ISO calendar date (YYYY, YYYY-MM or YYYY-MM-DD) stays; anything else is 未注明."""
    import datetime
    text = str(value or "").strip()
    m = re.fullmatch(r"(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?", text)
    if m:
        try:
            datetime.date(int(m[1]), int(m[2] or 1), int(m[3] or 1))
            return text
        except ValueError:
            pass
    return "未注明"


def tie_locator(state, scrubber, value) -> str:
    """A public https URL without query, fragment or user info stays when nothing in it names a scrubbed term, a
    reader code, a seat model or a family; any other locator (local path, basename, other scheme) that does is
    withheld, and a harmless local one keeps only its basename."""
    raw = str(value or "")
    if not raw.strip():
        return ""
    names_any = tie_names(state, scrubber)
    if names_any(raw):
        return TIE_WITHHELD
    web = re.fullmatch(r"(?i)https://([^/\s?#]+)(/[^\s?#]*)?(?:[?#]\S*)?", raw.strip())
    if web:
        url = "https://" + web[1].rsplit("@", 1)[-1] + (web[2] or "")
        return TIE_WITHHELD if names_any(url) else url
    if re.match(r"(?i)[a-z][a-z0-9+.-]*://", raw.strip()):
        return TIE_WITHHELD
    return fin._source_url(raw)


def tie_names(state, scrubber):
    """The test of tie_locator and tie_note: does a text, literally or percent-decoded, name a scrubbed term, a
    reader code, a seat model or a family?"""
    names = [*(state.get("codes") or []),
             *(x for st in state.get("lineup") or [] for x in (st.get("model"), st.get("family")))]

    def names_any(text):
        # the literal text and each percent-decoded form (up to three passes, until stable): an encoded separator
        # such as %20 must not hide a reader code, model or family from the boundary test (AC4 Blocker 5); text
        # still changing after the third pass is withheld, never screened short (fail closed)
        forms = [text]
        for _ in range(3):
            nxt = urllib.parse.unquote(forms[-1])
            if nxt == forms[-1]:
                break
            forms.append(nxt)
        if urllib.parse.unquote(forms[-1]) != forms[-1]:
            return True
        for form in forms:
            folded = unicodedata.normalize("NFKC", form).casefold()
            if (scrubber.scrub(form)[1] or scrubber.scrub(unicodedata.normalize("NFKC", form))[1]
                    or any(re.search(rf"(?<![0-9a-z]){re.escape(str(c).casefold())}(?![0-9a-z])", folded)
                           for c in names if c)
                    or re.search(r"anthropic|openai|google|claude|codex|gemini", folded)):
                return True
        return False
    return names_any


def public_map(pub):
    return {"docs": {v: k for k, v in pub["draft"].items()}, "items": {v: k for k, v in pub["item"].items()}}

def public_inventory(session, state) -> list:
    """The post-count inventory in public names (M7): drafts, measures and judges by F.public_names, judge prose
    recoded from each judge's own map; no family and no reader code leaves the host."""
    store = session.store
    count = store.get(state["count"])
    pub = fin.public_names(state["drafts"], count["inventory"])
    public = public_map(pub)
    maps = {s["family"]: store.get(store.get(s["accepted"])["map_hash"])
            for s in slots_of(state, "judge").values() if s.get("accepted")}
    say = lambda fam, t: vote.recode(t, maps[fam], public) if isinstance(t, str) and t else t
    judge = lambda f: pub["judge"][f]
    doc = lambda x: {**x, "doc": pub["draft"].get(x.get("doc"), x.get("doc"))} if isinstance(x, dict) else x
    out = []
    for r in count["inventory"]:
        first = (r.get("reasons") or [{}])[0].get("family")
        row = {**r, "draft": pub["draft"][r["draft"]], "name": pub["item"][r["mid"]],
               "action": r["action"] if r.get("listed") else say(first, r["action"])}
        for k in ("support", "trial", "against"):
            if isinstance(r.get(k), list):
                row[k] = [judge(f) for f in r[k]]
        if isinstance(r.get("loc"), dict):
            row["loc"] = doc(r["loc"])
        if isinstance(r.get("combination"), list):
            row["combination"] = [doc(x) for x in r["combination"]]
        row["reasons"] = [{**{k: say(x.get("family"), v) if isinstance(v, str) and k not in ("family", "advice")
                              else v for k, v in x.items()}, "family": judge(x.get("family"))}
                          for x in r.get("reasons") or []]
        out.append(row)
    return out

def eligible_seal(session, state, slot, release=None):
    record = state["slots"][slot]
    if not record.get("seal"):
        return False
    seal = session.store.get(record["seal"])
    pair = session.store.get(state["pairs"][slot])
    return (seal["pair"] == pair["hash"] and seal["hash"] == record["receipt"]
            and vote.digest({k: v for k, v in seal.items() if k != "hash"}) == seal["hash"]
            and (release is None or record["release"] == {k: vote.digest(v) for k, v in release.items()}))


def check_inputs(session, state):
    if sorted(state["drafts"].values()) != sorted(vote.FAMILIES):
        raise Refusal("missing or repeated family")
    for slot, s in state["slots"].items():
        if s["state"] != "sealed":
            continue
        record = session.store.get(s["accepted"])
        if (record["family"], record["slot"], record["gen"]) != (s["family"], slot, s["gen"]):
            raise Refusal("mismatched submission for " + slot)
        if s["role"] == "checker" and not eligible_seal(session, state, slot):
            raise Refusal("missing or invalid blind comparison for " + slot)
