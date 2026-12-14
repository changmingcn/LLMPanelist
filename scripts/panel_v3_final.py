"""Panel protocol v3, final stage: the merge ledger, the sealed blind comparison, the item check, the selection, the
contributions and the files the user reads.

Pure functions: no file, clock, random or network use. Every number a rendered file states is counted here from the
sealed records, and `verify_delivery` counts it again before anything is handed over."""
from copy import deepcopy
import difflib
import math
import re

from panel_v3_vote import Bad, FAMILIES, RANKED, _recoder, canon, digest, resolve_loc

ADOPTED, HAD, REJECTED, PENDING = STATUS = ("采纳", "原有", "否决", "待验")
CARRIED = (ADOPTED, HAD)                                  # statuses that claim a place in the text
SIDE = {"original": "before", "merged": "after"}          # role of a text -> its column of the ledger
NAME = {"original": "原胜稿", "merged": "整合稿"}
VERDICT, IMPACT = ("pass", "fail", "unknown"), ("material", "minor")
KINDS = ("hard", "regression", "omission", "conflict", "attribution", "error", "improvement")
ACCEPTED = ("original", "merged", "branches")
_STATE = ("status", "why", "dest", "implementation", "test", "result", "evidence", "missing", "criterion", "critical")
# words that fill a field without saying anything, or that only repeat the decision
_HOLLOW = {"", "无", "没有", "不适用", "未检验", "未测试", "略", "待定", "不需要", "不采用", "不采纳", "否决", "none", "null", "na",
           "tbd", "unknown", "nottested", "untested", "rejected", "notneeded"}


def _hollow(text) -> bool:
    return re.sub(r"[\W_]+", "", text or "").lower() in _HOLLOW


def _trial_gaps(state):
    """Schema-level evidence check. Checkers judge the substance of a concrete example."""
    def empty(field):
        text = state.get(field)
        if not isinstance(text, str) or _hollow(text):
            return True
        plain = re.sub(r"[\W_]+", "", text).casefold()
        return bool(re.fullmatch(
            r"(?:(?:原稿|主稿|原文|原胜稿|正文|本稿)?(?:已(?:经)?(?:这样做了?|做到|有了?|包含|实现了?)|原有|没有(?:这)?一?项?)"
            r"|(?:尚未|没有|未|无需|不必|待|暂未)(?:做|经|作|进行)?(?:任何|实际|单独)?(?:检验|测试|验证|试验|运行|检查|实测|跑|验)"
            r"|同上|略过|待补|待验|暂无|待核实|不详|已有做法|already(?:there|implemented|present)|notrun|pending)", plain))

    if state["status"] in CARRIED:
        gaps = [k for k in ("test", "result") if empty(k)]
        if not gaps and (state["test"].strip() == state["result"].strip() or re.fullmatch(
                r"(?:跑|用|检查|做|单独)?(?:了)?(?:个|一份)?(?:通过|失败|测试|检验|样例|检查|test|pass|fail)(?:一下|一次)?",
                state["test"].strip(), re.I)):
            gaps.append("test")
        return gaps
    if state["status"] == PENDING:
        return [k for k in ("missing", "criterion") if empty(k)]
    return ["why"] if empty("why") else []


def _hash(record) -> str:
    return digest({k: v for k, v in record.items() if k != "hash"})


class _Errors(list):
    """Every problem of one pass. The readers return a usable value, or None after reporting one."""

    def add(self, code, pointer, detail):
        self.append({"code": code, "pointer": pointer, "detail": detail})

    def stop(self):
        if self:
            raise Bad(self)

    def obj(self, value, pointer, keys):
        if type(value) is not dict:
            self.add("type", pointer, f"must be an object with the fields {', '.join(keys)}")
            return None
        for key in value:
            if key not in keys:
                at = key.replace("~", "~0").replace("/", "~1")
                self.add("unknown-field", f"{pointer}/{at}", f"unknown field; the fields are {', '.join(keys)}")
        return value

    def text(self, row, pointer, key, optional=False):
        value = row.get(key)
        if value is None and optional:
            return None
        if type(value) is not str or not value.strip():
            self.add("text", f"{pointer}/{key}", "must be a non-empty string" + (" or null" if optional else ""))
            return None
        return value

    def choice(self, row, pointer, key, allowed):
        value = row.get(key)
        if type(value) is not str or value not in allowed:
            self.add("choice", f"{pointer}/{key}", f"must be one of {', '.join(allowed)}")
            return None
        return value

    def rows(self, row, pointer, key, least=0):
        value = row.get(key)
        if type(value) is not list or len(value) < least:
            self.add("list", f"{pointer}/{key}", f"must be a list with at least {least} entry" if least else "must be a list")
            return []
        return value

    def strings(self, row, pointer, key, least=0):
        values = self.rows(row, pointer, key, least)
        return [self.text({i: v}, f"{pointer}/{key}", i) for i, v in enumerate(values)]

    def loc(self, value, docs, pointer, unique=True):
        try:
            return resolve_loc(value, docs, unique=unique, pointer=pointer)
        except Bad as bad:
            self.extend(bad.errors)
            return None

    def locs(self, row, pointer, key, docs, least=0, unique=False):
        values = self.rows(row, pointer, key, least)
        return [got for i, v in enumerate(values) if (got := self.loc(v, docs, f"{pointer}/{key}/{i}", unique))]


# ---- what a seat wrote ----

def validate(kind, body, ctx) -> dict:
    """The checked body with every loc resolved and every nullable field present.

    ctx of merge: docs {"winner": text, code: text}, common, items {item: {"support": int, …}}.
    ctx of compare: X, Y (texts), common.
    ctx of items: X, Y, roles {"X": "original|merged", …}, common, docs, items {item: mid}, hard [id], receipt."""
    check = {"merge": _merge, "compare": _compare, "items": _items}.get(kind)
    if check is None:
        raise Bad("kind", "/kind", f"no such kind here: {kind}")
    errs = _Errors()
    out = check(errs, body, ctx)
    errs.stop()
    return out


def _merge(e, body, ctx):
    docs, items = ctx["docs"], ctx["items"]
    if e.obj(body, "/body", ("constraints", "text", "new", "rows", "conflicts")) is None:
        return None
    text = e.text(body, "/body", "text") or ""
    cited = {**(ctx.get("common") or {}), **docs, "self": text}
    out = {"constraints": e.strings(body, "/body", "constraints", 1), "text": text, "new": [], "rows": [], "conflicts": []}
    for i, row in enumerate(e.rows(body, "/body", "new")):
        p = f"/body/new/{i}"
        if e.obj(row, p, ("item", "action", "refs", "assumption")) is None:
            continue
        name = e.text(row, p, "item")
        if name in items or name in [n["item"] for n in out["new"]]:
            e.add("item-twice", f"{p}/item", f"{name} already names another item; give your own idea its own name")
        out["new"].append({"item": name, "action": e.text(row, p, "action"), "refs": e.locs(row, p, "refs", cited),
                           "assumption": e.text(row, p, "assumption")})
    known = {**dict.fromkeys(items), **{n["item"]: n["action"] for n in out["new"] if n["item"]}}
    for i, row in enumerate(e.rows(body, "/body", "rows", 1)):
        p = f"/body/rows/{i}"
        row = e.obj(row, p, ("item", "before", "after")) or {}
        out["rows"].append({"item": e.choice(row, p, "item", known),
                            "before": _state(e, row.get("before"), f"{p}/before", cited, "winner"),
                            "after": _state(e, row.get("after"), f"{p}/after", cited, "self")})
    for i, row in enumerate(e.rows(body, "/body", "conflicts")):
        p = f"/body/conflicts/{i}"
        if e.obj(row, p, ("items", "step", "input", "tradeoff", "resolution", "evidence")) is None:
            continue
        named = e.strings(row, p, "items", 1)
        for n, item in enumerate(named):
            if item is not None and item not in known:
                e.add("choice", f"{p}/items/{n}", f"no such item: {item}")
        out["conflicts"].append({"items": named, **{k: e.text(row, p, k) for k in ("step", "input", "tradeoff", "resolution")},
                                 "evidence": e.locs(row, p, "evidence", cited)})
    _dispositions(e, out["rows"], "item", known, {k: v.get("support", 0) for k, v in items.items()},
                  out["conflicts"], [n["item"] for n in out["new"]], docs["winner"],
                  {k for k, v in items.items() if v.get("priority") == "test"})
    return out


def _state(e, value, p, cited, home):
    if e.obj(value, p, _STATE) is None:
        return None
    out = {"status": e.choice(value, p, "status", STATUS), "why": e.text(value, p, "why"), "dest": None,
           "implementation": e.text(value, p, "implementation", optional=True),
           "test": e.text(value, p, "test"), "result": e.text(value, p, "result"),
           "evidence": e.locs(value, p, "evidence", cited), "missing": e.text(value, p, "missing", optional=True),
           "criterion": e.text(value, p, "criterion", optional=True), "critical": value.get("critical")}
    if value.get("dest") is not None:
        out["dest"] = e.loc(value["dest"], {home: cited[home]}, f"{p}/dest")
    if type(out["critical"]) is not bool:
        e.add("type", f"{p}/critical", "must be true or false")
    return out


def _dispositions(e, rows, key, names, support, conflicts, new, original, trial=()):
    """The rules of the ledger for every row that has no error of form yet. `names` is every item that needs a row,
    `trial` the items with one supporter or only trial advice (priority "test")."""
    count = [r[key] for r in rows]
    broken = {x["pointer"].split("/")[3] for x in e if x["pointer"].startswith("/body/rows/")}
    label = lambda n: f"“{names[n]}”" if names.get(n) else n
    for n in names:
        if n not in count:
            e.add("row-missing", "/body/rows", f"no row for {label(n)}; every item of the inventory and of `new` needs one")
    clash = {n for c in conflicts for n in c["items"]}
    for i, row in enumerate(rows):
        name, before, after, p = row[key], row["before"], row["after"], f"/body/rows/{i}"
        if str(i) in broken:
            continue
        if count.index(name) != i:
            e.add("row-twice", p, f"{label(name)} has two rows; keep one")
        for side, s in (("before", before), ("after", after)):
            if name in trial and (side == "after" or key == "item"):
                for field in _trial_gaps(s):
                    e.add("trial-untested", f"{p}/{side}/{field}", f"{label(name)} needs a discriminating test and "
                          "result, a concrete loss if rejected, or missing evidence and a criterion if pending")
            if s["status"] in CARRIED:
                for field, what in (("dest", "the place that carries it"), ("implementation", "the name of its mechanism")):
                    if not s[field]:
                        e.add(f"{field}-missing", f"{p}/{side}/{field}", f"{label(name)} is {s['status']}: give {what}")
            elif s["status"] == REJECTED:
                if _hollow(s["why"]):
                    e.add("loss-missing", f"{p}/{side}/why", f"{label(name)} is 否决: say the concrete loss or counter-example")
                for field in ("dest", "implementation"):
                    if s[field]:
                        e.add("rejected-present", f"{p}/{side}/{field}", f"{label(name)} is 否决, so this must be null")
            else:
                for field in ("missing", "criterion"):
                    if _hollow(s[field]):
                        e.add(f"{field}-missing", f"{p}/{side}/{field}",
                              f"{label(name)} is 待验: say what is missing and which result decides")
        if before["status"] == ADOPTED or (name in new and before["status"] == HAD):
            e.add("before-adopted", f"{p}/before/status", f"`before` describes the unchanged trunk: {label(name)} "
                  + ("cannot be 采纳 there" if before["status"] == ADOPTED else "is new, so the trunk cannot have it"))
        if (after["status"] == HAD) > (before["status"] == HAD):
            e.add("not-original", f"{p}/after/status", f"{label(name)} is 原有 in the merged text but not in `before`")
        if after["status"] == ADOPTED:
            if before["status"] == HAD:
                e.add("already-there", f"{p}/after/status", f"the trunk already does {label(name)}: use 原有")
            elif after["dest"] and after["dest"]["quote"] in original:
                e.add("already-there", f"{p}/after/dest", f"this passage stands in the unchanged trunk: quote what the merge "
                      f"added for {label(name)}, or use 原有 in both records")
        tested = not _hollow(after["test"]) and not _hollow(after["result"])
        # work order §4.2: a measure two or three families want kept goes in, or the merge shows why not; pending is no
        # way around it
        if after["status"] in (REJECTED, PENDING) and support.get(name, 0) >= 2 and not (
                name in clash or after["evidence"] or tested):
            e.add("priority-rejected", f"{p}/after", f"{support[name]} judges want {label(name)} kept: name the conflict in "
                  "`conflicts`, cite the counter-example or cost in `evidence`, or give the test and its result")


def _compare(e, body, ctx):
    cited = {**(ctx.get("common") or {}), "X": ctx["X"], "Y": ctx["Y"]}
    if e.obj(body, "", ("choice", "why", "changes", "refs")) is None:
        return None
    out = {"choice": e.choice(body, "", "choice", ("X", "Y", "equal")), "why": e.text(body, "", "why"),
           "changes": e.strings(body, "", "changes", 0 if body.get("choice") == "equal" else 1),
           "refs": e.locs(body, "", "refs", cited)}
    lacking = [d for d in "XY" if d not in [r["doc"] for r in out["refs"]]]
    if lacking and not e:
        e.add("refs", "/refs", f"quote both texts; nothing is quoted from {' and '.join(lacking)}")
    return out


def _items(e, body, ctx):
    texts, roles, items = {"X": ctx["X"], "Y": ctx["Y"]}, ctx["roles"], ctx["items"]
    cited = {**(ctx.get("common") or {}), **(ctx.get("docs") or {}), **texts}
    if e.obj(body, "/body", ("seal", "variants", "omissions", "issues", "gain", "disagreement", "common")) is None:
        return None
    out = {"seal": e.choice(body, "/body", "seal", (ctx["receipt"],)), "variants": [], "omissions": [], "issues": [],
           "gain": None, "disagreement": e.text(body, "/body", "disagreement", optional=True), "common": []}
    for i, row in enumerate(e.rows(body, "/body", "omissions")):
        p = f"/body/omissions/{i}"
        if e.obj(row, p, ("action", "loc", "impact")) is not None:
            out["omissions"].append({"action": e.text(row, p, "action"), "loc": e.loc(row.get("loc"), cited, f"{p}/loc"),
                                     "impact": e.choice(row, p, "impact", IMPACT)})
    for i, row in enumerate(e.rows(body, "/body", "issues")):
        p = f"/body/issues/{i}"
        if e.obj(row, p, ("kind", "doc", "item", "impact", "why", "refs", "fix")) is None:
            continue
        item = None if row.get("item") is None else e.choice(row, p, "item", items)
        out["issues"].append({"kind": e.choice(row, p, "kind", KINDS), "doc": e.choice(row, p, "doc", texts), "item": item,
                              "mid": items.get(item), "impact": e.choice(row, p, "impact", IMPACT),
                              "why": e.text(row, p, "why"), "fix": e.text(row, p, "fix"),
                              "refs": e.locs(row, p, "refs", cited, 1, unique=row.get("impact") == "material")})
    claimed = {r["mid"]: r for r in (ctx.get("ledger") or {}).get("rows", ())}
    for i, row in enumerate(e.rows(body, "/body", "variants")):
        p = f"/body/variants/{i}"
        if e.obj(row, p, ("doc", "hard", "findings", "sign")) is None:
            continue
        doc = e.choice(row, p, "doc", texts)
        if doc in [v["doc"] for v in out["variants"]]:
            e.add("doc-twice", f"{p}/doc", f"{doc} stands twice; give one record for X and one for Y")
        v = {"doc": doc, "hard": [], "findings": [], "sign": e.choice(row, p, "sign", VERDICT)}
        out["variants"].append(v)
        for n, h in enumerate(e.rows(row, p, "hard")):
            q = f"{p}/hard/{n}"
            if e.obj(h, q, ("id", "verdict", "refs")) is not None:
                v["hard"].append({"id": e.choice(h, q, "id", ctx["hard"]), "verdict": e.choice(h, q, "verdict", VERDICT),
                                  "refs": e.locs(h, q, "refs", cited)})
        for n, f in enumerate(e.rows(row, p, "findings")):
            if (found := _finding(e, f, f"{p}/findings/{n}", items, cited, doc, roles.get(doc))) is not None:
                v["findings"].append(found)
        for what, field, key, all_ids in (("hard constraint", "hard", "id", ctx["hard"]), ("item", "findings", "item", items)):
            got = [x[key] for x in v[field]]
            if left := [n for n in all_ids if n not in got]:
                e.add(f"{field}-missing", f"{p}/{field}", f"no verdict on {what} {', '.join(left)} for {doc}")
            if twice := sorted({n for n in got if n and got.count(n) > 1}):
                e.add(f"{field}-twice", f"{p}/{field}", f"two verdicts on {what} {', '.join(twice)} for {doc}; keep one")
        breach = [h["id"] for h in v["hard"] if h["verdict"] == "fail"]
        mine = [x for x in out["issues"] if x["doc"] == doc and x["kind"] != "improvement"]
        if breach and not any(x["kind"] == "hard" for x in mine):
            e.add("issue-missing", "/body/issues", f"say in an issue of kind `hard` how {doc} fails {', '.join(map(str, breach))}")
        # a measure the ledger claims and the checker does not find is a reason too
        missing = roles.get(doc) in SIDE and any(
            f["mid"] in claimed and _missing_fields(claimed[f["mid"]][SIDE[roles[doc]]], f)
            for f in v["findings"])
        if v["sign"] == "fail" and not (breach or missing or any(x["impact"] == "material" for x in mine)
                                        or any(f["verdict"] == "fail" for f in v["findings"])
                                        or (roles.get(doc) == "merged" and out["omissions"])):
            e.add("sign", f"{p}/sign", f"{doc} is signed `fail`, but no finding or material issue says why")
    if missing := [d for d in texts if d not in [v["doc"] for v in out["variants"]]]:
        e.add("variant-missing", "/body/variants", f"no record for {' and '.join(missing)}")
    if body.get("gain") is not None and e.obj(body["gain"], "/body/gain", ("why", "refs")) is not None:
        out["gain"] = {"why": e.text(body["gain"], "/body/gain", "why"),
                       "refs": e.locs(body["gain"], "/body/gain", "refs", cited, 1, unique=True)}
        other = {"X": texts["Y"], "Y": texts["X"]}
        if not e and not any(r["doc"] in texts and r["quote"] not in other[r["doc"]] for r in out["gain"]["refs"]):
            e.add("gain", "/body/gain/refs", "a gain must quote changed text: a passage that only one of X and Y has")
    for i, value in enumerate(e.rows(body, "/body", "common")):
        if got := e.loc(value, texts, f"/body/common/{i}"):
            out["common"].append(got)
            if got["quote"] not in texts["Y" if got["doc"] == "X" else "X"]:
                e.add("common", f"/body/common/{i}/quote", "this passage does not stand in both X and Y")
    # Even a missing/invalid claimed destination must be reconciled with
    # a positive sign. Skip malformed arrays whose indices no longer align.
    if all(x["code"] == "issue-missing" or "/dest" in x["pointer"] or x["pointer"].endswith("/implementation")
           or "/refs" in x["pointer"] for x in e):
        _sign_conflicts(e, out, roles, ctx.get("ledger"))
    return out


def _raised(issues, field, doc):
    """Which default failures already have an issue of sufficient weight?"""
    raised = set()
    for x in issues:
        if x[field] != doc or x["kind"] in ("improvement", "attribution"):
            continue
        raised.add((x["mid"], "minor"))
        if x["impact"] == "material" or x["kind"] == "hard":
            raised.add((x["mid"], "material"))
    return raised


def _sign_conflicts(e, out, roles, led):
    """A text signed `pass` by a checker whose own material finding says it must not go out as it stands. Only the
    signature and the findings in conflict are asked again; the host does not decide which of the two the checker meant."""
    rows = {r["mid"]: r for r in (led or {}).get("rows", ())}
    for n, v in enumerate(out["variants"]):
        doc, role = v["doc"], roles.get(v["doc"])
        if v["sign"] != "pass" or role not in SIDE:
            continue
        found = {f["mid"]: f for f in v["findings"]}
        raised = _raised(out["issues"], "doc", doc)
        record = lambda mid: rows[mid][SIDE[role]] if mid in rows else None
        clash = [(f"/body/issues/{i}/impact", f"this material {x['kind']} issue is against {doc}")
                 for i, x in enumerate(out["issues"]) if x["doc"] == doc and (x["impact"] == "material" or x["kind"] == "hard")
                 and x["kind"] != "improvement" and not _clerical(x, record(x["mid"]), found.get(x["mid"]))]
        if role == "merged":
            clash += [(f"/body/omissions/{i}/impact", f"this material omission is against {doc}")
                      for i, x in enumerate(out["omissions"]) if x["impact"] == "material"]
        clash += [(f"/body/variants/{n}/hard/{k}/verdict", f"{doc} fails {h['id']}")
                  for k, h in enumerate(v["hard"]) if h["verdict"] == "fail"]
        for k, f in enumerate(v["findings"]):
            if f["mid"] not in rows:
                continue
            missing = _missing_fields(record(f["mid"]), f)
            if missing:
                fields = missing + (["verdict"] if f["verdict"] == "fail" else [])
            elif _weigh(rows[f["mid"]], role, f, raised) == ("error", "material", False):
                fields = ["verdict"]
            else:
                continue
            for field in fields:
                clash.append((f"/body/variants/{n}/findings/{k}/{field}",
                              f"the claimed placement in {doc} is missing or contradicted" if missing
                              else f"the failed finding is material to {doc}"))
        if clash:
            e.add("sign-conflict", f"/body/variants/{n}/sign", f"{doc} is signed `pass`, but {len(clash)} of your own "
                  "material findings say it must not go out as it stands: sign it `fail`, or correct those findings")
            for at, what in clash:
                e.add("sign-conflict", at, f"{what}, while {doc} is signed `pass`: correct this, or sign {doc} `fail`")


def _finding(e, f, p, items, cited, doc, role):
    if e.obj(f, p, ("item", "status", "implementation", "dest", "verdict", "reason", "refs")) is None:
        return None
    item = e.choice(f, p, "item", items)
    out = {"item": item, "mid": items.get(item), "status": e.choice(f, p, "status", STATUS),
           "implementation": e.text(f, p, "implementation", optional=True), "dest": None,
           "verdict": e.choice(f, p, "verdict", VERDICT), "reason": e.text(f, p, "reason"),
           "refs": e.locs(f, p, "refs", cited, f.get("verdict") == "fail")}
    if f.get("dest") is not None and doc:
        out["dest"] = e.loc(f["dest"], {doc: cited[doc]}, f"{p}/dest")
    if out["status"] == ADOPTED and role == "original":
        e.add("status", f"{p}/status", f"{doc} is the unchanged original, where nothing was 采纳")
    if out["status"] in CARRIED:
        for field in ("implementation", "dest"):
            if f.get(field) is None:
                e.add(f"{field}-missing", f"{p}/{field}", f"{item} is {out['status']} in {doc}: say where and by which mechanism")
    return out


# ---- the merge ledger ----

def decode_merge(body, map) -> dict:
    """The merge on measure ids and draft ids. A new item gets an id from the merged text and its name."""
    version = digest(body["text"].encode())
    mids = {**map["items"], **map.get("extras", {}), **{n["item"]: digest(["new", version, n["item"]]) for n in body["new"]}}

    def at(loc):
        return loc and {**loc, "doc": map["docs"].get(loc["doc"], loc["doc"])}

    def state(s):
        return {**s, "dest": at(s["dest"]), "evidence": [at(x) for x in s["evidence"]]}
    return {"constraints": body["constraints"], "text": body["text"],
            "new": [{"mid": mids[n["item"]], **n, "refs": [at(x) for x in n["refs"]]} for n in body["new"]],
            "rows": [{"mid": mids[r["item"]], "before": state(r["before"]), "after": state(r["after"])} for r in body["rows"]],
            "conflicts": [{**c, "items": [mids[i] for i in c["items"]], "evidence": [at(x) for x in c["evidence"]]}
                          for c in body["conflicts"]]}


def ledger(count, merge) -> dict:
    """One row per item of the inventory and per new item, with its record in the unchanged original (`before`) and in
    the merged text (`after`). Anything uncovered, unplaced or unexplained is refused."""
    e, original, text = _Errors(), merge["original"], merge["text"]
    if count["hash"] != _hash(count):
        e.add("count", "/count/hash", "the count is not the one that was sealed")
    lead = [(r["draft"], r["family"]) for r in count["tally"]["rows"] if r["draft"] in count["tally"]["leaders"]]
    if lead != [(original["draft"], merge["family"])]:
        e.add("winner", "/merge/original", "a merge starts from the one winning draft and is written by its family")
    inventory, new = {r["mid"]: r for r in count["inventory"]}, {n["mid"]: n for n in merge["new"]}
    names = {mid: r["action"] for mid, r in (inventory | new).items()}
    rows = []
    for i, row in enumerate(merge["rows"]):
        if row["mid"] not in names:
            e.add("item", f"/body/rows/{i}/item", "this item is neither in the inventory nor in `new`")
        sides = {}
        for side, doc, home in (("before", original["draft"], original["text"]), ("after", "self", text)):
            s, p = row[side], f"/body/rows/{i}/{side}/dest"
            if d := s["dest"]:
                got = e.loc({"doc": d["doc"], "quote": d["quote"]}, {doc: home}, p)
                if got and d.get("start", got["start"]) != got["start"]:
                    e.add("dest-moved", p, f"“{names.get(row['mid'])}” does not stand at the recorded place")
                s = {**s, "dest": got and {**got, **d}}
            sides[side] = s
        rows.append({"mid": row["mid"], **sides})
    _dispositions(e, rows, "mid", names, {mid: len(r["support"]) for mid, r in inventory.items()}, merge["conflicts"],
                  new, original["text"], {mid for mid, r in inventory.items() if r.get("priority") == "test"})
    e.stop()
    by_mid = {r["mid"]: r for r in rows}
    out = {"count": count["hash"], "original": digest(original["text"].encode()), "merge": digest(text.encode()),
           "diff": _diff(original["text"], text), "rows": [], "new": merge["new"], "conflicts": merge["conflicts"]}
    for mid, r in (inventory | new).items():
        origins = r["refs"] if mid in new else r["combination"] or [{**r["loc"], "doc": r["draft"]}]
        out["rows"].append({"mid": mid, "action": r["action"], "origins": origins, "support": len(r.get("support", ())),
                            "before": by_mid[mid]["before"], "after": by_mid[mid]["after"]})
    return {**out, "hash": _hash(out)}


def _diff(a, b) -> str:
    lines = lambda t: re.findall(r"[^\n]*\n|[^\n]+", t)
    return "".join(x if x.endswith("\n") else x + "\n\\ No newline at end of file\n"
                   for x in difflib.unified_diff(lines(a), lines(b), NAME["original"], NAME["merged"]))


# ---- the two checks ----

_SEAL = ("pair", "choice", "local_choice", "why", "changes", "refs")


def compare_seal(pair, body) -> dict:
    """The blind preference, fixed before the ledger is released. Its pointers start at the sealed object itself."""
    _paired(pair)
    body = validate("compare", body, {"X": pair["X"]["text"], "Y": pair["Y"]["text"], "common": pair.get("common")})
    choice = "equal" if body["choice"] == "equal" else pair[body["choice"]]["role"]
    out = {"pair": pair["hash"], "choice": choice, "local_choice": body["choice"],
           **{k: body[k] for k in ("why", "changes", "refs")}}
    return {**out, "hash": digest(out)}


def _paired(pair):
    if sorted(pair[k]["role"] for k in "XY") != ["merged", "original"] or any(
            pair[k]["sha"] != digest(pair[k]["text"].encode()) for k in "XY"):
        raise Bad("pair", "/pair", "the pair must hold the original and the merged text under their own hashes")


def _carried(state) -> tuple:
    """(status, mechanism, place) as compared between ledger and checker. An item that no text carries has no place."""
    if state["status"] not in CARRIED:
        return state["status"], None, None
    return state["status"], " ".join(state["implementation"].split()).casefold(), (state["dest"]["start"], state["dest"]["end"])


def _said(state) -> str:
    return state["status"] + (f"，实现“{state['implementation']}”，{_line(state['dest'])}" if state["status"] in CARRIED else "")


def _line(loc) -> str:
    quote = " ".join(loc["quote"].split())
    return f"第{loc['line']}行“{quote if len(quote) <= 60 else quote[:60] + '…'}”"


def _valid_dest(dest):
    return (isinstance(dest, dict) and not dest.get("ambiguous") and bool(dest.get("doc"))
            and isinstance(dest.get("quote"), str) and bool(dest["quote"])
            and type(dest.get("start")) is int and type(dest.get("end")) is int and dest["start"] >= 0
            and dest["end"] - dest["start"] == len(dest["quote"]))


def _missing_fields(record, finding):
    """Presence comes before severity. A failed assessment at a valid
    overlapping passage is about adequacy. A missing placement is material."""
    if record["status"] not in CARRIED:
        return []
    fields = []
    if finding["status"] not in CARRIED:
        fields.append("status")
    elif not finding.get("implementation"):
        fields.append("implementation")
    dest, claimed = finding.get("dest"), record.get("dest")
    if (not _valid_dest(dest) or not _valid_dest(claimed) or
            finding["verdict"] == "fail" and (dest["end"] <= claimed["start"] or claimed["end"] <= dest["start"])):
        fields.append("dest")
    return fields


def _failure_impact(row, variant):
    return "material" if row["support"] >= 2 or row[SIDE[variant]]["critical"] else "minor"


def _weigh(row, variant, f, raised=()):
    """Return (kind, impact, clerical) or None for one finding."""
    p = row[SIDE[variant]]
    if _missing_fields(p, f):
        return "error", "material", False
    if f["verdict"] == "fail":
        impact = _failure_impact(row, variant)
        return None if (row["mid"], impact) in raised else ("error", impact, False)
    if f["status"] in CARRIED and (not _valid_dest(f.get("dest")) or not f.get("implementation")):
        return "error", "material", False
    ours, theirs = _carried(p), _carried(f)
    if ours == theirs:
        return None
    if ours[:2] == theirs[:2] and f["verdict"] == "pass":
        return "attribution", "minor", True  # equivalent quotation
    if f["verdict"] != "pass":
        return "error", "material", False
    return "attribution", "material", True


def _clerical(issue, record, finding) -> bool:
    if issue["kind"] != "attribution" or not issue["mid"] or not finding or finding["verdict"] != "pass":
        return False
    if record and _missing_fields(record, finding):
        return False
    return (finding["status"] in CARRIED and _valid_dest(finding.get("dest"))
            or bool(record and record["status"] not in CARRIED))


def check(L, seal, body, pair, checker) -> dict:
    """One checker's report: the item reply joined with its seal, X and Y turned into the texts they stood for, and one
    issue for every item whose status, mechanism or place differs between the ledger and the checker."""
    _paired(pair)
    role = {k: pair[k]["role"] for k in "XY"}
    sha = {pair[k]["role"]: pair[k]["sha"] for k in "XY"}
    if sha != {"original": L["original"], "merged": L["merge"]}:
        raise Bad("stale", "/pair", "this pair is not the one the ledger describes")
    if (seal["pair"] != pair["hash"] or seal["hash"] != digest({k: seal[k] for k in _SEAL})
            or seal["choice"] != role.get(seal["local_choice"], "equal")):
        raise Bad("seal", "/seal", "the comparison was not sealed on this pair")
    if body["seal"] != (seal.get("receipt") or seal["hash"]):
        raise Bad("seal", "/body/seal", "this answer names another sealed comparison")

    # Older callers may have validated without the ledger. At the join
    # the original signatures must still agree with their findings.
    conflicts = _Errors()
    _sign_conflicts(conflicts, body, role, L)
    conflicts.stop()

    def say(text):
        return text and re.sub(r"(?<![A-Za-z0-9_])[XY](?![A-Za-z0-9_])", lambda m: NAME[role[m[0]]], text)

    def at(loc):
        return loc and {**loc, "doc": role.get(loc["doc"], loc["doc"])}

    def ident(what, n):
        return digest([seal["hash"], L["hash"], checker, what, n])
    # Mechanism names compare verbatim against the ledger before display.
    # X or Y in an identifier (impl-X) is not a reference to a variant.
    variants = {role[v["doc"]]: {
        "hard": [{**h, "refs": [at(r) for r in h["refs"]]} for h in v["hard"]],
        "findings": [{"mid": f["mid"], "status": f["status"], "implementation": f["implementation"], "dest": at(f["dest"]),
                      "verdict": f["verdict"], "reason": say(f["reason"]), "refs": [at(r) for r in f["refs"]]}
                     for f in v["findings"]], "sign": v["sign"]} for v in body["variants"]}
    rows = {r["mid"]: r for r in L["rows"]}
    found = {v: {f["mid"]: f for f in variants[v]["findings"]} for v in variants}
    issues = [{"id": ident("issue", n), "kind": x["kind"], "variant": role[x["doc"]], "mid": x["mid"], "impact": x["impact"],
               "clerical": _clerical(x, x["mid"] in rows and rows[x["mid"]][SIDE[role[x["doc"]]]] or None,
                                     found[role[x["doc"]]].get(x["mid"])),
               "why": say(x["why"]), "refs": [at(r) for r in x["refs"]], "fix": say(x["fix"])}
              for n, x in enumerate(body["issues"])]
    complete = (len(body["variants"]) == 2 and set(variants) == set(SIDE)
                and all(v["sign"] in VERDICT for v in variants.values()))
    for variant in sorted(variants):
        raised = _raised(issues, "variant", variant)
        complete = (complete and set(found[variant]) == set(rows)
                    and len(variants[variant]["findings"]) == len(rows))
        for row in L["rows"]:
            f, p = found[variant].get(row["mid"]), row[SIDE[variant]]
            if f is None or (w := _weigh(row, variant, f, raised)) is None:
                continue
            kind, impact, clerical = w
            issues.append({"id": ident("difference", [variant, row["mid"]]), "kind": kind, "variant": variant,
                           "mid": row["mid"], "impact": impact, "clerical": clerical,
                           "why": f"“{row['action']}”在{NAME[variant]}中，取舍记录写{_said(p)}，复核写{_said(f)}。{say(f['reason'])}",
                           "refs": [x for x in (p["dest"] and {**p["dest"], "doc": variant}, at(f["dest"])) if x]
                           + [at(r) for r in f["refs"]],
                           "fix": f"对照{NAME[variant]}改正这一项的取舍记录，或改正文使两者一致" if clerical else
                           f"在{NAME[variant]}中落实这一项，或改正取舍记录并说明理由"})
    hard = [sorted(h["id"] for h in v["hard"]) for v in variants.values()]
    out = {"pair": pair["hash"], "comparison": seal["hash"], "ledger": L["hash"], "checker": checker,
           "choice": seal["choice"], "blind": {"why": say(seal["why"]), "changes": [say(x) for x in seal["changes"]],
                                               "refs": [at(r) for r in seal["refs"]]},
           "variants": variants, "issues": issues,
           "omissions": [{"id": ident("omission", n), "action": say(x["action"]), "loc": at(x["loc"]), "impact": x["impact"]}
                         for n, x in enumerate(body["omissions"])],
           "gain": body["gain"] and {"why": say(body["gain"]["why"]), "refs": [at(r) for r in body["gain"]["refs"]]},
           "disagreement": say(body["disagreement"]), "common": [at(x) for x in body["common"]],
           "complete": complete and len(hard) == 2 and hard[0] == hard[1] and len(set(hard[0])) == len(hard[0])}
    return {**out, "hash": _hash(out)}


# ---- the selection ----

def _points(report) -> list:
    """Everything a checker objects to, omissions included; an omission is a defect of the merged text."""
    return [x for x in report["issues"] if x["kind"] != "improvement"] + [
        {"id": x["id"], "kind": "omission", "variant": "merged", "mid": None, "impact": x["impact"],
         "why": f"漏掉“{x['action']}”", "refs": [x["loc"]], "fix": "补上这项措施，或写明不采用的理由"} for x in report["omissions"]]


def _blockers(report, variant) -> list:
    """What keeps a text from going out. A dispute about the record alone does not: it holds back the credit instead."""
    points = [x for x in _points(report) if x["variant"] == variant]
    blocks = [x for x in points if (x["impact"] == "material" or x["kind"] == "hard") and not x.get("clerical")]
    v = report["variants"][variant]
    if blocks or v["sign"] != "fail":
        return blocks
    # An explicit refusal can hinge on a finding the checker weighed
    # minor. Name its issue in the repair request without changing weight.
    failed = {f["mid"] for f in v["findings"] if f["verdict"] == "fail"}
    return [x for x in points if x["mid"] in failed or x["kind"] == "omission" or x["impact"] == "material"]


def _unverified(report, variant):
    """Map unsettled items to the report evidence that withholds credit."""
    out = {}
    for x in report["issues"]:
        if x["variant"] != variant or not x["mid"]:
            continue
        # A second phrasing of a verified placement is not a disputed mechanism.
        auto = digest([report["comparison"], report["ledger"], report["checker"], "difference", [variant, x["mid"]]])
        if x["kind"] == "attribution" and (x["impact"] == "material" or x["id"] != auto):
            out.setdefault(x["mid"], []).append(x["id"])
    for f in report["variants"][variant]["findings"]:
        if f["verdict"] != "pass":
            ids = [x["id"] for x in report["issues"] if x["variant"] == variant and x["mid"] == f["mid"]]
            out.setdefault(f["mid"], ids or [report["hash"]])
    return out


def _withheld(L, reports, variant):
    """Withhold a disputed grouping as well as the named row. Keep its origin links."""
    evidence = {}
    rows = {r["mid"]: r[SIDE[variant]] for r in L["rows"]}
    for c in reports:
        for mid, ids in _unverified(c, variant).items():
            evidence.setdefault(mid, []).extend(ids)
    groups = {}
    for c in reports:
        for f in c["variants"][variant]["findings"]:
            mid, state = f["mid"], rows[f["mid"]]
            if mid in evidence and f["status"] in CARRIED and state["status"] in CARRIED:
                a, b = _carried(f)[1], _carried(state)[1]
                if a != b:
                    for name in (a, b):
                        groups.setdefault(name, []).extend(evidence[mid])
    for mid, state in rows.items():
        if state["status"] in CARRIED and (ids := groups.get(_carried(state)[1])):
            evidence.setdefault(mid, []).extend(ids)
    return [{"id": i, "variant": variant, "mid": mid} for mid, ids in evidence.items() for i in dict.fromkeys(ids)]


def _open_points(L, reports, variant, trial=()) -> list:
    """What nobody could decide and the conclusion rests on."""
    out, name = [], NAME[variant]
    for row in L["rows"]:
        p = row[SIDE[variant]]
        if (row["mid"] in trial or row["support"] == 1) and _trial_gaps(p):
            out.append(f"{name}的试验措施“{row['action']}”缺少判别依据，须补足对照检验和结果，或说明否决损失、待验判据")
        if not p["critical"]:
            continue
        if p["status"] == PENDING:
            out.append(f"{name}的关键措施“{row['action']}”待验：缺{p['missing']}，判据是{p['criterion']}")
        elif any(f["mid"] == row["mid"] and f["verdict"] == "unknown"
                 for c in reports for f in c["variants"][variant]["findings"]):
            out.append(f"{name}的关键措施“{row['action']}”有复核人无法判断是否成立，须补证并由两家核实")
    for c in reports:
        v = c["variants"][variant]
        out += [f"{name}是否满足硬约束{h['id']}，有复核人无法判断，须由两家分别核实通过" for h in v["hard"] if h["verdict"] == "unknown"]
        if v["sign"] == "unknown":
            out.append(f"有复核人认为{name}还缺决定性事实，没有签字，须查清并由两家签字" + (f"：{c['disagreement']}" if c["disagreement"] else ""))
    return out


def _common(reports) -> list:
    """Passages that both checkers verified: the shorter quote where one contains the other."""
    out = {}
    for a in reports[0]["common"]:
        for b in reports[1]["common"]:
            if a["quote"] in b["quote"] or b["quote"] in a["quote"]:
                loc = min(a, b, key=lambda x: (len(x["quote"]), x["doc"] != "original"))
                out.setdefault(loc["quote"], loc)
    return [out[q] for q in sorted(out)]


def _coverage(L, report):
    """Return the common set of hard IDs, or None for an ineligible report."""
    if (not report.get("complete") or report.get("checker") not in FAMILIES or report.get("ledger") != L["hash"]
            or not report.get("comparison") or not report.get("pair") or not report.get("blind")
            or report.get("hash") != _hash(report)
            or report.get("choice") not in (*SIDE, "equal") or set(report.get("variants", {})) != set(SIDE)):
        return None
    mids = sorted(r["mid"] for r in L["rows"])
    hard = None
    for role, v in report["variants"].items():
        if v.get("sign") not in VERDICT or "hard" not in v or "findings" not in v:
            return None
        ids = {h["id"] for h in v["hard"]}
        if (not ids or len(ids) != len(v["hard"]) or hard is not None and ids != hard
                or sorted(f["mid"] for f in v["findings"]) != mids
                or any(x["verdict"] not in VERDICT for x in v["findings"] + v["hard"])):
            return None
        if v["sign"] == "pass" and (_blockers(report, role) or any(h["verdict"] == "fail" for h in v["hard"])):
            return None
        hard = ids
        findings = {f["mid"]: f for f in v["findings"]}
        for row in L["rows"]:
            f = findings[row["mid"]]
            # An older report may have suppressed a priority failure with
            # a minor issue. Its pass cannot clear this version.
            if v["sign"] == "pass" and f["verdict"] == "fail" and _failure_impact(row, role) == "material":
                return None
            if f["status"] in CARRIED and (not _valid_dest(f.get("dest")) or f["dest"]["doc"] != role
                                            or not f.get("implementation")):
                return None
            # Historical reports may predate the mandatory placement check.
            if _missing_fields(row[SIDE[role]], f) and not any(
                    x["mid"] == row["mid"] and x["kind"] == "error" for x in _blockers(report, role)):
                return None
    return hard


def select(L, checks, ctx) -> dict:
    """Select candidates first. Certification additionally requires two positive clearances."""
    live = sorted((c for c in checks if c.get("ledger") == L["hash"]), key=lambda c: c.get("hash", ""))
    sha = {"original": L["original"], "merged": L["merge"]}
    qualified = set()
    complete = (len(live) == 2 and live[0].get("checker") != live[1].get("checker")
                and (hard := _coverage(L, live[0])) is not None and hard == _coverage(L, live[1]))

    def result(outcome, reasons, versions=(), conditions=(), repair=(), cited=()):
        cleared = [v for v in versions if v in qualified] if outcome in ACCEPTED else []
        return {"outcome": outcome, "versions": [sha[v] for v in versions], "variants": list(versions),
                "cleared": cleared, "ledger": L["hash"],
                "checks": [c["hash"] for c in live if c.get("hash")], "common": _common(live) if complete else [],
                "conditions": list(dict.fromkeys(conditions)), "reasons": reasons, "repair": list(dict.fromkeys(repair)),
                "cited": list(dict.fromkeys(cited)),
                "disputed": [x for v in cleared for x in _withheld(L, live, v)]}

    if not complete:
        return result("incomplete", ["复核未完成：这一版需要两家各自完成比较和逐项检查。整合稿只是未验收草案"])
    if proof := ctx.get("structural"):
        if not (proof.get("constraint") and proof.get("proof")):
            raise Bad("structural", "/structural", "a structural failure names the frozen constraint and its proof")
        return result("invalid", [f"票选第一、不可验收：主体架构不满足硬约束{proof['constraint']}。"])

    pending = {v: _open_points(L, live, v, set(ctx.get("trialMids") or ())) for v in SIDE}
    no = {v: [bool(_blockers(c, v)) or c["variants"][v]["sign"] == "fail" or
              any(h["verdict"] == "fail" for h in c["variants"][v]["hard"]) for c in live] for v in SIDE}
    qualified = {v for v in SIDE if not pending[v] and all(
        c["variants"][v]["sign"] == "pass" and all(h["verdict"] == "pass" for h in c["variants"][v]["hard"])
        and not _blockers(c, v) for c in live)}
    breach = {v: any(h["verdict"] == "fail" for c in live for h in c["variants"][v]["hard"])
              or any(x["kind"] == "hard" for c in live for x in _blockers(c, v)) for v in SIDE}
    picks = sorted(c["choice"] for c in live)
    gain = any(c["choice"] == "merged" and c["gain"] for c in live)
    want = (None if picks == ["merged", "original"]
            else "merged" if picks == ["merged", "merged"] or picks == ["equal", "merged"] and gain else "original")

    todo = [x["id"] for c in live for x in _blockers(c, "merged")]
    if (todo or any(no["merged"])) and not ctx["repairs"]:
        return result("repair", [f"复核指出{len(todo)}处须先修正的问题，缺陷优先于偏好，由整合者修正后两家重新确认"], repair=todo)

    viable = [v for v in SIDE if not any(no[v])]
    if (want is None or any(no["merged"])) and all(not all(no[v]) and not breach[v] for v in SIDE) and qualified:
        why = "两家各支持一稿" if want is None else "整合稿修正后仍有一家不放行"
        objections = [x for v in SIDE for c in live for x in _blockers(c, v)]
        terms = [f"{NAME[x['variant']]}：一家复核认为{x['why']}，另一家没有提出" for x in objections]
        terms += [f"两家盲读时的首选：{'、'.join(NAME.get(p, '没有实质差别') for p in picks)}"]
        return result("branches", [f"{why}，仅交付两家都放行的版本"], SIDE,
                      terms + [t for v in SIDE for t in pending[v]], cited=[x["id"] for x in objections])

    if not viable:
        objections = [x for v in SIDE for c in live for x in _blockers(c, v)]
        return result("unresolved", ["没有一稿得到两家放行" + "".join(f"，{NAME[v]}违反硬约束" for v in SIDE if breach[v])
                                     + "。原胜稿不能作为退路"],
                      conditions=[f"{NAME[x['variant']]}：{x['why']}" for x in objections]
                      + [t for v in SIDE for t in pending[v]], cited=[x["id"] for x in objections])
    pick = want if want in viable else viable[0]
    if pick not in qualified:
        candidates = viable if want is None else [pick]
        return result("conditional", ["决定性事实或签字尚缺，未通过验收"], candidates,
                      [t for v in candidates for t in pending[v]])
    if pick != want:
        reasons = [f"{NAME['merged' if pick == 'original' else 'original']}没有得到两家放行，{NAME[pick]}是两家都放行的唯一一稿"]
    elif pick == "merged":
        reasons = ["两家复核都认为整合稿更好" if picks == ["merged", "merged"] else "一家复核给出有出处的改善，另一家判无差别"]
    else:
        reasons = [{("equal", "equal"): "两家复核都判无差别，保留较简单的原胜稿",
                    ("equal", "merged"): "一家偏好整合稿但没有给出有出处的改善，另一家判无差别，保留原胜稿",
                    ("equal", "original"): "一家复核偏好原胜稿，另一家判无差别",
                    ("original", "original"): "两家复核都认为原胜稿更好"}[tuple(picks)]]
    return result(pick, reasons, [pick])


# ---- what was delivered, and whose it is ----

def project(S, L) -> dict:
    """The ledger as it reads for the delivered text: the original's record when the original goes out, so nothing that
    was only in the merged text is still claimed."""
    if S["ledger"] != L["hash"]:
        raise Bad("stale", "/selection/ledger", "the selection was made on another ledger")
    sha, new = {"original": L["original"], "merged": L["merge"]}, {n["mid"] for n in L["new"]}
    names = S.get("variants")
    if names is None:
        # A legacy selection has no proof of clearance. Preserve it for
        # inspection without inferring a side from equal hashes.
        names = []
    elif (len(names) != len(set(names)) or any(v not in SIDE for v in names)
          or [sha[v] for v in names] != S["versions"]):
        raise Bad("selection", "/selection/variants", "the named texts do not have the selected hashes")
    cleared = S.get("cleared") or []
    views = [v for v in names if v in cleared and S["outcome"] in (v, "branches")]
    return {"ledger": L["hash"], "outcome": S["outcome"], "views": [
        {"variant": v, "sha": sha[v],
         "disputed": sorted({x["mid"] for x in S.get("disputed", ()) if x["variant"] == v}),
         "rows": [{"mid": r["mid"], "action": r["action"], "origins": r["origins"], "support": r["support"],
                   "new": r["mid"] in new, **r[SIDE[v]]} for r in L["rows"]]} for v in views]}


def _certified(view, row):
    return (row["status"] in CARRIED and row["mid"] not in view.get("disputed", ())
            and _valid_dest(row.get("dest")) and bool(row.get("implementation")))


def _kept(view, status=None) -> dict:
    """Confirmed mechanisms on this variant, with every certified origin row."""
    out = {}
    for row in view["rows"]:
        if _certified(view, row) and (status is None or row["status"] == status):
            out.setdefault(_carried(row)[1], []).append(row)
    return out


def _counts(view, status=None):
    rows = [r for r in view["rows"] if r["status"] in CARRIED and (status is None or r["status"] == status)]
    return {"recorded": len(rows), "disputed": [r["mid"] for r in rows if not _certified(view, r)],
            "certified": len(_kept(view, status))}


def _proposition(point):
    """Only resolved evidence on the same version can corroborate a claim.
    The current report schema contains no independently linked test results."""
    refs = point.get("refs")
    if not point.get("why") or not refs or any(not _valid_dest(r) or r.get("ambiguous") is not False
                                               or not r.get("doc") for r in refs):
        return None
    # A proposed improvement is the action itself. Two checkers can
    # establish the same defect while recommending different remedies.
    action = None
    if point["kind"] == "improvement":
        if not isinstance(point.get("fix"), str) or _hollow(point["fix"]):
            return None
        action = " ".join(point["fix"].split())
    # Identical local codes may refer to different drafts in the two
    # readers' maps. No stable identity is available for them here.
    if (any(re.fullmatch(r"[A-Z]\d+", r["doc"]) for r in refs)
            or re.search(r"(?<![A-Za-z0-9_])[BCDFGJKMPQRTVW][2-9](?![A-Za-z0-9_])", point["why"] + " " + (action or ""))):
        return None
    places = sorted((r["doc"], r["start"], r["end"], r["quote"]) for r in refs)
    return (point["variant"], point["kind"], point.get("mid"), point["why"], point.get("polarity"), places, action)


def _confirmed(report, point, checks) -> list:
    """Look for the same proposition from another complete, independent checker."""
    claim = _proposition(point)
    if (claim is None or not report.get("complete") or report.get("checker") not in FAMILIES or point.get("clerical")
            or point["kind"] == "attribution" or not report.get("ledger")):
        return []
    if point.get("mid") and any(c["ledger"] == report["ledger"] and point["variant"] in c.get("variants", {})
                                and point["mid"] in _unverified(c, point["variant"]) for c in checks):
        return []
    out = []
    for other in checks:
        if (not other.get("complete") or other.get("checker") not in FAMILIES or other["ledger"] != report["ledger"]
                or other["checker"] == report["checker"]):
            continue
        for x in _points(other) + [x for x in other["issues"] if x["kind"] == "improvement"]:
            if x["id"] != point["id"] and not x.get("clerical") and _proposition(x) == claim:
                out.append(x["id"])
    return list(dict.fromkeys(out))


def _withheld_everywhere(checks, ledger, prior_ledgers) -> tuple:
    """Every disputed grouping on every checked version, keyed by (ledger hash, variant, mid), whatever branch goes out.
    A historical version whose ledger is not supplied cannot be expanded: a dispute there withholds every measure of
    that variant on that version (the second set, keyed by (ledger hash, variant))."""
    books = {h: p[0] for h, p in (prior_ledgers or {}).items()
             if isinstance(p, (list, tuple)) and p and isinstance(p[0], dict) and p[0].get("hash") == h}
    if ledger is not None:
        books[ledger["hash"]] = ledger
    keys, blanket = set(), set()
    for h in dict.fromkeys(c["ledger"] for c in checks):
        reports = [c for c in checks if c["ledger"] == h]
        for variant in dict.fromkeys(v for c in reports for v in c["variants"]):
            if variant not in SIDE:
                continue
            try:
                keys.update((h, variant, x["mid"]) for x in _withheld(books[h], reports, variant))
            except KeyError:
                # No ledger for this version, or one that does not hold its rows: keep every grouping uncertain.
                if any(_unverified(c, variant) for c in reports if variant in c["variants"]):
                    blanket.add((h, variant))
    return keys, blanket


def credit(P_, count, checks, *, ledger=None, prior_ledgers=None) -> list:
    """Who contributed what to the delivered text. Author, nominator, defect finder and merger are separate columns, and
    every measure named here stands in the delivered text. `checks` may hold the reports of earlier rounds too, so that
    a defect both checkers found and the merger then repaired still counts for its finders. With `ledger` (the current
    one) and `prior_ledgers` (shaped as bundle["priorLedgers"]), a disputed grouping withholds its credit on every branch
    and every checked version; a legacy call without either keeps the cleared-view computation."""
    tally, inventory = count["tally"], {r["mid"]: r for r in count["inventory"]}
    author = {r["draft"]: r["family"] for r in tally["rows"]}
    merger = author[tally["leaders"][0]]
    checks = [c for c in checks if c.get("checker") in FAMILIES and c["checker"] != merger]
    withheld = {(P_["ledger"], v["variant"], mid) for v in P_["views"] for mid in v.get("disputed", ())}
    for c in checks:
        for variant in c["variants"]:
            withheld.update((c["ledger"], variant, mid) for mid in _unverified(c, variant))
    blanket = set()
    if ledger is not None or prior_ledgers is not None:
        everywhere, blanket = _withheld_everywhere(checks, ledger, prior_ledgers)
        withheld |= everywhere
    rows = [(v["variant"], r) for v in P_["views"] for r in v["rows"] if _certified(v, r)
            and (P_["ledger"], v["variant"], r["mid"]) not in withheld]
    variants, out = [v["variant"] for v in P_["views"]], []

    def mechanisms(family, status=None):
        groups = {}
        for variant, r in rows:
            if family in owners[r["mid"]] and (status is None or r["status"] == status):
                groups.setdefault((variant, _carried(r)[1]), r["implementation"])
        return list(groups.values())

    def eligible(c, x):
        return (c["complete"] and (c["ledger"], x["variant"], x.get("mid")) not in withheld
                and not (x.get("mid") and (c["ledger"], x["variant"]) in blanket))

    owners = {r["mid"]: {merger} if r["new"] else {author[o["doc"]] for o in r["origins"] if o["doc"] in author}
              for _, r in rows}
    backers = {mid: set(inventory[mid]["support"]) if mid in inventory else set() for mid in owners}
    uniq = lambda values: list(dict.fromkeys(values))
    for t in tally["rows"]:
        fam = t["family"]
        own = [r for _, r in rows if fam in owners[r["mid"]]]
        reports = [c for c in checks if c["checker"] == fam]
        found = [(c, x, _confirmed(c, x, checks)) for c in reports for x in _points(c)
                 if x["impact"] == "material" and eligible(c, x)]
        better = [(c, x, _confirmed(c, x, checks)) for c in reports for x in c["issues"]
                  if x["kind"] == "improvement" and c["ledger"] == P_["ledger"]
                  and x["variant"] in variants and eligible(c, x)]
        out.append({
            "family": fam, "votes": t["votes"], "external": t["external"],
            "originals": uniq(r["mid"] for r in own),
            "recognized": uniq(r["mid"] for r in own if backers[r["mid"]] - {fam}),
            "nominated": uniq(r["mid"] for _, r in rows if fam in backers[r["mid"]] and owners[r["mid"]] != {fam}),
            "verifiedErrors": uniq(x["id"] for c, x, by in found if by),
            "verifiedImprovements": uniq(x["id"] for c, x, by in better if by),
            "confirmations": [{"id": x["id"], "by": by} for c, x, by in found + better if by],
            "integrated": uniq(r["mid"] for _, r in rows if fam == merger and r["status"] == ADOPTED),
            "retained": mechanisms(fam), "adopted": mechanisms(fam, ADOPTED), "had": mechanisms(fam, HAD),
            "evidence": [{**r["dest"], "doc": v} for v, r in rows if fam in owners[r["mid"]]]})
    return out


# ---- the files the user reads ----

_DIGIT = "一二三四五六七八九十"
_WON = {"unanimous": "一致胜出", "majority": "多数胜出", "external": "分票后胜出（三稿各得一票，比较去本家总分）"}
_SEEN = {"pass": "通过", "fail": "不通过", "unknown": "无法判断"}
_KIND = {"hard": "硬约束", "regression": "退步", "omission": "遗漏", "conflict": "冲突", "attribution": "取舍记录不符",
         "error": "错误", "improvement": "改进"}
_WEIGHT = {"material": "重要", "minor": "轻微"}
_WORK = {"primary": "主体", "repair": "补正", "retry": "重试", "revision": "修正", "redo": "重做", "split": "拆分", "host": "主持", "test": "检验", "independent": "独立审核",
         "author": "作者", "judge": "评委", "merger": "整合者", "checker": "复核人"}


def public_names(drafts, inventory, new=()) -> dict:
    """One naming order for the normal delivery, ties and partial exports."""
    if not isinstance(drafts, dict):
        drafts = {d["id"]: d for d in drafts}
    draft, judge, item, numbers, extra = {}, {}, {}, {}, 0
    for i, d in enumerate(sorted(drafts)):
        family = drafts[d]["family"] if isinstance(drafts[d], dict) else drafts[d]
        if family in judge:
            raise Bad("labels", "/drafts", "each family has one draft")
        draft[d], judge[family] = f"方案{_DIGIT[i]}", f"评委{_DIGIT[i]}"
    for r in inventory:
        d = r["draft"]
        if r["listed"]:
            numbers[d] = numbers.get(d, 0) + 1
            label = str(numbers[d])
        else:
            extra += 1
            label = f"补{extra}"
        item[r["mid"]] = f"{draft[d]}-{label}"
    item.update({n["mid"]: f"新增-{i}" for i, n in enumerate(new, 1)})
    if len(item) != len(inventory) + len(new):
        raise Bad("labels", "/inventory", "a measure has two public names")
    return {"draft": draft, "item": item, "judge": judge}


# Text written by a seat. IDs, hashes, exact quotes, original loose quotes,
# document bytes and diffs are outside this set, even when they resemble codes.
_PROSE = {"first_why", "strongest", "defect", "action", "reason", "why", "fix", "changes", "disagreement",
          "benefit", "conditions", "cost", "insertion", "test", "result", "implementation", "missing", "criterion",
          "assumption", "step", "input", "tradeoff", "resolution", "constraints", "retained", "adopted", "had"}


FOREIGN_LABEL = "〔另一读者的代号〕"


def _translate(value, writer, field=None):
    """A display copy in one writer's vocabulary. Locations keep exact slices."""
    docs, say = writer
    if isinstance(value, dict):
        return {k: (docs.get(v, v) if k == "doc" and "quote" in value else _translate(v, writer, k))
                for k, v in value.items()}
    if isinstance(value, list):
        return [_translate(v, writer, field) for v in value]
    return say(value) if field in _PROSE and isinstance(value, str) else value


def _old_map(b, labels, winner):
    """Rebuild the historical global namespace only where the evidence agrees."""
    docs = {**(b.get("codes") or {}), "winner": winner}
    for ballot in b["ballots"]:
        for n in ballot["nominations"] + ballot["extras"]:
            if docs.setdefault(n["doc"], n["draft"]) != n["draft"]:
                raise Bad("map", "/codes", "overlapping historical codes require the original reader maps")
    items = {}
    for code, d in docs.items():
        if d not in labels["draft"]:
            raise Bad("map", "/codes", "unknown historical draft")
        for mid, label in labels["item"].items():
            if label.startswith(labels["draft"][d] + "-"):
                items[code + "-" + label.split("-")[1].replace("补", "E")] = mid
    items.update({f"NEW-{i}": n["mid"] for i, n in enumerate(b["ledger"]["new"], 1)})
    return {"docs": docs, "items": items}


def _writer(b, labels, mp, *, merger=False, historical=None, plan=False):
    """Check the map against its own inventory. Only a historical ledger
    whose hash has no saved inventory needs the legacy NEW-n fallback."""
    if not isinstance(mp, dict) or not isinstance(mp.get("docs"), dict):
        raise Bad("map", "/readerMaps", "missing original reader map")
    docs = dict(mp["docs"])
    if ("basis" in mp and mp["basis"] not in {x["basis"] for x in b["ballots"]}
            or "order" in mp and (len(set(mp["order"])) != len(mp["order"]) or set(mp["order"]) != set(docs))
            or "copies" in mp and len(set(docs.values())) != len(docs)):
        raise Bad("map", "/readerMaps", "stale basis or ambiguous reader order")
    output = {"docs": {v: k for k, v in labels["draft"].items()}, "items": {v: k for k, v in labels["item"].items()}}
    for code, d in docs.items():
        if d in SIDE:
            output["docs"][NAME[d]] = d
            continue
        if d not in b["drafts"] or ("copies" in mp and mp["copies"].get(code) != digest(b["drafts"][d]["text"])):
            raise Bad("map", "/readerMaps", "a mapped document does not match its issued copy")
    if "winner" in docs and docs["winner"] != b["count"]["tally"]["leaders"][0]:
        raise Bad("map", "/readerMaps/merger", "wrong winner")
    extras = dict(mp.get("extras", {}))
    if merger:
        if docs.setdefault("self", "merged") != "merged":
            raise Bad("map", "/readerMaps/merger", "self must refer to the merged text")
        output["docs"][NAME["merged"]] = "merged"
        for n in b["ledger"]["new"]:
            code, mid = n["item"], n["mid"]
            if mp.get("items", {}).get(code) == mid:
                continue
            if extras.setdefault(code, mid) != mid:
                raise Bad("map", "/readerMaps/merger", "colliding novelty code")
    for code, mid in [*mp.get("items", {}).items(), *extras.items()]:
        head, _, number = code.rpartition("-")
        if mid not in labels["item"]:
            if historical and historical not in b.get("priorLedgers", {}) and head == "NEW" and number.isdigit():
                output["items"][f"旧稿新增-{number}"] = mid
                continue
            raise Bad("map", "/readerMaps", "unknown measure on this ledger")
        if head in docs and re.fullmatch(r"E?\d+", number):
            want = labels["draft"].get(docs[head], "") + "-"
            label = labels["item"][mid]
            if not (label.startswith(want + "补") if number.startswith("E") else label == want + number):
                raise Bad("map", "/readerMaps", "item number and document disagree")
        if head == "NEW" and number.isdigit():
            label = labels["item"][mid]
            if label != f"新增-{number}" and not (historical and label == f"旧稿新增-{number}"):
                raise Bad("map", "/readerMaps", "wrong novelty order")
    if plan:
        # Only the ledger uses self as a document reference. The sealed
        # plan can contain ordinary English or Python using that word.
        docs.pop("self", None)
    say = _recoder({**mp, "docs": docs, "extras": extras}, output)
    if b.get("readerMaps") is None:
        return docs, say
    # A code issued to another writer cannot silently survive a stale map.
    maps = b["readerMaps"]
    peers = [maps.get("merger"), *maps.get("ballots", {}).values(), *maps.get("reports", {}).values()]
    others = {k for peer in peers if peer for k in peer.get("docs", {})}
    others -= docs.keys() | mp.get("items", {}).keys() | extras.keys() | {"winner", "X", "Y", "self"}
    if not others:
        return docs, say
    foreign = re.compile(r"(?<![A-Za-z0-9_])(?:" + "|".join(map(re.escape, sorted(others))) + r")(?![A-Za-z0-9_])")

    def checked(text):
        if foreign.search(text):
            raise Bad("map", "/readerMaps", "text contains another reader's code")
        return say(text)
    # Only a checker's own proposed correction may hold a word that is another reader's code without being bound in
    # this map: the sealed record keeps that wording, the page shows a neutral label, never the alias (W4D 10).
    checked.neutral = lambda text: say(foreign.sub(FOREIGN_LABEL, text))
    return docs, checked


def _display(b, labels):
    """Apply each private map before composing pages. Never modify or reseal inputs."""
    maps = b.get("readerMaps")
    old = _old_map(b, labels, b["count"]["tally"]["leaders"][0]) if maps is None else None
    merger_map = old or maps.get("merger") or {"docs": {}}
    merger = _writer(b, labels, merger_map, merger=True)
    if maps is not None or b.get("codes"):
        try:
            plan = _writer(b, labels, merger_map, merger=True, plan=True)
            changed = plan[1](b["texts"]["merged"]) != b["texts"]["merged"]
        except Bad:
            changed = True
        if changed:
            raise Bad("recode", "/body/text", "the sealed plan contains reader aliases; correct it at the source")
    out = {k: b[k] for k in ("session", "rubric", "hard", "drafts", "texts", "repairs", "limits") if k in b}
    # A fallback note in older controller states embeds a private slot,
    # model and a free-form diagnostic. The model has its own usage row.
    out["limits"] = ["有岗位改用同一家族的备用模型，详见贡献表。" if
                     re.search(r"(?i)anthropic|openai|google|(?:author|judge|merger|checker)-\d+", note) else note
                     for note in b["limits"]]
    out["usage"] = [{k: u[k] for k in ("category", "role", "family", "gen", "requested", "observed", "wall_s",
                                       "weighted", "tokens", "usd", "outcome", "run_id") if k in u} for u in b["usage"]]
    out["ballots"], judges = [], {}
    for ballot in b["ballots"]:
        mp = old or maps.get("ballots", {}).get(ballot["hash"])
        writer = _writer(b, labels, mp)
        if maps is not None:
            if mp.get("basis", ballot["basis"]) != ballot["basis"] or any(
                    mp["docs"].get(n["doc"]) != n["draft"] or n["mid"] and mp["items"].get(n["item"]) != n["mid"]
                    for n in ballot["nominations"] + ballot["extras"]):
                raise Bad("map", "/readerMaps/ballots", "this map did not decode the sealed ballot")
        judges[ballot["family"]] = writer
        view = _translate(ballot, writer)
        view["none"] = {d: writer[1](why) for d, why in ballot["none"].items()}
        out["ballots"].append(view)

    actions, inventory = {}, []
    for r in b["count"]["inventory"]:
        action = r["action"] if r["listed"] else judges[r["reasons"][0]["family"]][1](r["action"])
        actions[r["mid"]] = action
        inventory.append({**r, "action": action, "reasons": [_translate(x, judges[x["family"]]) for x in r["reasons"]]})
    out["count"] = {**b["count"], "inventory": inventory}
    out["merge"] = {"constraints": _translate(b["merge"]["constraints"], merger, "constraints")}
    L = b["ledger"]
    new = _translate(L["new"], merger)
    actions.update({n["mid"]: n["action"] for n in new})

    def display_row(r):
        return {**_translate({k: v for k, v in r.items() if k != "action"}, merger), "action": actions[r["mid"]]}

    out["ledger"] = {**L, "new": new, "conflicts": _translate(L["conflicts"], merger),
                     "rows": [display_row(r) for r in L["rows"]]}
    out["projection"] = {**b["projection"], "views": [
        {**v, "rows": [display_row(r) for r in v["rows"]]} for v in b["projection"]["views"]]}
    out["credit"] = _translate(b["credit"], merger)
    out["checks"] = []
    # Earlier differences also quote a merger and a checker. Reconstruct those
    # quotations against their own ledger, including its original novelty IDs.
    ledgers = {L["hash"]: (L, out["ledger"], labels)}
    for h, (prior, mp) in b.get("priorLedgers", {}).items():
        if h == L["hash"]:
            continue
        if h != prior["hash"] or _hash(prior) != h or prior["count"] != L["count"]:
            raise Bad("ledger", "/priorLedgers", "wrong historical ledger or count")
        names = public_names(b["drafts"], inventory, prior["new"])
        for n in prior["new"]:
            names["item"][n["mid"]] = "旧稿" + names["item"][n["mid"]]
        previous = _writer({**b, "ledger": prior}, names, mp, merger=True, historical=h)
        old_actions = {**actions, **{n["mid"]: previous[1](n["action"]) for n in prior["new"]}}
        rows = [{**_translate({k: v for k, v in r.items() if k != "action"}, previous),
                 "action": old_actions[r["mid"]]} for r in prior["rows"]]
        ledgers[h] = (prior, {"hash": h, "rows": rows}, names)
    for c in b["checks"]:
        raw, shown, names = ledgers.get(c["ledger"], ledgers[L["hash"]])
        mp = old or maps.get("reports", {}).get(c["hash"])
        if old and raw is not L:
            mp = _old_map({**b, "ledger": raw}, names, b["count"]["tally"]["leaders"][0])
        history = c["ledger"] if c["ledger"] != L["hash"] else None
        writer = _writer(b, names, mp, historical=history)
        out["checks"].append(_display_check(c, writer, raw, shown))
    out["selection"] = _display_selection(b, out)
    out["sources"] = []
    for group in b.get("sources") or ():
        mp = old or maps.get("sources", {}).get(group["record"])
        if maps is not None and group["role"] == "judge" and group["record"] in maps.get("ballots", {}):
            if mp != maps["ballots"][group["record"]]:
                raise Bad("map", "/readerMaps/sources", "source index and ballot maps disagree")
        if mp is None and group["role"] != "author" and group["sources"]:
            raise Bad("map", "/readerMaps/sources", "missing map for a non-author source group")
        say = (_writer(b, labels, mp, merger=group["role"] == "merger")[1]
               if mp and group["role"] != "author" else lambda text: text)
        out["sources"].append({**group, "sources": [{**x, "finding": say(str(x.get("finding") or ""))}
                                                    for x in group["sources"]]})
    if b.get("sources") is None:
        out["sources"] = None
    return out


def _display_check(c, writer, raw_ledger, ledger):
    """A generated difference mixes an action, a ledger entry and a checker finding."""
    if c["ledger"] != ledger["hash"] or not c.get("complete") or not c.get("comparison"):
        return _translate(c, writer)
    rows = {r["mid"]: r for r in ledger["rows"]}
    raw = {r["mid"]: r for r in raw_ledger["rows"]}
    view = _translate({**c, "issues": [], "variants": {}}, writer)
    differences = {}
    for role, v in c["variants"].items():
        side = SIDE[role]
        shown = _translate({**v, "findings": []}, writer)
        view["variants"][role] = shown
        for f in v["findings"]:
            mid = f["mid"]
            # A verbatim copy of the ledger name belongs to its original
            # writer. A proposed correction belongs to this checker.
            if mid in raw and f["implementation"] == raw[mid][side]["implementation"]:
                found = _translate({**f, "implementation": None}, writer)
                found["implementation"] = rows[mid][side]["implementation"]
            else:
                found = _translate(f, (writer[0], getattr(writer[1], "neutral", writer[1])))
            shown["findings"].append(found)
            key = digest([c["comparison"], c["ledger"], c["checker"], "difference", [role, mid]])
            differences[key] = (mid, role, found)
    for x in c["issues"]:
        if x["id"] in differences:
            mid, role, f = differences[x["id"]]
            r = rows[mid]
            why = (f"“{r['action']}”在{NAME[role]}中，取舍记录写{_said(r[SIDE[role]])}，"
                   f"复核写{_said(f)}。{f['reason']}")
            view["issues"].append({**_translate({**x, "why": ""}, writer), "why": why})
        else:
            view["issues"].append(_translate(x, writer))
    return view


def _display_selection(b, out):
    """Resolve mixed-origin conditions by their linked findings, never global substitution."""
    s, translations = b["selection"], {}
    old, new = ([c for h in s["checks"] for c in data["checks"] if c["hash"] == h] for data in (b, out))
    for a, z in zip(old, new):
        for x, y in zip(_points(a), _points(z)):
            if x["id"] in s.get("cited", ()):
                for template in ("{}", "一家复核认为{}，另一家没有提出"):
                    prefix = NAME[x["variant"]] + "："
                    translations.setdefault(prefix + template.format(x["why"]), []).append(prefix + template.format(y["why"]))
    if s["conditions"]:
        trial = {r["mid"] for r in b["count"]["inventory"] if r.get("priority") == "test"}
        for v in SIDE:
            for a, z in zip(_open_points(b["ledger"], old, v, trial), _open_points(out["ledger"], new, v, trial)):
                translations.setdefault(a, []).append(z)
    return {**s, "conditions": list(dict.fromkeys(y for x in s["conditions"] for y in translations.get(x, [x])))}


class _Book:
    """Render only display copies. Authoritative hashes continue to name the original objects."""

    def __init__(self, b):
        complete = {c.get("hash") for c in b["checks"] if _coverage(b["ledger"], c) is not None}
        names = public_names(b["drafts"], b["count"]["inventory"], b["ledger"]["new"])
        self.draft, self.item, self.judge = names["draft"], names["item"], names["judge"]
        self.b = b = _display(b, names)
        self.tally, self.inventory = b["count"]["tally"], b["count"]["inventory"]
        self.ballots = sorted(b["ballots"], key=lambda x: list(self.judge).index(x["family"]))
        self.final = [c for h in b["selection"]["checks"] if h in complete for c in b["checks"] if c["hash"] == h]
        self.winner = self.tally["leaders"][0]

    def cell(self, text) -> str:
        return " ".join(str(text).split()).replace("|", "\\|")

    def brief(self, text, limit=160) -> str:
        """One line for the summary: the first sentence when it is short enough, else the text cut at the limit.
        The full text stays in checks.md, which the summary names."""
        text, depth = self.cell(text), 0
        for i, ch in enumerate(text[:limit]):        # the first full stop outside a quotation
            depth += (ch == "“") - (ch == "”")
            if ch == "。" and depth <= 0:
                return text[:i + 1]
        return text if len(text) <= limit else text[:limit].rstrip("，、；： ") + "……"

    def line(self, text) -> str:
        text = self.cell(text)
        return text if text.endswith(tuple("。！？.!?")) else text + "。"

    def place(self, loc, home=None) -> str:
        doc = home or loc["doc"]
        name = NAME.get({"self": "merged"}.get(doc, doc)) or self.draft.get(doc) or doc
        return name + " ".join(_line(loc).split())

    def label(self, row) -> str:
        return f"{self.item[row['mid']]}“{self.cell(row['action'])}”"


def _table(head, rows) -> list:
    line = lambda cells: "| " + " | ".join(map(str, cells)) + " |"
    return [line(head), "|" + " --- |" * len(head), *map(line, rows), ""]


def _listed(values, none="没有") -> str:
    values = list(values)
    return f"{len(values)}项：{'、'.join(values)}" if values else none


def rank_table(tally, ballots, drafts, judges):
    """Use the same public labels and point matrix for winners and ties."""
    ordered = sorted(ballots, key=lambda b: list(judges).index(b["family"]))
    rows = sorted(tally["rows"], key=lambda r: (r["rank"], drafts[r["draft"]]))
    return _table(("方案", *(judges[b["family"]] for b in ordered), "积分合计", "名次"),
                  [(drafts[r["draft"]], *(3 - b["ranking"].index(r["draft"]) for b in ordered),
                    r["points"], r["rank"]) for r in rows])


def _means(book) -> list:
    n = len(book.ballots)
    return [[book.draft[r["draft"]], r["votes"], f"{r['full'] / n:.2f}", f"{r['external'] / (n - 1):.2f}", r["rank"],
             r["external_rank"]] for r in book.tally["rows"]]


def _prefers(report) -> str:
    return "没有实质差别" if report["choice"] == "equal" else f"{NAME[report['choice']]}更好"


def _kept_lines(book, view, status) -> list:
    """One numbered line per mechanism, so that the heading's count and the list cannot part."""
    return [f"{i}. " + "，".join(f"{book.label(r)}（{r['support']}家支持）" for r in rows)
            + f"。{NAME[view['variant']]}{_line(rows[0]['dest'])}" for i, rows in enumerate(_kept(view, status).values(), 1)]


def _summary(book) -> list:
    b, t, s = book.b, book.tally, book.b["selection"]
    winner, n, views = book.draft[book.winner], len(book.ballots), b["projection"]["views"]
    refusal = {v: ("有一家复核不放行" if any(c["variants"][v]["sign"] == "fail" for c in book.final)
                   else "仍缺决定性事实或签字") for v in SIDE}
    out = ["# 会商结果", "", {
        "original": f"**交付原胜稿，也就是{winner}的原文。整合稿没有采用。**",
        "merged": f"**交付整合稿，主体架构出自{winner}。**",
        "conditional": f"**只给条件结论：{'、'.join(NAME[v] for v in s.get('variants', ()))}在第四节的条件查清之前不算通过。**",
        "branches": {2: "**原胜稿和整合稿并列交付，取舍条件见第四节。**",
                     1: "".join(f"**{NAME[v['variant']]}通过两家复核，交付。{NAME[o]}{refusal[o]}，只作未验收的备选附上，"
                                f"取舍条件见第四节。**" for v in views for o in SIDE if o != v["variant"]),
                     0: "**原胜稿和整合稿各有一家复核不放行，都未验收，并列附上，取舍条件见第四节。**"}[len(views)],
        "unresolved": "**没有可以验收的版本，所附文本都未验收。**",
        "incomplete": "**复核未完成，所附整合稿只是未验收草案。**",
        "repair": "**整合稿待修正，所附文本未验收。**",
        "invalid": "**票选第一、不可验收。投票记录保留，第二名不递补。**"}[s["outcome"]], "", "## 一　谁的架构胜出", ""]
    if t.get("voting") == RANKED:
        points = next(r["points"] for r in t["rows"] if r["draft"] == book.winner)
        out += [f"{winner}以{points}分胜出。每位评委按名次给3、2、1分，三家积分相加。", ""]
        out += rank_table(t, book.ballots, book.draft, book.judge)
    else:
        out += [f"{winner}得{next(r['votes'] for r in t['rows'] if r['draft'] == book.winner)}张第一票，{_WON[t['status']]}。"
                f"三家均分由{n}位评委给出，去本家均分由{n - 1}位评委给出，名次从1数起。", ""]
        out += _table(("方案", "第一票", "三家均分", "去本家均分", "均分名次", "去本家名次"), _means(book))
        out.append("去掉本家评分后名次有变化。" if t["rank_changed"] else "去掉本家评分后名次没有变化。")
        if t["dissent"]:
            out.append(f"去本家均分不低于胜出稿的有{'、'.join(book.draft[d] for d in t['dissent'])}。第一票决定胜负，各家理由见scores.md。")
    out += ["", "## 二　为什么交付这一版", ""]
    out += [f"- 复核人{_DIGIT[i]}盲读：{_prefers(c)}。{book.brief(c['blind']['why'], 240)}"
            for i, c in enumerate(book.final)]
    out += [f"- {book.cell(r)}" for r in s["reasons"]]
    out += [f"- 复核人{_DIGIT[i]}确认的改善：{book.brief(c['gain']['why'], 240)}" for i, c in enumerate(book.final) if c["gain"]]
    if b["repairs"]:
        out.append(f"- 整合稿按复核意见修正过{b['repairs']}次")
    out += ["", "## 三　各家哪些办法留下", ""]
    for view in views:
        if len(views) > 1:
            out += [f"### {NAME[view['variant']]}", ""]
        for status in CARRIED:
            lines, counts = _kept_lines(book, view, status), _counts(view, status)
            count, held = counts["recorded"], counts["disputed"]
            note = (f"，对应{count}条提名或原案措施，同一实现只计一次" if count != len(lines) else "")
            if held:
                note = f"，记录{count}条，争议或未核实{len(held)}条，核实实现{len(lines)}项"
            out += [f"**{status}{len(lines)}项**{note}", "", *lines, ""]
            out += [f"- 暂不计入：{book.label(r)}" for r in view["rows"] if r["mid"] in held]
        refused = [r for r in view["rows"] if r["status"] in (REJECTED, PENDING) and r["support"] > 1]
        if refused and view["variant"] == "merged":
            out += [f"**至少两家支持但没有采纳{len(refused)}项**", ""]
            out += [f"- {book.label(r)}：{book.line(r['why'])}" for r in refused] + [""]
        if waiting := [r for r in view["rows"] if r["status"] == PENDING]:
            out += [f"**待验{len(waiting)}项**", ""]
            out += [f"- {book.label(r)}。缺{book.cell(r['missing'])}，判据是{book.cell(r['criterion'])}" for r in waiting] + [""]
    if not views:
        out += ["没有通过复核的版本，所以不记任何措施为已采纳。", ""]
    elif [v["variant"] for v in views] == ["original"]:
        offers = [r for r in b["ledger"]["rows"] if r["after"]["status"] == ADOPTED]
        out += [f"**整合稿曾采纳、没有进入交付稿的可选改动{len(offers)}项**", "", *[f"- {book.label(r)}" for r in offers], ""]
    out += ["## 四　未决分歧和条件", ""]
    cited = {x["id"]: x for c in book.final for x in _points(c) if x["id"] in s.get("cited", ())}
    points = []
    for condition in s["conditions"]:
        links = [f"[{i[:8]}](checks.md#issue-{i})" for i, x in cited.items() if condition in (
            f"{NAME[x['variant']]}：{x['why']}", f"{NAME[x['variant']]}：一家复核认为{x['why']}，另一家没有提出")]
        points.append(f"- {book.brief(condition)}" + (" " + " ".join(links) if links else ""))
    points += [f"- 复核人{_DIGIT[i]}仍有异议：{book.brief(c['disagreement'])}" for i, c in enumerate(book.final) if c["disagreement"]]
    if disputed := s.get("disputed"):
        count = len({(x["variant"], x["mid"]) for x in disputed})
        points.append(f"- 取舍记录有争议{count}处或尚未核实。相关措施暂不记入各家贡献，待核实并由两家复核重新签字")
    shown = set(s.get("cited", ()))      # the issues that the conditions above already quote, and no others
    rest = [(i, x) for i, c in enumerate(book.final) for x in _points(c) if x["id"] not in shown]
    decisive = {x["id"] for c in book.final for v in SIDE for x in _blockers(c, v)}
    points += [f"- 复核人{_DIGIT[i]}（{_WEIGHT[x['impact']]}，{NAME[x['variant']]}）：{book.brief(x['why'])}"
               for i, x in rest if x["impact"] == "material" or x["id"] in decisive]
    minor = sum(1 for _i, x in rest if x["impact"] == "minor" and x["id"] not in decisive)
    out += (list(dict.fromkeys(points)) or ["- 没有记录到未决分歧"])
    out += ([f"- 另有轻微意见{minor}条。每条意见的全文、出处和修改建议见 checks.md"] if minor else
            ["- 每条意见的全文、出处和修改建议见 checks.md"] if points else [])
    out += ["", "## 五　限制", ""]
    out += [f"- {book.cell(x)}" for x in b["limits"]] + ["- 这是一场会商的结果，不能说明哪一家普遍更强", "", "## 六　用量", ""]
    kinds = {}
    for u in b["usage"]:
        kinds.setdefault((u["category"], u["role"]), []).append(u)
    out += _table(("类别", "岗位", "次数", "加权用量", "费用（美元）", "用时（分钟）"),
                  [(*(_WORK.get(x, x) for x in k), len(v), *_amounts(v)) for k, v in sorted(kinds.items())]
                  + [("合计", "", len(b["usage"]), *_amounts(b["usage"]))])
    return out


def _amounts(rows) -> tuple:
    return _sum(rows, "weighted", "{:,.0f}"), _sum(rows, "usd", "{:.2f}"), _sum(rows, "wall_s", "{:.1f}", 60)


def _sum(rows, key, form, per=1) -> str:
    known = [r[key] for r in rows if r.get(key) is not None]
    gap = len(rows) - len(known)
    return (form.format(math.fsum(known) / per) if known else "未记录") + (f"（缺{gap}次记录）" if known and gap else "")


def _scores(book) -> list:
    b = book.b
    ranked = book.tally.get("voting") == RANKED
    if ranked:
        out = ["# 排名积分和分项评分", "", "每家按第一、第二、第三名分别给3、2、1分。百分制评分用于排位，同分由该评委决定先后。", ""]
        out += rank_table(book.tally, book.ballots, book.draft, book.judge)
    else:
        out = ["# 评分和第一票", "", "## 汇总", ""]
        out += _table(("方案", "第一票", "三家均分", "去本家均分", "均分名次", "去本家名次"), _means(book))
        out += [f"三家均分是{len(book.ballots)}位评委总分的平均，去本家均分去掉该稿作者家族的评分。评委和方案按同一顺序编号，评委{_DIGIT[0]}与方案{_DIGIT[0]}同家，以下类推。", ""]
    for x in book.ballots:
        if ranked:
            order = "、".join(f"{book.draft[d]} {3-i}分" for i, d in enumerate(x["ranking"]))
            out += [f"## {book.judge[x['family']]}", "", f"{order}。{book.cell(x['first_why'])}", ""]
        else:
            out += [f"## {book.judge[x['family']]}", "", f"第一票：{book.draft[x['first']]}。{book.cell(x['first_why'])}", ""]
        out += _table(("方案", *(f"{r['criterion']}（{r['max']}）" for r in b["rubric"]), "百分制评分" if ranked else "总分"),
                      [(book.draft[d], *x["scores"][d]["parts"], x["scores"][d]["total"]) for d in sorted(x["scores"])])
        for d in sorted(x["scores"]):
            row = x["scores"][d]
            out += [f"- {book.draft[d]}最强处：{book.cell(row['strongest'])}", f"- {book.draft[d]}主要不足：{book.cell(row['defect'])}",
                    f"- 出处：{'，'.join(book.place(r) for r in row['refs'])}"]
        out.append("")
    return out


def _nominations(book) -> list:
    group = {"priority": "优先采纳", "test": "单独检验", "review": "复审去向"}
    out = ["# 措施提名", "", "支持只数“优先保留”，同一家对同一项只计一次。试验和反对另列，不加权也不相抵。", ""]
    out += _table(("措施", "内容", "支持", "试验", "反对", "归类"), [
        (book.item[r["mid"]], book.cell(r["action"]), len(r["support"]), len(r["trial"]), len(r["against"]), group[r["priority"]])
        for r in book.inventory])
    for r in book.inventory:
        sources = r["combination"] or [{**r["loc"], "doc": r["draft"]}]
        out += [f"## {book.label(r)}", "", "- 出处：" + "，".join(map(book.place, sources)) + ("" if r["listed"] else "，由评委补提")]
        for x in r["reasons"]:
            more = "".join(f"{name}：{book.line(x[k])}" for k, name in (
                ("benefit", "收益"), ("conditions", "条件"), ("cost", "代价"), ("insertion", "接入"), ("test", "检验"),
                ("assumption", "假设")) if x.get(k) and x[k].strip("-— "))
            out.append(f"- {book.judge[x['family']]}，{x['advice']}：{book.line(x['reason'])}{more}")
        out += ([] if r["reasons"] else ["- 没有评委对这一项表态"]) + [""]
    for x in book.ballots:
        out += [f"- {book.judge[x['family']]}认为{book.draft[d]}没有值得提名的措施：{book.cell(why)}" for d, why in sorted(x["none"].items())]
    return out


def _merge_ledger(book) -> list:
    L, views = book.b["ledger"], [v["variant"] for v in book.b["projection"]["views"]]
    out = ["# 整合取舍记录", "", {(): "没有版本通过复核，两列都只是记录。", ("original",): "交付的是原胜稿，以原胜稿一列为准，整合稿一列只作历史记录。",
                            ("merged",): "交付的是整合稿，以整合稿一列为准。"}.get(tuple(views), "两稿并列交付，各以自己的一列为准。"), ""]
    out += _table(("措施", "内容", "支持", *NAME.values()), [
        (book.item[r["mid"]], book.cell(r["action"]), r["support"], r["before"]["status"], r["after"]["status"]) for r in L["rows"]])
    total = lambda status, side: sum(r[side]["status"] == status for r in L["rows"])
    out += _table(("记录行数（含未核实）", *NAME.values()), [(s, *(total(s, side) for side in SIDE.values())) for s in STATUS])
    out += ["整合时不能破坏的约束：", "", *[f"- {book.cell(c)}" for c in book.b["merge"]["constraints"]], ""]
    held = {(v["variant"], mid) for v in book.b["projection"]["views"] for mid in v["disputed"]}
    for r in L["rows"]:
        out += [f"## {book.label(r)}", ""]
        for v in SIDE:
            if (v, r["mid"]) in held:
                out.append(f"- {NAME[v]}的这条记录有争议或尚未核实，暂不计入贡献。")
        origin = "，".join(book.place(o) for o in r["origins"])
        new = next((n for n in L["new"] if n["mid"] == r["mid"]), None)
        out.append(f"- 整合者新增，假设是{book.line(new['assumption'])}" + (f"参考{origin}" if origin else "") if new else
                   f"- 出处：{origin}")
        for v, side in SIDE.items():
            p = r[side]
            text = f"- {NAME[v]}：{p['status']}。{book.line(p['why'])}"
            if p["dest"]:
                text += f"位置：{book.place(p['dest'], v)}。"
            text += "".join(f"{name}：{book.line(p[k])}" for k, name in (
                ("implementation", "实现"), ("test", "检验"), ("result", "结果"), ("missing", "缺"), ("criterion", "判据")) if p[k])
            if p["critical"]:
                text += "结论取决于此项。"
            out.append(text + ("证据：" + "，".join(book.place(x) for x in p["evidence"]) if p["evidence"] else ""))
        out.append("")
    if L["conflicts"]:
        out += ["## 冲突", ""]
        out += [f"- {'、'.join(book.item[i] for i in c['items'])}：环节是{book.cell(c['step'])}。相同输入是{book.cell(c['input'])}。"
                f"取舍是{book.cell(c['tradeoff'])}。处理是{book.cell(c['resolution'])}"
                + ("。证据：" + "，".join(book.place(x) for x in c["evidence"]) if c["evidence"] else "")
                for c in L["conflicts"]] + [""]
    fence = "`" * max([3] + [len(m) + 1 for m in re.findall(r"`{3,}", L["diff"])])
    return out + ["## 原胜稿到整合稿的改动", "", f"{fence}diff", L["diff"].rstrip("\n"), fence, ""]


def _checks(book) -> list:
    rule = {h["id"]: h["rule"] for h in book.b.get("hard") or []}
    out = ["# 两家复核", "", "两家先盲读两稿并封存偏好，再看取舍记录逐项检查，互相看不到意见。", ""]
    for i, c in enumerate(book.final):
        out += [f"## 复核人{_DIGIT[i]}", "", f"盲读结论：{_prefers(c)}。{book.cell(c['blind']['why'])}", ""]
        out += [f"- {book.cell(x)}" for x in c["blind"]["changes"]] + [""]
        hard = {v: {h["id"]: _SEEN[h["verdict"]] for h in c["variants"][v]["hard"]} for v in SIDE}
        out += _table(("检查", *NAME.values()), [
            ("能否交付", *(_SEEN[c["variants"][v]["sign"]] for v in SIDE)),
            *((f"{h} {book.cell(rule.get(h, ''))}".strip(), *(hard[v][h] for v in SIDE)) for h in hard["original"])])
        by = {v: {f["mid"]: f"{f['status']}，{_SEEN[f['verdict']]}" for f in c["variants"][v]["findings"]} for v in SIDE}
        out += _table(("措施", *NAME.values()),
                      [(book.item[r["mid"]], *(by[v][r["mid"]] for v in SIDE)) for r in book.b["ledger"]["rows"]])
        for v, state in c["variants"].items():
            for h in state["hard"]:
                if h["verdict"] != "pass":
                    refs = "，".join(map(book.place, h["refs"])) or "未附出处"
                    out.append(f"- {NAME[v]}硬约束{h['id']}：{_SEEN[h['verdict']]}。{refs}")
            for f in state["findings"]:
                if f["verdict"] != "pass":
                    refs = "，".join(map(book.place, f["refs"])) or "未附出处"
                    out.append(f"- {NAME[v]}{book.item[f['mid']]}：{_SEEN[f['verdict']]}。{book.line(f['reason'])}{refs}")
        points = _points(c) + [x for x in c["issues"] if x["kind"] == "improvement"]
        out += [f"问题和建议{len(points)}条", ""]
        out += [f"- <a id=\"issue-{x['id']}\"></a>{_WEIGHT[x['impact']]}，{_KIND[x['kind']]}，{NAME[x['variant']]}"
                f"{'，' + book.item[x['mid']] if x['mid'] else ''}：{book.line(x['why'])}"
                f"位置：{'，'.join(book.place(r) for r in x['refs'])}。处理：{book.line(x['fix'])}" for x in points]
        out.append(f"- 改善：{book.line(c['gain']['why'])}位置：{'，'.join(map(book.place, c['gain']['refs']))}"
                   if c["gain"] else "- 没有报告改善")
        out += [f"- 仍有异议：{book.cell(c['disagreement'])}"] if c["disagreement"] else []
        out.append("")
    if shared := book.b["selection"]["common"]:
        out += [f"## 两家都核过的共同段落{len(shared)}处", "", *[f"- {book.place(x)}" for x in shared], ""]
    return out


def _contributions(book) -> list:
    b = book.b
    rows = {r["mid"]: r for r in b["ledger"]["rows"]}
    points = {x["id"]: x for c in b["checks"] for x in _points(c) + c["issues"]}
    out = ["# 各家贡献", "", "只记交付稿里留下的措施。原创、提名、查错和整合分开记，一项措施可以同时出现在几家名下。", ""]
    home = {d["family"]: k for k, d in b["drafts"].items()}
    others = len(book.ballots) - 1
    if book.tally.get("voting") == RANKED:
        awards = {r["draft"]: r["points"] for r in book.tally["rows"]}
        out += _table(("家族", "方案", "积分合计"),
                      [(c["family"], book.draft[home[c["family"]]], awards[home[c["family"]]]) for c in b["credit"]])
    else:
        out += _table(("家族", "方案", "第一票", "去本家均分"), [
            (c["family"], book.draft[home[c["family"]]], c["votes"], f"{c['external'] / others:.2f}") for c in b["credit"]])
    for v in b["projection"]["views"]:
        for status in CARRIED:
            counts = _counts(v, status)
            out.append(f"- {NAME[v['variant']]}{status}记录{counts['recorded']}条，争议或未核实{len(counts['disputed'])}条，"
                       f"核实实现{counts['certified']}项")
    if held := [m for v in b["projection"]["views"] for m in v.get("disputed", ())]:
        out += [f"取舍记录有争议、暂不记入的措施：{_listed(book.label(rows[m]) for m in dict.fromkeys(held))}。"
                "待整合者改正取舍记录、两家复核重新签字后再记。", ""]
    for c in b["credit"]:
        names = lambda key: _listed(book.label(rows[m]) for m in c[key])
        by = {x["id"]: x["by"] for x in c.get("confirmations", ())}
        told = lambda key: _listed(book.cell(points[i]["why"]) + "".join(
            f"（另一家的印证：{book.brief(points[o]['why'], 80)}）" for o in by.get(i, ())[:1]) for i in c[key])
        out += [f"## {c['family']}", "", f"- 原创并留下：{names('originals')}", f"- 其中得到他家支持：{names('recognized')}",
                f"- 提名他家措施并留下：{names('nominated')}", f"- 作为整合者采纳：{names('integrated')}",
                f"- 自家原创落实成的采纳实现：{_listed(map(book.cell, c['adopted']))}",
                f"- 自家原创落实成的原有实现：{_listed(map(book.cell, c['had']))}",
                f"- 指出并经另一家独立印证的重要问题：{told('verifiedErrors')}", f"- 提出并经另一家独立印证的改进：{told('verifiedImprovements')}", ""]
    out += ["## 模型和用量", ""] + _table(("家族", "岗位", "类别", "请求型号", "观测型号", "加权用量", "费用（美元）", "用时（分钟）"), [
        (u["family"], _WORK.get(u["role"], u["role"]), _WORK.get(u["category"], u["category"]),
         (u.get("requested") or {}).get("model") or "未记录", _model(u.get("observed")), *_amounts([u])) for u in b["usage"]])
    return out


def _model(seen) -> str:
    return "、".join([seen] if isinstance(seen, str) else seen or []) or "未核实"


def _plans(b) -> dict:
    """The texts under names that say whether they passed. One delivered text is `final-plan.md`, byte for byte. Every
    other candidate comes along as `unaccepted-<variant>.md`, whatever was delivered."""
    views = [v["variant"] for v in b["projection"]["views"]]
    files = ({"final-plan.md": b["texts"][views[0]].encode()} if len(views) == 1 else
             {f"final-plan-{v}.md": b["texts"][v].encode() for v in views})
    return files | {f"unaccepted-{v}.md": b["texts"][v].encode() for v in SIDE if v not in views}


def _candidates(b) -> dict:
    """Both candidate texts with their status and the file that holds each."""
    s, views = b["selection"], [v["variant"] for v in b["projection"]["views"]]
    sha = {"original": b["ledger"]["original"], "merged": b["ledger"]["merge"]}
    word = {"original": "delivered", "merged": "delivered", "conditional": "conditional", "branches": "branch"}

    def status(v):
        if v in views:
            return word[s["outcome"]]
        if v in s.get("variants", ()):
            return "uncleared"
        return "not-selected" if views else "unaccepted"
    name = lambda v: ("final-plan.md" if len(views) == 1 else f"final-plan-{v}.md") if v in views else f"unaccepted-{v}.md"
    return {v: {"name": NAME[v], "sha": sha[v], "status": status(v), "file": name(v)} for v in SIDE}


def _drafts(book) -> dict:
    """The three anonymous drafts, so that their bytes are counted with the delivery."""
    return {f"drafts/{book.draft[d]}.md": x["text"].encode() for d, x in sorted(book.b["drafts"].items())}


def _public(book):
    """Only the explicit display schema leaves the host. Hashes are provenance
    keys, never the hash of a renamed display copy."""
    b = book.b
    out = deepcopy({k: b[k] for k in ("session", "rubric", "hard", "selection", "projection", "count", "ledger",
                                      "checks", "credit", "ballots", "usage", "limits", "repairs") if k in b})
    tally = out["count"]["tally"]
    tally["first"] = {book.judge[f]: book.draft[d] for f, d in tally["first"].items()}
    for key in ("leaders", "dissent"):
        tally[key] = [book.draft[d] for d in tally[key]]
    for r in tally["rows"]:
        r["draft"] = book.draft[r["draft"]]
    for ballot in out["ballots"]:
        ballot["judge"] = book.judge[ballot["family"]]
        ballot["first"] = book.draft[ballot["first"]]
        if "ranking" in ballot:
            ballot["ranking"] = [book.draft[d] for d in ballot["ranking"]]
            ballot["points"] = dict(zip(ballot["ranking"], (3, 2, 1)))
        for key in ("scores", "none"):
            ballot[key] = {book.draft[d]: val for d, val in ballot[key].items()}
        for n in ballot["nominations"] + ballot["extras"]:
            n.pop("doc", None)
            n.pop("item", None)
            n["draftLabel"] = book.draft[n["draft"]]
            if n["mid"]:
                n["itemLabel"] = book.item[n["mid"]]
    for r in out["count"]["inventory"]:
        r["draftLabel"], r["itemLabel"] = book.draft[r["draft"]], book.item[r["mid"]]
        for x in r["reasons"]:
            x["judge"] = book.judge[x["family"]]
    for r in out["ledger"]["new"]:
        r["item"] = book.item[r["mid"]]
    out["implementationCounts"] = {}
    for view in out["projection"]["views"]:
        out["implementationCounts"][view["variant"]] = {
            **_counts(view), "byStatus": {status: _counts(view, status) for status in CARRIED}}
        for r in view["rows"]:
            r["certified"] = _certified(view, r)
    for _, loc in _places(out, ""):
        doc = loc["doc"]
        loc["doc"] = book.draft.get(doc, NAME.get("merged" if doc == "self" else doc, doc))
    return out


def _source_url(url):
    """Keep web origins and paths or a local basename, without query or user info."""
    url = re.split(r"[?#]", str(url or ""))[0]
    web = re.fullmatch(r"(?i)(https?://)([^/\s]+)(/\S*)?", url)
    if web:
        return web[1] + web[2].rsplit("@", 1)[-1] + (web[3] or "")
    return re.split(r"[\\/]", url.rstrip("/\\"))[-1]


def _sources(rows):
    if rows is None:
        return None
    out = []
    for r in rows:
        cited = []
        for x in r["sources"]:
            finding = re.sub(r"(?i)https?://[^\s<>，。]+|(?:file://)?/(?:Users|private|home|tmp)/[^\s<>，。]+",
                             lambda m: _source_url(m[0]), x["finding"])
            cited.append({"id": x.get("id"), "url": _source_url(x.get("url")), "date": x.get("date"),
                          "access": x.get("access"), "finding": finding})
        out.append({"record": r["record"], "role": r["role"], "family": r["family"], "sources": cited})
    return out


def _selection_for(bundle):
    L = bundle["ledger"]
    selection = select(L, bundle["checks"],
                       {"repairs": bundle["repairs"], "structural": bundle.get("structural"),
                        "trialMids": [r["mid"] for r in bundle["count"]["inventory"] if r.get("priority") == "test"]})
    current = [c for c in bundle["checks"] if c["ledger"] == L["hash"]]
    expected = {h["id"] for h in bundle.get("hard") or []}
    if selection["outcome"] != "incomplete":
        if any(c["checker"] == bundle["merge"]["family"] for c in current):
            raise Bad("check", "/checks", "the family that merged cannot check its own merge")
        if bundle.get("hard") is not None and any(_coverage(L, c) != expected for c in current):
            raise Bad("coverage", "/checks", "the checks do not cover every issued hard constraint exactly once")
    return selection


def render(bundle) -> dict:
    """Every file of the delivery, from sealed records only. Families appear in contributions.md and record.json."""
    if _selection_for(bundle) != bundle["selection"]:
        raise Bad("selection", "/selection", "the selection is not supported by the current reports")
    return _render(bundle, _Book(bundle))


def _render(bundle, book):
    selected = project(bundle["selection"], bundle["ledger"])
    if [v["variant"] for v in selected["views"]] != [v["variant"] for v in bundle["projection"]["views"]]:
        raise Bad("projection", "/projection", "only positively cleared variants can be published")
    pages = {"summary.md": _summary, "scores.md": _scores, "nominations.md": _nominations, "merge-ledger.md": _merge_ledger,
             "checks.md": _checks, "contributions.md": _contributions}
    files = _plans(bundle) | _drafts(book) | {name: ("\n".join(page(book)).rstrip("\n") + "\n").encode()
                                              for name, page in pages.items()}
    record = _public(book)
    record["drafts"] = {d: {"name": book.draft[d], "family": x["family"], "version": x["version"],
                            "file": f"drafts/{book.draft[d]}.md"} for d, x in bundle["drafts"].items()}
    record["constraints"] = book.b["merge"]["constraints"]
    record["candidates"] = _candidates(bundle)
    record["sources"] = _sources(book.b["sources"])
    record["measures"], record["files"] = book.item, {name: digest(raw) for name, raw in files.items()}
    return files | {"record.json": canon(record)}


# ---- the last check before hand-over ----

def verify_delivery(bundle, files) -> bool:
    """Counts, places, hashes and statuses again from the records, then the files byte for byte."""
    e, L = _Errors(), bundle["ledger"]
    _recount(e, bundle)
    book = _Book(bundle)
    merge = {**bundle["merge"], "text": bundle["texts"]["merged"],
             "rows": [{k: r[k] for k in ("mid", "before", "after")} for r in L["rows"]]}
    try:
        if ledger(bundle["count"], merge) != L or merge["original"]["text"] != bundle["texts"]["original"]:
            e.add("ledger", "/ledger", "the ledger does not follow from the count and the two texts")
    except Bad as bad:
        e.extend(bad.errors)
    for i, c in enumerate(bundle["checks"]):
        if c["hash"] != _hash(c):
            e.add("check", f"/checks/{i}", "this report is not the one that was sealed")
        if c["checker"] == bundle["merge"]["family"]:
            e.add("check", f"/checks/{i}/checker", "the family that merged cannot check its own merge")
    texts = {d: x["text"] for d, x in bundle["drafts"].items()} | dict(bundle["texts"], self=bundle["texts"]["merged"])
    display_checks = [c for c in book.b["checks"] if c["ledger"] == L["hash"]]
    for at, loc in _places([L, display_checks, bundle["ballots"]], ""):
        text = texts.get(loc["doc"])
        if text is None:  # common documents are resolved at submission
            continue
        start, end = loc["start"], loc["end"]
        if (not 0 <= start < end <= len(text) or text[start:end] != loc["quote"]
                or loc["line"] != 1 + text.count("\n", 0, start)
                or loc["end_line"] != 1 + text.count("\n", 0, end - 1)):
            e.add("place", at, f"“{loc['quote'][:60]}” does not stand at this place of {loc['doc']}")
    e.stop()
    selection = _selection_for(bundle)
    if selection != bundle["selection"]:
        e.add("selection", "/selection", f"the two reports give {selection['outcome']}, "
              f"the record says {bundle['selection']['outcome']}")
    e.stop()
    projection = project(selection, L)
    if projection != bundle["projection"]:
        told = {(v["variant"], r["mid"]): r for v in bundle["projection"]["views"] for r in v["rows"]}
        wrong = [f"{NAME[v['variant']]} {book.label(r)}" for v in projection["views"] for r in v["rows"]
                 if told.get((v["variant"], r["mid"])) != r]
        e.add("projection", "/projection", f"differs from the ledger: {'、'.join(wrong) or 'extra rows or another version'}")
    if credit(projection, bundle["count"], bundle["checks"], ledger=L,
              prior_ledgers=bundle.get("priorLedgers", {})) != bundle["credit"]:
        e.add("credit", "/credit", "the contributions do not follow from the delivered text")
    e.stop()
    want = _render(bundle, book)
    for name in sorted(want.keys() | files.keys()):
        if name not in files or name not in want:
            e.add("file", f"/{name}", "this file is missing" if name in want else "this file is not part of the delivery")
        elif files[name] != want[name]:
            if name == "summary.md":
                _missing_measures(e, book, book.b["projection"], files[name])
            e.add("file", f"/{name}", _first_difference(want[name], files[name]))
    e.stop()
    return True


def _missing_measures(e, book, projection, raw):
    lines = [x for x in raw.decode("utf-8", "replace").split("\n") if re.match(r"\d+\. ", x)]
    for view in projection["views"]:
        for status in CARRIED:
            kept = _kept(view, status)
            for row in (r for rows in kept.values() for r in rows):
                if not any(book.label(row) in x for x in lines):
                    e.add("retained-missing", "/summary.md", f"{NAME[view['variant']]}{status}{len(kept)}项，摘要漏列{book.label(row)}")


def _first_difference(want, got) -> str:
    a, b = want.split(b"\n"), got.split(b"\n")
    n = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
    show = lambda rows: rows[n].decode("utf-8", "replace")[:120] if n < len(rows) else "end of file"
    return f"line {n + 1} must read “{show(a)}” and reads “{show(b)}”"


def _places(obj, at):
    if isinstance(obj, dict):
        if {"doc", "quote", "start", "end"} <= obj.keys():
            yield at, obj
        else:
            for k, v in obj.items():
                yield from _places(v, f"{at}/{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _places(v, f"{at}/{i}")


def _recount(e, bundle):
    """Votes, sums and supports once more from the ballots, independently of the module that counted them first."""
    count, ballots, drafts = bundle["count"], bundle["ballots"], bundle["drafts"]
    tally = count["tally"]
    if tally["first"] != {b["family"]: b["first"] for b in ballots}:
        e.add("count", "/count/tally/first", "first votes do not match their judges")
    if count["hash"] != _hash(count) or sorted(b["hash"] for b in ballots) != sorted(count["ballots"]):
        e.add("count", "/count", "the count is not the sealed one or was made on other ballots")
    for r in tally["rows"]:
        given = {b["family"]: b["scores"][r["draft"]]["total"] for b in ballots}
        told = {"votes": sum(b["first"] == r["draft"] for b in ballots), "full": sum(given.values()),
                "external": sum(given.values()) - given.get(r["family"], 0), "family": drafts[r["draft"]]["family"]}
        for key, value in told.items():
            if r[key] != value:
                e.add("count", f"/count/tally/rows/{r['draft']}/{key}", f"the ballots give {value}, the count says {r[key]}")
    if tally.get("voting") == RANKED:
        # Rebuild independently of tally() from each ballot's ordered codes.
        totals = dict.fromkeys(drafts, 0)
        if (len(ballots) != 3 or {b["family"] for b in ballots} != set(FAMILIES)
                or sorted(r["draft"] for r in tally["rows"]) != sorted(drafts)):
            e.add("count", "/count/tally", "expected all three proposals and all three judges")
            return
        for b in ballots:
            order = b.get("ranking")
            if (not isinstance(order, list) or len(order) != 3 or not all(isinstance(d, str) for d in order)
                    or set(order) != set(drafts)
                    or order[0] != b["first"] or [b["scores"][d]["total"] for d in order] !=
                    sorted((v["total"] for v in b["scores"].values()), reverse=True)):
                e.add("count", "/ballots", "invalid ranking")
                return
            for d, points in zip(order, (3, 2, 1)):
                totals[d] += points
        for row in tally["rows"]:
            points = totals[row["draft"]]
            if row.get("points") != points or row["rank"] != 1 + sum(n > points for n in totals.values()):
                e.add("count", "/count/tally/rows", "rank points or place differ from ballots")
        best = sorted(d for d, value in totals.items() if value == max(totals.values()))
        status = "ranked" if len(best) == 1 else "tie"
    elif "voting" in tally or any("ranking" in b for b in ballots):
        e.add("count", "/count/tally/voting", "unknown or inconsistent voting method")
        return
    else:
        top = max(r["votes"] for r in tally["rows"])
        key = "votes" if top > 1 else "external"
        best = sorted(r["draft"] for r in tally["rows"] if r[key] == max(x[key] for x in tally["rows"]))
        status = {3: "unanimous", 2: "majority"}.get(top) or ("external" if len(best) == 1 else "tie")
    if (status, best) != (tally["status"], sorted(tally["leaders"])):
        e.add("count", "/count/tally", f"the ballots give {status} for {', '.join(best)}")
    version, support, trial = {d: x["version"] for d, x in drafts.items()}, {}, {}
    for b in ballots:
        for n in b["nominations"] + b["extras"]:
            if n["mid"] and n["combination"]:      # a combination is no vote for a listed measure (ruling M4)
                e.add("count", f"/ballots/{b['hash']}", f"{b['family']} gives one row to a listed measure and a "
                      "combination; each needs its own row, and the row counts for neither")
                continue
            if n["advice"] not in ("优先保留", "值得试验"):
                continue
            mid = n["mid"]
            if n["combination"]:
                spans = sorted({(x["doc"], x["start"], x["end"]) for x in (n["loc"], *n["combination"])})
                mid = digest(["combo", [[d, version.get(d), [i, j]] for d, i, j in spans], n["action"], n["assumption"]])
            elif not mid:
                mid = digest([n["draft"], version[n["draft"]], [n["loc"]["start"], n["loc"]["end"]], n["action"]])
            votes = support if n["advice"] == "优先保留" else trial
            votes.setdefault(mid, set()).add(b["family"])
    for r in count["inventory"]:
        if len(set(r["support"])) != len(r["support"]) or set(r["support"]) != support.get(r["mid"], set()):
            e.add("count", f"/count/inventory/{r['mid']}", f"“{r['action']}”: the ballots give {len(support.get(r['mid'], ()))} "
                  f"supporting families, the count says {len(r['support'])}")
        votes, tests = support.get(r["mid"], set()), trial.get(r["mid"], set())
        priority = "priority" if len(votes) >= 2 else "test" if votes or tests else "review"
        if set(r["trial"]) != tests or r["priority"] != priority:
            e.add("count", f"/count/inventory/{r['mid']}/priority", "trial advice or priority differs from the ballots")
