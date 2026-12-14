"""Panel protocol v3, final stage: ledger, blind seal, item check, selection, contributions, rendered delivery.

The case is synthetic and modelled on a real miss: eight measures were adopted from two losing drafts, and the summary
listed seven. Drafts, ballots, maps and counts are made by the production module panel_v3_vote."""
import copy
import itertools
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import panel_v3_final as fin
import panel_v3_vote as vote
from panel_v3_vote import Bad

KEEP, TRY, NOTHING = "优先保留", "值得试验", "无此建议"
FAMILY = {"d1": "anthropic", "d2": "openai", "d3": "google"}
ACTIONS = {
    "d1": ["把每个数字登记成一行", "正文写完再写导语"],
    "d2": ["遮正文时连章标题一并遮住", "落点须交代决定性依据", "按体裁划定适用范围", "用29.9和30.1检查舍入"],
    "d3": ["导语只写全立题和钩子事实", "两句裁定原文不动", "三种处置法都保留", "空格按路由退回"]}
TEXT = {d: f"# 方案\n\n共同要求是只用标准库。\n\n本稿从{d}的思路出发。\n\n" + "".join(f"- {a}。\n" for a in acts) + "\n正文完。"
        for d, acts in ACTIONS.items()}
COMMON = {"question.md": "只用标准库，并且写明检验。"}
HARD = ["H1", "H2"]
GRAFTS = [(d, a) for d in ("d2", "d3") for a in ACTIONS[d]]
NONE = {"dest": None, "implementation": None, "test": "未检验", "result": "未检验", "evidence": [], "missing": None,
        "criterion": None, "critical": False}


def draft(d):
    return vote.validate("draft", {"text": TEXT[d], "basis": "样例", "conditions": "总是", "failure": "改名", "measures": [
        {"action": a, "loc": {"doc": "self", "quote": a}, "why": "防错", "conditions": "总是", "risk": "慢"}
        for a in ACTIONS[d]]}, {})


BODIES = {d: draft(d) for d in TEXT}
VERSION = {d: vote.digest(b) for d, b in BODIES.items()}
CATALOG = vote.catalog([{"id": d, "version": VERSION[d], "family": FAMILY[d], "body": b} for d, b in BODIES.items()])
MID = {(m["draft"], m["action"]): m["mid"] for m in CATALOG}


def reader(slot, order, labels):
    docs = [{"id": d, "text": TEXT[d], "mids": [m["mid"] for m in CATALOG if m["draft"] == d]} for d in TEXT]
    return vote.make_map({"slot": slot, "basis": "f" * 64, "stage": "x", "docs": docs}, order, labels)


MERGE_MAP = reader("merger-1", ["d1", "d3", "d2"], ["winner", "K3", "M7"])
CHECK_MAP = {"openai": reader("checker-1", ["d2", "d1", "d3"], ["Q2", "R4", "T6"]),
             "google": reader("checker-2", ["d3", "d1", "d2"], ["G5", "H8", "P9"])}


def ballot(family, totals, first, keep, extras=()):
    mp = reader(family, *{"anthropic": (["d2", "d1", "d3"], ["A2", "B3", "C4"]), "openai": (["d1", "d3", "d2"], ["D5", "E6", "F7"]),
                          "google": (["d3", "d2", "d1"], ["J8", "L9", "N2"])}[family])
    local = {d: k for k, d in mp["docs"].items()}
    known = {m["mid"]: m for m in CATALOG}
    parts = lambda n: [min(cap, max(0, n - low)) for cap, low in ((35, 0), (25, 35), (20, 60), (15, 80), (5, 95))]
    body = {"scores": [{"doc": local[d], "parts": parts(n), "total": n, "strongest": f"{local[d]}步骤清楚", "defect": "缺样例",
                        "refs": [{"doc": local[d], "quote": "正文完"}]} for d, n in totals.items()],
            "first": local[first], "why": f"{local[first]}的主架构最完整", "none": {},
            "extras": [{"doc": local[d], "item": None, "loc": {"doc": local[d], "quote": quote}, "action": action, "advice": KEEP,
                        "reason": f"{local[d]}自己没有列出", "benefit": "更准", "conditions": "总是", "cost": "慢", "insertion": "第二步",
                        "test": "跑样例", "combination": [{"doc": local[x], "quote": q} for x, q in more],
                        "assumption": "两步互不干扰" if more else None} for d, quote, action, more in extras],
            "nominations": [{"doc": local[known[mid]["draft"]], "item": item, "action": known[mid]["action"],
                             "loc": {"doc": local[known[mid]["draft"]], "quote": known[mid]["action"]},
                             "advice": keep.get((known[mid]["draft"], known[mid]["action"]), NOTHING),
                             "reason": f"{item}能防错", "benefit": "更准", "conditions": "总是", "cost": "慢", "insertion": "第二步",
                             "test": "跑样例", "combination": [], "assumption": None} for item, mid in mp["items"].items()]}
    body = vote.validate("ballot", body, {"rubric": vote.RUBRIC, "docs": {k: TEXT[d] for k, d in mp["docs"].items()},
                                          "items": {i: {"doc": i.split("-")[0], "action": known[m]["action"],
                                                        "quote": known[m]["action"]} for i, m in mp["items"].items()}})
    return vote.decode({"hash": vote.digest([family, body]), "family": family, "basis": "f" * 64, "map_hash": vote.digest(mp),
                        "status": "active", "body": body}, mp)


BALLOTS = [ballot("anthropic", {"d1": 88, "d2": 80, "d3": 70}, "d1", {g: KEEP for g in [*GRAFTS, ("d1", ACTIONS["d1"][0])]}),
           ballot("openai", {"d1": 90, "d2": 85, "d3": 71}, "d1", {g: KEEP for g in GRAFTS[:-1]}),
           ballot("google", {"d1": 79, "d2": 84, "d3": 86}, "d3", {GRAFTS[0]: KEEP, GRAFTS[-1]: TRY})]


def count_of(ballots):
    freeze = {"hash": "f" * 64, "epoch": 1, "drafts": {d: {"version": VERSION[d], "family": f} for d, f in FAMILY.items()}}
    count = {"tally": vote.tally(freeze, ballots), "inventory": vote.nominations(CATALOG, ballots),
             "ballots": [b["hash"] for b in ballots]}
    return {**count, "hash": vote.digest(count)}


COUNT = count_of(BALLOTS)


def merged_text(grafts=GRAFTS):
    return TEXT["d1"] + "\n\n## 吸收\n\n" + "".join(f"- 复核时{a}，并留记录。\n" for _, a in grafts)


def merge_body(grafts=GRAFTS):
    """The merge as the seat writes it: the trunk's two measures stay, the named grafts go in, the others are refused."""
    rows = []
    for item, mid in MERGE_MAP["items"].items():
        m = next(m for m in CATALOG if m["mid"] == mid)
        a = m["action"]
        if m["draft"] == "d1":
            had = {**NONE, "status": "原有", "why": "主稿已经这样做", "implementation": f"做法 {a[:4]}",
                   "test": "给两行相同数字，核对是否保留两条记录", "result": "登记表有两条独立记录"}
            before, after = {**had, "dest": {"doc": "winner", "quote": a}}, {**had, "dest": {"doc": "self", "quote": a}}
        else:
            before = {**NONE, "status": "否决", "why": "原稿缺这一步，无法发现漏查"}
            after = ({**NONE, "status": "采纳", "why": "能防错", "dest": {"doc": "self", "quote": f"复核时{a}"},
                      "implementation": f"做法 {a[:4]}", "test": f"分别启用和关闭“{a}”核对漏项", "result": "通过"} if (m["draft"], a) in grafts else
                     {**NONE, "status": "否决", "why": "与登记步骤重复", "test": "两种做法各跑一遍", "result": "结果相同，多用一倍时间"})
        rows.append({"item": item, "before": before, "after": after})
    return {"constraints": ["只用标准库"], "text": merged_text(grafts), "new": [], "rows": rows, "conflicts": []}


CTX = {"docs": {k: TEXT[d] for k, d in MERGE_MAP["docs"].items()}, "common": COMMON,
       "items": {i: {"doc": i.split("-")[0], "mid": mid, "priority": r["priority"], "support": len(r["support"])}
                 for i, mid in MERGE_MAP["items"].items() for r in COUNT["inventory"] if r["mid"] == mid}}


def merge_of(body):
    ok = fin.validate("merge", body, CTX)
    return dict(fin.decode_merge(ok, MERGE_MAP), family="anthropic",
                original={"draft": "d1", "version": VERSION["d1"], "text": TEXT["d1"]})


def pair_of(L, merge, flip=False):
    sides = ("merged", "original") if flip else ("original", "merged")
    text = {"original": merge["original"]["text"], "merged": merge["text"]}
    return {**{k: {"role": r, "sha": vote.digest(text[r].encode()), "text": text[r]} for k, r in zip("XY", sides)},
            "hash": vote.digest([flip, L["hash"]]), "common": COMMON}


def report(L, merge, family="openai", choice="merged", hook=None, flip=None, gain=True):
    """One honest checker: seals `choice`, then confirms the ledger line by line. `hook(body, X_or_Y_of_role)` spoils it."""
    flip = (family == "google") if flip is None else flip
    pair, mp = pair_of(L, merge, flip), CHECK_MAP[family]
    at = {pair[k]["role"]: k for k in "XY"}
    seal = fin.compare_seal(pair, {"choice": at.get(choice, "equal"), "why": f"按题卡比较，{at['merged']}多了检验",
                                   "changes": [f"{at['merged']}补了复核记录"], "refs": [
                                       {"doc": k, "quote": "共同要求是只用标准库"} for k in "XY"]})
    item = {mid: i for i, mid in mp["items"].items()} | {n["mid"]: f"NEW-{i}" for i, n in enumerate(L["new"], 1)}
    item |= {mid: f"{mp['order'][0]}-E{i}" for i, mid in enumerate((r["mid"] for r in L["rows"] if r["mid"] not in item), 1)}
    body = {"seal": seal["hash"], "variants": [{"doc": at[role], "sign": "pass", "hard": [
        {"id": h, "verdict": "pass", "refs": [{"doc": at[role], "quote": "共同要求是只用标准库"}]} for h in HARD], "findings": [
            {"item": item[r["mid"]], "status": r[side]["status"], "implementation": r[side]["implementation"],
             "dest": r[side]["dest"] and {"doc": at[role], "quote": r[side]["dest"]["quote"]}, "verdict": "pass",
             "reason": "对照原文一致", "refs": []} for r in L["rows"]]} for role, side in fin.SIDE.items()],
        "omissions": [], "issues": [], "disagreement": None, "common": [{"doc": "X", "quote": "共同要求是只用标准库"}],
        "gain": {"why": f"{at['merged']}能查出漏项", "refs": [{"doc": at["merged"], "quote": "## 吸收"}]} if gain else None}
    if hook:
        hook(body, at)
    ctx = {"X": pair["X"]["text"], "Y": pair["Y"]["text"], "roles": {k: pair[k]["role"] for k in "XY"}, "common": COMMON,
           "docs": {k: TEXT[d] for k, d in mp["docs"].items()}, "items": {i: m for m, i in item.items()}, "hard": HARD,
           "receipt": seal["hash"], "ledger": L}
    return fin.check(L, seal, fin.validate("items", body, ctx), pair, family)


MERGE = merge_of(merge_body())
L = fin.ledger(COUNT, MERGE)


def issue(role, kind="regression", impact="material", item=None):
    """One issue against one text. An honest checker does not sign a text `pass` that its own material issue refuses."""
    def hook(body, at):
        body["issues"].append({"kind": kind, "doc": at[role], "item": item, "impact": impact, "why":
            f"{at[role]}的检验步骤前后矛盾", "refs": [{"doc": at[role], "quote": "共同要求是只用标准库"}], "fix": "统一检验步骤"})
        if impact == "material" and kind not in ("improvement", "attribution"):
            variant(body, at, role)["sign"] = "fail"
    return hook


def variant(body, at, role):
    return next(v for v in body["variants"] if v["doc"] == at[role])


def breach(role):
    def hook(body, at):
        variant(body, at, role)["hard"][0]["verdict"], variant(body, at, role)["sign"] = "fail", "fail"
        issue(role, "hard")(body, at)
    return hook


def both(choices=("merged", "merged"), hooks=(None, None), gains=(True, True), led=L, merge=MERGE):
    return [report(led, merge, f, c, h, gain=g) for f, c, h, g in zip(("openai", "google"), choices, hooks, gains)]


def chosen(checks, repairs=0, structural=None, led=L):
    return fin.select(led, checks, {"repairs": repairs, "structural": structural})


def codes(bad):
    return {x["code"] for x in bad.value.errors}


# ---- the ledger ----

def graft_row(body, n=0):
    return [r for r in body["rows"] if r["after"]["status"] == "采纳"][n]


def test_complete_merge_gives_one_row_per_item_with_its_source():
    rows = {r["mid"]: r for r in L["rows"]}
    assert set(rows) == set(MID.values())
    first = rows[MID[GRAFTS[0]]]
    assert (first["support"], first["before"]["status"], first["after"]["status"]) == (3, "否决", "采纳")
    assert [(o["doc"], o["quote"]) for o in first["origins"]] == [("d2", GRAFTS[0][1])]
    start, end = first["after"]["dest"]["start"], first["after"]["dest"]["end"]
    assert MERGE["text"][start:end] == f"复核时{GRAFTS[0][1]}"
    assert "+- 复核时遮正文时连章标题一并遮住，并留记录。\n" in L["diff"] and "No newline at end of file" in L["diff"]
    assert L["original"] == vote.digest(TEXT["d1"].encode()) and L["merge"] == vote.digest(MERGE["text"].encode())
    assert fin.ledger(json.loads(json.dumps(COUNT)), json.loads(json.dumps(MERGE))) == L


def spoil(path, value):
    def change(body):
        place = graft_row(body)
        for key in path[:-1]:
            place = place[key]
        place[path[-1]] = value
    return change


def trunk_row(body):
    return next(r for r in body["rows"] if r["before"]["status"] == "原有")


BROKEN = [
    ("row-missing", "/body/rows", lambda b: b["rows"].pop()),
    ("row-twice", "/body/rows/10", lambda b: b["rows"].append(copy.deepcopy(graft_row(b)))),
    ("dest-missing", "/after/dest", spoil(("after", "dest"), None)),
    ("implementation-missing", "/after/implementation", spoil(("after", "implementation"), None)),
    ("quote-missing", "/after/dest/quote", spoil(("after", "dest"), {"doc": "self", "quote": "这句没有写进正文"})),
    ("quote-ambiguous", "/after/dest/quote", spoil(("after", "dest"), {"doc": "self", "quote": "并留记录"})),
    ("already-there", "/after/dest", spoil(("after", "dest"), {"doc": "self", "quote": "本稿从d1的思路出发"})),
    ("loss-missing", "/before/why", spoil(("before", "why"), "不采用。")),
    ("before-adopted", "/before/status", lambda b: graft_row(b).update(before=dict(graft_row(b)["after"], dest={"doc": "winner", "quote": "正文完"}))),
    ("not-original", "/after/status", spoil(("after", "status"), "原有")),
    ("already-there", "/after/status", lambda b: trunk_row(b)["after"].update(status="采纳")),
    ("missing-missing", "/after/missing", lambda b: graft_row(b)["after"].update(status="待验", criterion="样例通过")),
    ("criterion-missing", "/after/criterion", lambda b: graft_row(b)["after"].update(status="待验", missing="真实附表")),
    ("priority-rejected", "/after", lambda b: graft_row(b).update(after={**NONE, "status": "否决", "why": "放进去会更长"})),
    ("rejected-present", "/after/implementation", lambda b: graft_row(b).update(
        after={**NONE, "status": "否决", "why": "重复", "test": "各跑一遍", "result": "相同", "implementation": "做法"})),
    ("unknown-field", "/after/score", spoil(("after", "score"), 5)),
]


@pytest.mark.parametrize("code,pointer,change", BROKEN, ids=[f"{c}-{i}" for i, (c, _, _) in enumerate(BROKEN)])
def test_merge_with_one_gap_is_refused_at_its_place(code, pointer, change):
    body = merge_body()
    fin.validate("merge", copy.deepcopy(body), CTX)     # the untouched twin passes
    change(body)
    with pytest.raises(Bad) as bad:
        fin.validate("merge", body, CTX)
    assert code in codes(bad)
    assert any(x["code"] == code and x["pointer"].startswith("/body/rows") and x["pointer"].endswith(pointer)
               for x in bad.value.errors), bad.value.errors


@pytest.mark.parametrize("reason", ["conflict", "evidence", "test"])
def test_a_supported_item_may_be_refused_with_conflict_counterexample_or_cost(reason):
    body = merge_body()
    row = graft_row(body)
    row["after"] = {**NONE, "status": "否决", "why": "与登记步骤抢同一遍阅读"}
    if reason == "conflict":
        body["conflicts"] = [{"items": [row["item"], "winner-1"], "step": "第二步", "input": "同一份附表", "tradeoff": "多读一遍",
                              "resolution": "保留登记", "evidence": []}]
    elif reason == "evidence":
        row["after"]["evidence"] = [{"doc": "question.md", "quote": "写明检验"}]
    else:
        row["after"].update(test="两种做法各跑一遍", result="多用一倍时间")
    assert fin.validate("merge", body, CTX)["rows"]


def test_all_gaps_are_reported_in_one_pass():
    body = merge_body()
    graft_row(body, 0)["after"]["dest"] = {"doc": "self", "quote": "没有这句"}
    graft_row(body, 1)["after"]["implementation"] = None
    body["rows"].pop(0)
    with pytest.raises(Bad) as bad:
        fin.validate("merge", body, CTX)
    assert {"quote-missing", "implementation-missing", "row-missing"} <= codes(bad)


def test_missing_rejected_row_cannot_turn_an_existing_failure_into_a_pass():
    body = merge_body([GRAFTS[1]])
    adopted = graft_row(body)
    assert CTX["items"][adopted["item"]]["support"] == 2
    adopted["after"]["result"] = "失败"
    missing = next(r for r in body["rows"] if r["after"]["status"] == "否决")
    body["rows"].remove(missing)
    with pytest.raises(Bad) as bad:
        fin.validate("merge", body, CTX)
    allowed = [e["pointer"] for e in bad.value.errors]
    assert allowed == ["/body/rows"]
    rows = [missing, *copy.deepcopy(body["rows"])]
    patch = {"target": vote.digest(body), "changes": [{"pointer": "/body/rows", "value": rows}]}
    assert fin.validate("merge", vote.apply_patch(body, patch, allowed), CTX)
    graft_row({"rows": rows})["after"]["result"] = "通过"
    with pytest.raises(Bad) as bad:
        vote.apply_patch(body, patch, allowed)
    assert codes(bad) == {"not-requested"}
    # The controller keeps the original submission and reuses the errors
    # as permissions for a retry. A refusal cannot grant a row edit.
    retry = [e["pointer"] for e in bad.value.errors]
    assert retry == allowed
    patch["changes"] = [{"pointer": f"/body/rows/{body['rows'].index(adopted)}/after/result", "value": "通过"}]
    with pytest.raises(Bad) as bad:
        vote.apply_patch(body, patch, retry)
    assert codes(bad) == {"not-requested"}
    patch["changes"] = [{"pointer": "/body/rows/-", "value": missing}]
    assert fin.validate("merge", vote.apply_patch(body, patch, retry), CTX)


@pytest.mark.parametrize("code,change", [
    ("row-missing", lambda c, m: m["rows"].pop(3)),
    ("dest-moved", lambda c, m: next(r for r in m["rows"] if r["after"]["status"] == "采纳")["after"]["dest"].update(start=1)),
    ("quote-missing", lambda c, m: m.update(text=m["text"].replace("一并遮住，并留记录", "一起遮，并留记录"))),
    ("winner", lambda c, m: m.update(family="openai")),
    ("winner", lambda c, m: m["original"].update(draft="d2")),
    ("count", lambda c, m: c["inventory"][4]["support"].pop()),
])
def test_ledger_checks_the_decoded_merge_again(code, change):
    count, merge = copy.deepcopy(COUNT), copy.deepcopy(MERGE)
    assert fin.ledger(count, merge) == L
    change(count, merge)
    with pytest.raises(Bad) as bad:
        fin.ledger(count, merge)
    assert code in codes(bad)


def with_new_item(**row):
    body = merge_body()
    body["text"] += "- 每次复核换一个人读。\n"
    body["new"] = [{"item": "N1", "action": "每次复核换一个人读", "refs": [], "assumption": "至少有两个人"}]
    body["rows"].append({"item": "N1", "before": {**NONE, "status": "否决", "why": "原稿没有", **row}, "after": {
        **NONE, "status": "采纳", "why": "避免自查", "dest": {"doc": "self", "quote": "每次复核换一个人读"}, "implementation": "换人"}})
    return body


def test_own_idea_of_the_merger_is_listed_apart_and_needs_a_row():
    led = fin.ledger(COUNT, merge_of(with_new_item()))
    assert [n["item"] for n in led["new"]] == ["N1"] and led["rows"][-1]["mid"] == led["new"][0]["mid"]
    with pytest.raises(Bad) as bad:
        fin.validate("merge", with_new_item(status="原有", implementation="换人", dest={"doc": "winner", "quote": "正文完"}), CTX)
    assert "before-adopted" in codes(bad)
    body = with_new_item()
    body["rows"].pop()
    with pytest.raises(Bad) as bad:
        fin.validate("merge", body, CTX)
    assert codes(bad) == {"row-missing"} and "每次复核换一个人读" in bad.value.errors[0]["detail"]


# ---- the sealed comparison and the item check ----

def test_seal_turns_the_local_choice_into_the_text_it_stood_for():
    for flip, local in ((False, "Y"), (True, "X")):
        pair = pair_of(L, MERGE, flip)
        refs = [{"doc": k, "quote": "共同要求是只用标准库"} for k in "XY"]
        seal = fin.compare_seal(pair, {"choice": local, "why": "更全", "changes": ["补了检验"], "refs": refs})
        assert (seal["choice"], seal["local_choice"], seal["pair"]) == ("merged", local, pair["hash"])
        with pytest.raises(Bad) as bad:      # evidence from both texts
            fin.compare_seal(pair, {"choice": local, "why": "更全", "changes": ["补了检验"], "refs": refs[:1]})
        assert bad.value.errors[0]["pointer"] == "/refs"
        pair["Y"]["text"] += "改"
        with pytest.raises(Bad):
            fin.compare_seal(pair, {"choice": local, "why": "更全", "changes": ["补了检验"], "refs": refs})


def found(body, at, role, n=0):
    return [f for f in variant(body, at, role)["findings"] if f["status"] == "采纳" or role == "original"][n]


WRONG_ITEMS = [
    ("hard-missing", lambda b, at: variant(b, at, "merged")["hard"].pop()),
    ("findings-missing", lambda b, at: variant(b, at, "original")["findings"].pop()),
    ("findings-twice", lambda b, at: variant(b, at, "merged")["findings"].append(found(b, at, "merged"))),
    ("variant-missing", lambda b, at: b["variants"].pop()),
    ("choice", lambda b, at: b.update(seal="0" * 64)),
    ("status", lambda b, at: found(b, at, "original").update(status="采纳", implementation="x", dest={"doc": at["original"], "quote": "正文完"})),
    ("list", lambda b, at: b.update(gain={"why": "更好", "refs": []})),
    ("gain", lambda b, at: b.update(gain={"why": "更好", "refs": [{"doc": "X", "quote": "共同要求是只用标准库"}]})),
    ("common", lambda b, at: b.update(common=[{"doc": at["merged"], "quote": "## 吸收"}])),
    ("sign-conflict", lambda b, at: (breach("merged")(b, at), variant(b, at, "merged").update(sign="pass"))),
    ("sign", lambda b, at: variant(b, at, "merged").update(sign="fail")),
    ("issue-missing", lambda b, at: (breach("merged")(b, at), b.update(issues=[]))),
    ("list", lambda b, at: found(b, at, "merged").update(verdict="fail")),
]


@pytest.mark.parametrize("code,change", WRONG_ITEMS, ids=[f"{c}-{i}" for i, (c, _) in enumerate(WRONG_ITEMS)])
def test_an_item_check_with_a_gap_is_refused(code, change):
    assert report(L, MERGE)["complete"] is True
    with pytest.raises(Bad) as bad:
        report(L, MERGE, hook=change)
    assert code in codes(bad)


def test_checker_and_ledger_are_compared_item_by_item_and_not_by_donor():
    """The v2 check compared sets of donors. Here both sides name the same two donors and still differ on four items."""
    moved, renamed, absent, longer = GRAFTS[0], GRAFTS[1], GRAFTS[2], GRAFTS[3]

    def hook(body, at):
        by = {f["item"]: f for f in variant(body, at, "merged")["findings"]}
        local = {mid: i for i, mid in CHECK_MAP["openai"]["items"].items()}
        by[local[MID[moved]]].update(dest={"doc": at["merged"], "quote": f"复核时{GRAFTS[5][1]}"}, verdict="unknown")
        by[local[MID[renamed]]].update(implementation="另一种做法")
        by[local[MID[absent]]].update(status="否决", implementation=None, dest=None, reason=f"{at['merged']}里找不到这一步")
        by[local[MID[longer]]].update(dest={"doc": at["merged"], "quote": f"- 复核时{longer[1]}，并留记录"})
        variant(body, at, "merged")["sign"] = "fail"      # it cannot find one adopted step
    clean, spoiled = report(L, MERGE), report(L, MERGE, hook=hook)
    assert clean["issues"] == []
    got = {x["mid"]: x for x in spoiled["issues"]}
    assert {m: x["impact"] for m, x in got.items()} == {
        MID[moved]: "material", MID[renamed]: "material", MID[absent]: "material", MID[longer]: "minor"}
    for key in (moved, renamed, absent, longer):
        line = next(r for r in L["rows"] if r["mid"] == MID[key])["after"]["dest"]["line"]
        assert key[1] in got[MID[key]]["why"] and f"第{line}行" in got[MID[key]]["why"]
        assert got[MID[key]]["variant"] == "merged" and got[MID[key]]["refs"][0]["line"] == line
    assert "整合稿里找不到这一步" in got[MID[absent]]["why"]
    assert chosen([spoiled, report(L, MERGE, "google")])["outcome"] == "repair"


def test_a_failed_record_becomes_an_issue_once():
    item = CHECK_MAP["openai"]["items"]
    key = next(i for i, mid in item.items() if mid == MID[GRAFTS[0]])

    def fail(body, at):
        f = next(f for f in variant(body, at, "merged")["findings"] if f["item"] == key)
        f.update(verdict="fail", reason="检验没有跑过", refs=[{"doc": at["merged"], "quote": f"复核时{GRAFTS[0][1]}"}])
        variant(body, at, "merged")["sign"] = "fail"
    one = report(L, MERGE, hook=fail)["issues"]
    # a failed record is a defect of the text, never a clerical attribution (acceptance M6a)
    assert [(x["kind"], x["mid"], x["impact"], x["clerical"]) for x in one] == [("error", MID[GRAFTS[0]], "material", False)]
    two = report(L, MERGE, hook=lambda b, at: (fail(b, at), issue("merged", "error", "material", key)(b, at)))["issues"]
    assert [(x["kind"], x["impact"]) for x in two] == [("error", "material")]


@pytest.mark.parametrize("key,critical,support", [(GRAFTS[1], False, 2), (GRAFTS[-1], True, 1), (GRAFTS[-1], False, 1)])
def test_minor_punctuation_issue_can_only_cover_a_minor_failed_finding(key, critical, support):
    body = merge_body()
    next(r for r in body["rows"] if MERGE_MAP["items"][r["item"]] == MID[key])["after"]["critical"] = critical
    merge = merge_of(body)
    led = fin.ledger(COUNT, merge)
    i = next(i for i, r in enumerate(led["rows"]) if r["mid"] == MID[key])
    assert led["rows"][i]["support"] == support

    def fail(b, at):
        f = finding_of(b, at, M, "openai", key)
        f.update(verdict="fail", reason="未落实检验", refs=[f["dest"]])
        issue(M, "error", "minor", f["item"])(b, at)
        b["issues"][-1].update(why="句末标点有误", fix="改成句号")

    if support < 2 and not critical:
        minor, = report(led, merge, hook=fail)["issues"]
        assert minor["impact"] == "minor" and minor["why"] == "句末标点有误"
        return
    with pytest.raises(Bad) as bad:
        report(led, merge, hook=fail)
    assert codes(bad) == {"sign-conflict"}
    assert {x["pointer"] for x in bad.value.errors} == {
        "/body/variants/1/sign", f"/body/variants/1/findings/{i}/verdict"}
    refuse = lambda b, at: (fail(b, at), variant(b, at, M).update(sign="fail"))
    checks = both(hooks=(refuse, None), led=led, merge=merge)
    blocker, = fin._blockers(checks[0], M)
    assert (blocker["impact"], blocker["mid"]) == ("material", MID[key])
    selection = chosen(checks, led=led)
    assert selection["outcome"] == "repair" and selection["repair"] == [blocker["id"]]
    assert not selection["cleared"]
    # Recreate the sealed report from before the fix. Its suppressed
    # failure cannot confer clearance on a resumed session.
    legacy = copy.deepcopy(checks[0])
    legacy["variants"][M]["sign"] = "pass"
    legacy["issues"].remove(blocker)
    legacy["hash"] = fin._hash(legacy)
    assert chosen([legacy, checks[1]], led=led)["outcome"] == "incomplete"


def test_free_text_reads_the_same_whichever_side_was_x():
    hook = lambda body, at: (issue("merged", impact="minor")(body, at), body.update(disagreement=f"{at['merged']}的XY图和X1仍有出入"))
    a, b = (report(L, MERGE, hook=hook, flip=f) for f in (False, True))
    texts = lambda r: [r["blind"]["why"], r["blind"]["changes"], r["gain"]["why"], r["disagreement"], [x["why"] for x in r["issues"]]]
    assert texts(a) == texts(b)
    assert a["disagreement"] == "整合稿的XY图和X1仍有出入" and a["blind"]["why"] == "按题卡比较，整合稿多了检验"


def test_stale_pair_or_foreign_seal_is_refused():
    other = fin.ledger(COUNT, merge_of(merge_body(GRAFTS[:7])))
    with pytest.raises(Bad) as bad:
        report(other, MERGE)
    assert "stale" in codes(bad)


# ---- the selection table ----

def decisive(role, how):
    """A decisive item or fact that nobody could settle."""
    def hook(body, at):
        v = variant(body, at, role)
        if how == "hard":
            v["hard"][0]["verdict"] = "unknown"
        elif how == "sign":
            v["sign"] = "unknown"
        else:
            next(f for f in v["findings"] if f["status"] == "原有")["verdict"] = "unknown"
    return hook


M, O, E = "merged", "original", "equal"
omit = lambda body, at: (body["omissions"].append({"action": "保留抽样复算", "loc": {"doc": "question.md", "quote": "写明检验"},
                                                   "impact": "material"}), variant(body, at, M).update(sign="fail"))
minor_omit = lambda body, at: (omit(body, at), body["omissions"][0].update(impact="minor"), variant(body, at, M).update(sign="pass"))
record = lambda body, at: next(f for f in variant(body, at, "original")["findings"] if f["status"] == "原有").update(implementation="另一种")
TABLE = [
    # choices, hooks, gains, repairs -> outcome, delivered roles. Neighbouring rows differ in one input.
    ("both prefer the merge", (M, M), (None, None), (False, False), 0, "merged", [M]),
    ("one evidenced gain, one equal", (M, E), (None, None), (True, False), 0, "merged", [M]),
    ("preference without evidence", (M, E), (None, None), (False, False), 0, "original", [O]),
    ("only the equal side reports a gain", (M, E), (None, None), (False, True), 0, "original", [O]),
    ("two equals", (E, E), (None, None), (True, True), 0, "original", [O]),
    ("original and equal", (O, E), (None, None), (True, True), 0, "original", [O]),
    ("two originals", (O, O), (None, None), (True, True), 0, "original", [O]),
    ("split preference", (O, M), (None, None), (True, True), 0, "branches", [O, M]),
    ("split preference, original breaks a constraint", (O, M), (None, breach(O)), (True, True), 0, "merged", [M]),
    ("regression before preference", (M, M), (issue(M), None), (True, True), 0, "repair", []),
    ("minor regression", (M, M), (issue(M, impact="minor"), None), (True, True), 0, "merged", [M]),
    ("improvement is no defect", (M, M), (issue(M, "improvement"), None), (True, True), 0, "merged", [M]),
    ("regression still disputed after a repair", (M, M), (issue(M), None), (True, True), 1, "branches", [O, M]),
    ("both reject the merge after a repair", (M, M), (issue(M), issue(M)), (True, True), 1, "original", [O]),
    ("both reject it and the original breaks a constraint", (M, M), (issue(M), lambda b, a: (issue(M)(b, a), breach(O)(b, a))),
     (True, True), 1, "unresolved", []),
    ("disputed merge, original breaks a constraint", (M, M), (issue(M), breach(O)), (True, True), 1, "unresolved", []),
    ("equal, equal, omission", (E, E), (omit, None), (True, True), 0, "repair", []),
    ("equal, equal, minor omission", (E, E), (minor_omit, None), (True, True), 0, "original", [O]),
    ("original preferred, merge breaks a constraint", (O, O), (breach(M), None), (True, True), 0, "repair", []),
    ("same after a repair", (O, O), (breach(M), None), (True, True), 1, "original", [O]),
    ("equal, equal, original breaks a constraint", (E, E), (breach(O), breach(O)), (True, True), 0, "merged", [M]),
    # a dispute about the record alone does not hold the text back; its credit waits (acceptance B9)
    ("record of the original disputed while it would go out", (E, E), (record, None), (True, True), 0, "original", [O]),
    ("record of the original disputed while the merge goes out", (M, M), (record, None), (True, True), 0, "merged", [M]),
    ("constraint undecided in the delivered text", (M, M), (decisive(M, "hard"), None), (True, True), 0, "conditional", [M]),
    ("constraint undecided in the other text", (M, M), (decisive(O, "hard"), None), (True, True), 0, "merged", [M]),
    ("signature withheld", (M, M), (None, decisive(M, "sign")), (True, True), 0, "conditional", [M]),
    ("undecided item that is not decisive", (M, M), (decisive(M, "item"), None), (True, True), 0, "merged", [M]),
    ("undecided original goes out only on conditions", (E, E), (decisive(O, "sign"), None), (True, True), 0, "conditional", [O]),
]


@pytest.mark.parametrize("name,choices,hooks,gains,repairs,outcome,roles", TABLE, ids=[t[0] for t in TABLE])
def test_selection_table(name, choices, hooks, gains, repairs, outcome, roles):
    sha = {"original": L["original"], "merged": L["merge"]}
    sel = chosen(both(choices, hooks, gains), repairs)
    assert (sel["outcome"], sel["versions"]) == (outcome, [sha[r] for r in roles]), sel["reasons"]
    assert sel["reasons"] and len(sel["checks"]) == 2
    assert bool(sel["repair"]) == (outcome == "repair")
    assert bool(sel["conditions"]) == (outcome in ("branches", "conditional", "unresolved"))
    # the order of the two reports changes nothing, and neither does which family wrote which report
    checks = both(choices, hooks, gains)
    assert chosen(checks[::-1], repairs) == sel
    other = chosen(both(choices[::-1], hooks[::-1], gains[::-1]), repairs)
    for key in ("outcome", "versions", "ledger", "reasons"):
        assert other[key] == sel[key]
    assert (sorted(other["conditions"]), len(other["repair"])) == (sorted(sel["conditions"]), len(sel["repair"]))


def test_a_pending_decisive_item_gives_a_conditional_result_only():
    for critical, outcome in ((True, "conditional"), (False, "merged")):
        body = merge_body()
        graft_row(body)["after"] = {**NONE, "status": "待验", "why": "只有一份样例", "missing": "真实附表", "criterion": "漏查不超过一处",
                                    "critical": critical, "evidence": [{"doc": "question.md", "quote": "写明检验"}]}
        merge = merge_of(body)
        led = fin.ledger(COUNT, merge)
        sel = chosen(both(led=led, merge=merge), led=led)
        assert sel["outcome"] == outcome
        if critical:
            assert "真实附表" in sel["conditions"][0] and "漏查不超过一处" in sel["conditions"][0]


def test_a_decisive_item_a_checker_cannot_judge_gives_a_conditional_result_only():
    for critical, outcome in ((True, "conditional"), (False, "merged")):
        body = merge_body()
        graft_row(body)["after"]["critical"] = critical
        merge = merge_of(body)
        led = fin.ledger(COUNT, merge)
        mid = next(r["mid"] for r in led["rows"] if r["after"]["status"] == "采纳" and r["after"]["critical"] or not critical)
        doubt = lambda b, at: next(f for f in variant(b, at, M)["findings"] if CHECK_MAP["openai"]["items"][f["item"]] == mid).update(
            verdict="unknown")
        assert chosen(both(hooks=(doubt, None), led=led, merge=merge), led=led)["outcome"] == outcome


def test_incomplete_before_everything_else():
    one, two = both(hooks=(breach(M), None))
    proof = {"constraint": "H1", "proof": "a" * 64, "reason": "复现步骤见附件"}
    assert chosen([one])["outcome"] == "incomplete" and chosen([])["versions"] == []
    assert chosen([one, one])["outcome"] == "incomplete"                        # one family twice is one check
    assert chosen([one, dict(two, complete=False)])["outcome"] == "incomplete"
    assert chosen([one], structural=proof)["outcome"] == "incomplete"
    sel = chosen([one, two], structural=proof)
    assert sel["outcome"] == "invalid" and "票选第一、不可验收" in sel["reasons"][0] and sel["versions"] == []
    with pytest.raises(Bad):
        chosen([one, two], structural={"constraint": "H1"})
    assert chosen([one, two])["outcome"] == "repair"


def test_omission_is_repaired_first_and_both_sign_the_new_version():
    """Acceptance 7: equal and equal do not hide an omission, and reports on the old version count for nothing."""
    first = both((E, E), (omit, None))
    sel = chosen(first)
    assert sel["outcome"] == "repair" and sel["repair"] == [first[0]["omissions"][0]["id"]]
    body = merge_body()
    body["text"] += "- 保留抽样复算。\n"
    merge = merge_of(body)
    led = fin.ledger(COUNT, merge)
    again = [report(led, merge, f, "equal") for f in ("openai", "google")]
    assert chosen(first, 1, led=led)["outcome"] == "incomplete"
    assert chosen(first + again[:1], 1, led=led)["outcome"] == "incomplete"
    assert chosen(first + again, 1, led=led)["outcome"] == "original"


def test_common_passages_need_both_checkers():
    assert [x["quote"] for x in chosen(both())["common"]] == ["共同要求是只用标准库"]
    only = both(hooks=(lambda b, at: b.update(common=[{"doc": "Y", "quote": "只用标准库"}]), lambda b, at: b.update(common=[])))
    assert chosen(only)["common"] == []


# ---- contributions and delivery ----

def bundle_of(checks, repairs=0, led=L, merge=MERGE, count=COUNT, ballots=BALLOTS, **more):
    sel = chosen(checks, repairs, led=led)
    projection = fin.project(sel, led)
    return {"session": "s", "question": COMMON["question.md"], "rubric": vote.RUBRIC, "hard": [{"id": h, "rule": "只用标准库"} for h in HARD],
            "selection": sel, "projection": projection, "count": count, "ledger": led, "checks": checks,
            "credit": fin.credit(projection, count, checks, ledger=led, prior_ledgers=more.get("priorLedgers", {})),
            "ballots": ballots,
            "drafts": {d: {"family": FAMILY[d], "version": VERSION[d], "text": TEXT[d]} for d in TEXT},
            "texts": {"original": TEXT["d1"], "merged": merge["text"]},
            "merge": {k: merge[k] for k in ("family", "original", "constraints", "new", "conflicts")},
            "usage": [{"category": "primary", "role": "author", "family": "openai", "requested": {"model": "gpt-x"}, "observed": None,
                       "wall_s": 90, "weighted": 1200000, "usd": None}], "limits": ["只有一题"], "repairs": repairs, **more}


def by_family(bundle):
    return {c["family"]: c for c in bundle["credit"]}


def test_credit_separates_author_nominator_finder_and_merger():
    c = by_family(bundle_of(both()))
    d2, d3 = [MID[g] for g in GRAFTS[:4]], [MID[g] for g in GRAFTS[4:]]
    trunk = [MID["d1", a] for a in ACTIONS["d1"]]
    assert (c["openai"]["originals"], c["google"]["originals"], c["anthropic"]["originals"]) == (d2, d3, trunk)
    assert c["anthropic"]["integrated"] == d2 + d3 and not c["openai"]["integrated"] and not c["google"]["integrated"]
    assert c["openai"]["nominated"] == d3[:3] and c["google"]["nominated"] == d2[:1]     # own measures and trials do not count
    assert c["openai"]["recognized"] == d2 and c["anthropic"]["recognized"] == []      # its own vote is none
    assert (len(c["anthropic"]["had"]), c["anthropic"]["adopted"], len(c["openai"]["adopted"])) == (2, [], 4)
    assert (c["anthropic"]["votes"], c["anthropic"]["external"]) == (2, 169)


def test_return_to_the_original_drops_every_graft_credit():
    """Acceptance 6: a clean fallback keeps the trunk's own measures and nothing that only the merged text had."""
    bundle = bundle_of(both((O, O)))
    assert [v["variant"] for v in bundle["projection"]["views"]] == ["original"]
    c = by_family(bundle)
    assert c["anthropic"]["originals"] == [MID["d1", a] for a in ACTIONS["d1"]] and c["anthropic"]["integrated"] == []
    assert all(not c[f][k] for f in ("openai", "google") for k in ("originals", "recognized", "retained", "adopted", "evidence"))
    files = fin.render(bundle)
    assert files["final-plan.md"] == TEXT["d1"].encode()
    summary = files["summary.md"].decode()
    assert "**采纳0项**" in summary and "**原有2项**" in summary and "可选改动8项" in summary
    assert fin.verify_delivery(bundle, files) is True
    claimed = dict(bundle, credit=fin.credit(fin.project(chosen(both()), L), COUNT, bundle["checks"]))
    with pytest.raises(Bad) as bad:
        fin.verify_delivery(claimed, files)
    assert codes(bad) == {"credit"}


def test_shared_mechanism_counts_once_and_keeps_both_sources():
    body = merge_body()
    for row in body["rows"]:
        if any(a in (row["after"]["dest"] or {"quote": ""})["quote"] for a in (GRAFTS[0][1], GRAFTS[5][1])):
            row["after"]["implementation"] = "Mask  test" if GRAFTS[0][1] in row["after"]["dest"]["quote"] else "mask test"
    merge = merge_of(body)
    led = fin.ledger(COUNT, merge)
    bundle = bundle_of(both(led=led, merge=merge), led=led, merge=merge)
    summary = fin.render(bundle)["summary.md"].decode()
    assert "**采纳7项**，对应8条" in summary
    line = next(x for x in summary.split("\n") if x.startswith("1. 方案") and "一并遮住" in x)
    assert GRAFTS[0][1] in line and GRAFTS[5][1] in line
    assert by_family(bundle)["openai"]["adopted"][0] == "Mask  test" and by_family(bundle)["google"]["adopted"][1] == "mask test"


def test_a_defect_is_credited_only_when_the_other_checker_found_it_too():
    alone, shared = both(hooks=(issue(M), None)), both(hooks=(issue(M), issue(M)))
    for checks, want in ((alone, 0), (shared, 1)):
        c = by_family(bundle_of(checks, repairs=1))
        assert [len(c[f]["verifiedErrors"]) for f in ("openai", "google", "anthropic")] == [want, want, 0]


def test_a_repaired_defect_still_counts_for_the_two_who_found_it():
    first = both(hooks=(issue(M), issue(M)))
    body = merge_body()
    body["text"] = body["text"].replace("## 吸收", "第一段改过。\n\n## 吸收")
    merge = merge_of(body)
    led = fin.ledger(COUNT, merge)
    bundle = bundle_of(first + both(led=led, merge=merge), 1, led=led, merge=merge)
    assert bundle["selection"]["outcome"] == "merged" and len(bundle["selection"]["checks"]) == 2
    assert [len(c["verifiedErrors"]) for c in bundle["credit"]] == [0, 1, 1]
    files = fin.render(bundle)
    assert fin.verify_delivery(bundle, files) is True
    assert "整合稿的检验步骤前后矛盾" in files["contributions.md"].decode() and "前后矛盾" not in files["checks.md"].decode()


def test_summary_lists_every_adopted_measure_under_its_count():
    bundle = bundle_of(both(), codes={k: d for mp in (MERGE_MAP, *CHECK_MAP.values()) for k, d in mp["docs"].items() if k != "winner"}
                       | {"A2": "d2", "B3": "d1", "C4": "d3", "D5": "d1", "E6": "d3", "F7": "d2", "J8": "d3", "L9": "d2", "N2": "d1"})
    files = fin.render(bundle)
    assert files["final-plan.md"] == MERGE["text"].encode() and fin.verify_delivery(bundle, files) is True
    summary = files["summary.md"].decode()
    assert "**采纳8项**" in summary and "**原有2项**" in summary
    assert all(summary.count(f"“{a}”（") == 1 for _, a in GRAFTS)
    assert "| 方案一 | 2 | 85.67 | 84.50 | 1 | 1 |" in summary and "3位评委" in summary and "2位评委" in summary
    pages = {n: raw.decode() for n, raw in files.items()}
    for name in pages.keys() - {"contributions.md", "record.json"}:
        assert not any(f in pages[name] for f in (*vote.FAMILIES, "gpt")), name
    assert all(f in pages["contributions.md"] for f in vote.FAMILIES) and "未核实" in pages["contributions.md"]
    assert "方案一的主架构最完整" in pages["scores.md"] and "方案二-1能防错" in pages["nominations.md"]     # reader codes are gone
    record = json.loads(files["record.json"])
    assert record["files"]["final-plan.md"] == L["merge"] and record["drafts"]["d3"]["name"] == "方案三"
    assert fin.render(json.loads(json.dumps(bundle))) == files


def test_measures_added_by_judges_keep_their_sources_their_names_and_their_count():
    """An unlisted passage two judges found, a combination one judge proposes, and an idea of the merger itself."""
    extra = ("d2", "从d2的思路出发", "先写思路再写步骤", ())
    combo = ("d3", ACTIONS["d3"][3], "退回时遮住章标题", (("d2", ACTIONS["d2"][0]),))
    ballots = [ballot("anthropic", {"d1": 88, "d2": 80, "d3": 70}, "d1", {}, [extra]),
               ballot("openai", {"d1": 90, "d2": 85, "d3": 71}, "d1", {}, [extra, combo]), BALLOTS[2]]
    count = count_of(ballots)
    extras = [r for r in count["inventory"] if not r["listed"]]
    assert [(r["action"], len(r["support"])) for r in extras] == [(extra[2], 2), (combo[2], 1)]
    merge = merge_of(with_new_item())
    for n, r in enumerate(extras):
        line = f"- 另外{r['action']}。\n"
        merge["text"] += line
        start = merge["text"].index(line[2:-2])
        merge["rows"].append({"mid": r["mid"], "before": {**NONE, "status": "否决", "why": "原稿没有"}, "after": {
            **NONE, "status": "采纳", "why": "K3和winner-1不冲突", "dest": {"doc": "self", "quote": line[2:-2], "start": start},
            "implementation": f"补{n}", "test": "跑两份样例", "result": "都通过"}})
    with pytest.raises(Bad) as bad:
        fin.ledger(count, dict(merge, rows=merge["rows"][:-1]))
    assert combo[2] in bad.value.errors[0]["detail"]
    led = fin.ledger(count, merge)
    assert [o["doc"] for o in next(r for r in led["rows"] if r["action"] == combo[2])["origins"]] == ["d2", "d3"]
    bundle = bundle_of(both(led=led, merge=merge), led=led, merge=merge, count=count, ballots=ballots, codes={"K3": "d3", "Q2": "d2"})
    files = fin.render(bundle)
    assert fin.verify_delivery(bundle, files) is True
    summary, page = files["summary.md"].decode(), files["merge-ledger.md"].decode()
    for name, action in (("方案二-补1", extra[2]), ("方案二-补2", combo[2]), ("新增-1", "每次复核换一个人读")):
        assert f"{name}“{action}”" in summary
    assert "方案三和方案一-1不冲突" in page and "方案三第10行“空格按路由退回”" in page
    c = by_family(bundle)
    new, both_mid = led["new"][0]["mid"], extras[1]["mid"]
    assert new in c["anthropic"]["originals"] and all(both_mid in c[f]["originals"] for f in ("openai", "google"))
    assert both_mid in c["openai"]["nominated"] and both_mid not in c["anthropic"]["nominated"]
    thin = copy.deepcopy(bundle)
    next(r for r in thin["count"]["inventory"] if r["mid"] == both_mid)["support"].append("google")
    with pytest.raises(Bad) as bad:
        fin.verify_delivery(thin, files)
    assert any(combo[2] in x["detail"] and "1 supporting" in x["detail"] for x in bad.value.errors)


def test_seven_of_eight_retained_measures_is_refused_by_name():
    """Acceptance 5 and the v2 regression: eight adopted in the text, seven in the summary."""
    bundle = bundle_of(both())
    files = fin.render(bundle)
    lost = "落点须交代决定性依据"
    lines = files["summary.md"].decode().split("\n")
    short = [x for x in lines if not (x[:1].isdigit() and lost in x)]
    assert len(short) == len(lines) - 1
    with pytest.raises(Bad) as bad:
        fin.verify_delivery(bundle, dict(files, **{"summary.md": "\n".join(short).encode()}))
    gone = [x["detail"] for x in bad.value.errors if x["code"] == "retained-missing"]
    assert len(gone) == 1 and lost in gone[0] and "方案二-2" in gone[0] and "采纳8项" in gone[0]
    recount = "\n".join(short).replace("**采纳8项**", "**采纳7项**").encode()       # a matching count does not save it
    with pytest.raises(Bad) as bad:
        fin.verify_delivery(bundle, dict(files, **{"summary.md": recount}))
    assert any(lost in x["detail"] for x in bad.value.errors)
    row = next(r for r in bundle["projection"]["views"][0]["rows"] if r["action"] == lost)
    thin = copy.deepcopy(bundle)                                                 # the record itself lost the measure
    thin["projection"]["views"][0]["rows"].remove(row)
    with pytest.raises(Bad) as bad:
        fin.verify_delivery(thin, fin.render(thin))
    assert any(x["code"] == "projection" and lost in x["detail"] for x in bad.value.errors)


@pytest.mark.parametrize("pointer,change", [
    ("/count/tally/rows/d2/full", lambda b: b["count"]["tally"]["rows"][1].update(full=250)),
    ("/count/inventory/", lambda b: b["count"]["inventory"][3].update(support=[])),
    ("/count/tally", lambda b: b["count"]["tally"].update(status="unanimous")),
    ("/body/rows/", lambda b: b["texts"].update(merged=b["texts"]["merged"].replace("复核时空格按路由退回", "空格不管"))),
    ("/ledger", lambda b: b["ledger"]["rows"][0].update(support=3)),
    ("/checks/0", lambda b: b["checks"][0].update(choice="equal")),
    ("/checks/0/checker", lambda b: b["checks"][0].update(checker="anthropic")),
    ("/0/rows/2/origins/0", lambda b: b["ledger"]["rows"][2]["origins"][0].update(start=0)),
    ("/selection", lambda b: b["selection"].update(outcome="original")),
    ("/selection", lambda b: b.update(repairs=0, checks=both(hooks=(issue(M), None)))),
])
def test_records_that_do_not_agree_are_refused(pointer, change):
    bundle = copy.deepcopy(bundle_of(both()))
    files = fin.render(bundle)
    assert fin.verify_delivery(bundle, files) is True
    change(bundle)
    with pytest.raises(Bad) as bad:
        fin.verify_delivery(bundle, files)
    assert any(x["pointer"].startswith(pointer) for x in bad.value.errors), bad.value.errors


def test_files_are_compared_byte_by_byte():
    bundle = bundle_of(both())
    files = fin.render(bundle)
    for name in files:
        with pytest.raises(Bad) as bad:
            fin.verify_delivery(bundle, dict(files, **{name: files[name] + b" "}))
        assert bad.value.errors[0]["pointer"] == f"/{name}"
    with pytest.raises(Bad):
        fin.verify_delivery(bundle, {k: v for k, v in files.items() if k != "checks.md"})
    with pytest.raises(Bad):
        fin.verify_delivery(bundle, dict(files, **{"extra.md": b""}))


@pytest.mark.parametrize("checks,repairs,names,said", [
    (lambda: both((O, M)), 0, {"final-plan-original.md", "final-plan-merged.md"}, "并列交付"),
    (lambda: both(hooks=(issue(M), breach(O))), 1, {"unaccepted-original.md", "unaccepted-merged.md"}, "没有可以验收的版本"),
    (lambda: both()[:1], 0, {"unaccepted-original.md", "unaccepted-merged.md"}, "复核未完成"),
    (lambda: both(hooks=(decisive(M, "hard"), None)), 0, {"unaccepted-merged.md", "unaccepted-original.md"}, "只给条件结论"),
])
def test_other_outcomes_carry_their_label_and_claim_nothing_unaccepted(checks, repairs, names, said):
    bundle = bundle_of(checks(), repairs)
    files = fin.render(bundle)
    assert {n for n in files if n.startswith(("final-plan", "unaccepted"))} == names
    assert said in files["summary.md"].decode() and fin.verify_delivery(bundle, files) is True
    if not any(n.startswith("final-plan") for n in names):
        assert all(not c["retained"] and not c["originals"] and not c["integrated"] for c in bundle["credit"])
        assert "**采纳" not in files["summary.md"].decode()


def test_conflicting_grafts_are_located_by_the_checker():
    """Acceptance 5: two grafts that exclude each other come back as a material issue with both places."""
    def hook(body, at):
        body["issues"].append({"kind": "conflict", "doc": at[M], "item": None, "impact": "material", "why": "两步不能同时做",
                               "refs": [{"doc": at[M], "quote": f"复核时{GRAFTS[n][1]}"} for n in (0, 7)], "fix": "按条件分开"})
        variant(body, at, M)["sign"] = "fail"
    checks = both(hooks=(hook, None))
    sel = chosen(checks)
    assert sel["outcome"] == "repair" and len(checks[0]["issues"][0]["refs"]) == 2
    assert all(r["doc"] == "merged" and r["line"] for r in checks[0]["issues"][0]["refs"])
    page = fin.render(bundle_of(checks, 1))["checks.md"].decode()
    assert "冲突" in page and GRAFTS[7][1] in page


# ---- acceptance fixes (AC-acceptance M5, M6, M7, B7, B9) ----

def local_item(family, key):
    return next(i for i, mid in CHECK_MAP[family]["items"].items() if mid == MID[key])


def finding_of(body, at, role, family, key):
    return next(f for f in variant(body, at, role)["findings"] if f["item"] == local_item(family, key))


def test_a_trial_item_is_adopted_only_with_a_test_and_its_result():
    """M5: one supporter plus one trial advice, adopted with 未检验 for both test and result."""
    trial = MID[GRAFTS[-1]]
    assert next(r for r in COUNT["inventory"] if r["mid"] == trial)["priority"] == "test"
    pick = lambda b: next(r for r in b["rows"] if MERGE_MAP["items"][r["item"]] == trial)
    body = merge_body()
    pick(body)["after"].update(test="未检验", result="未检验")
    with pytest.raises(Bad) as bad:
        fin.validate("merge", copy.deepcopy(body), CTX)
    assert codes(bad) == {"trial-untested"}
    assert {x["pointer"].rsplit("/", 2)[-1] for x in bad.value.errors} == {"test", "result"}
    for way in ({"test": "两份样例各跑一遍", "result": "都查出漏项"},
                {**NONE, "status": "待验", "why": "只有一份样例", "missing": "第二份样例", "criterion": "两份都查出漏项"},
                {**NONE, "status": "否决", "why": "第二份样例里它把正常行也标成漏项"}):
        twin = copy.deepcopy(body)
        pick(twin)["after"] = {**pick(twin)["after"], **way} if "status" not in way else way
        assert fin.validate("merge", twin, CTX)["rows"]
    prio = merge_body()                      # a priority item keeps its own rule
    graft_row(prio, 1)["after"].update(test="未检验", result="未检验")
    assert fin.validate("merge", prio, CTX)["rows"]
    merge = copy.deepcopy(MERGE)             # and the ledger checks the decoded merge again
    next(r for r in merge["rows"] if r["mid"] == trial)["after"].update(test="未检验", result="未检验")
    with pytest.raises(Bad) as bad:
        fin.ledger(COUNT, merge)
    assert codes(bad) == {"trial-untested"}


def test_a_failed_item_at_a_shorter_overlapping_place_stays_a_defect_of_that_text():
    """M6a: the checker fails an adopted item and quotes a shorter passage inside the recorded one."""
    def failed(key, sign="fail"):
        def hook(body, at):
            finding_of(body, at, M, "openai", key).update(
                dest={"doc": at[M], "quote": key[1]}, verdict="fail", reason="只写了做法，检验没有落实",
                refs=[{"doc": at[M], "quote": key[1]}])
            variant(body, at, M)["sign"] = sign
        return hook
    r = report(L, MERGE, hook=failed(GRAFTS[1]))
    x = next(x for x in r["issues"] if x["mid"] == MID[GRAFTS[1]])
    assert (x["kind"], x["impact"], x["clerical"]) == ("error", "material", False)
    assert chosen([r, report(L, MERGE, "google")])["outcome"] == "repair"
    with pytest.raises(Bad) as bad:          # signed `pass` beside it: the checker says which it meant
        report(L, MERGE, hook=failed(GRAFTS[1], "pass"))
    assert {x["pointer"].rsplit("/", 1)[-1] for x in bad.value.errors} == {"sign", "verdict"}
    # an item with one supporter weighs minor, unless the ledger marks it critical
    x = next(x for x in report(L, MERGE, hook=failed(GRAFTS[-1]))["issues"] if x["mid"] == MID[GRAFTS[-1]])
    assert (x["kind"], x["impact"]) == ("error", "minor")
    body = merge_body()
    next(r for r in body["rows"] if MERGE_MAP["items"][r["item"]] == MID[GRAFTS[-1]])["after"]["critical"] = True
    merge = merge_of(body)
    led = fin.ledger(COUNT, merge)
    x = next(x for x in report(led, merge, hook=failed(GRAFTS[-1]))["issues"] if x["mid"] == MID[GRAFTS[-1]])
    assert (x["kind"], x["impact"]) == ("error", "material")


def test_after_a_repair_an_uncleared_alternative_is_neither_delivered_nor_credited():
    """M6b: one checker signs the repaired merge `fail` with a material regression, the other passes it."""
    bundle = bundle_of(both(hooks=(issue(M), None)), repairs=1)
    sel = bundle["selection"]
    assert sel["outcome"] == "branches" and sel["conditions"] and sel["common"]
    assert sel["variants"] == [O, M] and sel["cleared"] == [O]
    assert [v["variant"] for v in bundle["projection"]["views"]] == [O]
    assert all(not c["integrated"] for c in bundle["credit"])
    assert not any(MID[g] in c["originals"] for c in bundle["credit"] for g in GRAFTS)
    files = fin.render(bundle)
    assert {n for n in files if n.startswith(("final-plan", "unaccepted"))} == {"final-plan.md", "unaccepted-merged.md"}
    assert files["final-plan.md"] == TEXT["d1"].encode() and "整合稿有一家复核不放行" in files["summary.md"].decode()
    assert json.loads(files["record.json"])["candidates"][M]["status"] == "uncleared"
    assert fin.verify_delivery(bundle, files) is True


def test_identical_texts_keep_their_own_records():
    """M6c: the merge changed no byte of the text, so both texts share one hash."""
    body = merge_body([])
    body["text"] = TEXT["d1"]
    merge = merge_of(body)
    led = fin.ledger(COUNT, merge)
    assert led["original"] == led["merge"]
    for choices, views, names in (((M, M), [M], {"final-plan.md", "unaccepted-original.md"}),
                                  ((O, M), [O, M], {"final-plan-original.md", "final-plan-merged.md"})):
        bundle = bundle_of(both(choices, gains=(False, False), led=led, merge=merge), led=led, merge=merge)
        got = bundle["projection"]["views"]
        assert [v["variant"] for v in got] == views
        for v in got:
            assert [r["why"] for r in v["rows"]] == [r[fin.SIDE[v["variant"]]]["why"] for r in led["rows"]]
        files = fin.render(bundle)
        assert {n for n in files if n.startswith(("final-plan", "unaccepted"))} == names
        assert fin.verify_delivery(bundle, files) is True


def test_a_record_dispute_on_the_same_passage_does_not_confirm_an_error():
    """M6d: an unrelated minor attribution on the same passage confirmed a material error."""
    place = f"复核时{GRAFTS[0][1]}"

    def error(body, at):
        body["issues"].append({"kind": "error", "doc": at[M], "item": None, "impact": "material", "why": "逗号规范化把数字改错",
                               "refs": [{"doc": at[M], "quote": place}], "fix": "改回原数字"})
        variant(body, at, M)["sign"] = "fail"

    def record_only(body, at):
        body["issues"].append({"kind": "attribution", "doc": at[M], "item": local_item("google", GRAFTS[0]), "impact": "minor",
                               "why": "遮表的归属记错", "refs": [{"doc": at[M], "quote": place}], "fix": "改正记录"})
    c = by_family(bundle_of(both(hooks=(error, record_only)), repairs=1))
    assert c["openai"]["verifiedErrors"] == [] and c["openai"]["confirmations"] == []
    checks = both(hooks=(error, error))
    c = by_family(bundle_of(checks, repairs=1))
    mine, theirs = (next(x["id"] for x in r["issues"] if x["kind"] == "error") for r in checks)
    assert c["openai"]["verifiedErrors"] == [mine] and c["openai"]["confirmations"] == [{"id": mine, "by": [theirs]}]
    assert c["google"]["confirmations"] == [{"id": theirs, "by": [mine]}]


CODES = {k: d for mp in (MERGE_MAP, *CHECK_MAP.values()) for k, d in mp["docs"].items() if k != "winner"} | {
    "A2": "d2", "B3": "d1", "C4": "d3", "D5": "d1", "E6": "d3", "F7": "d2", "J8": "d3", "L9": "d2", "N2": "d1"}


def test_the_exported_record_carries_no_private_code_and_indexes_sources():
    """M7: ballots paired each reader's codes with the decoded drafts and measures."""
    import re
    sources = [{"record": BALLOTS[1]["hash"], "role": "judge", "family": "openai", "sources": [
        {"id": "S1", "url": "https://u:pw@example.org/a/b?token=x#f", "date": "2026-12-01", "access": "opened",
         "finding": "D5-1的门槛写反了"},
        {"id": "S2", "url": "/Users/someone/work/compute-9.py", "date": "2026-12-02", "access": "measured", "finding": "复算一致"}]}]
    bundle = bundle_of(both((O, O)), codes=CODES, sources=sources)
    files = fin.render(bundle)
    assert fin.verify_delivery(bundle, files) is True
    raw = files["record.json"].decode()
    record = json.loads(raw)
    assert not [c for c in CODES if re.search(rf"(?<![A-Za-z0-9_]){c}(?![A-Za-z0-9_])", raw)]
    rows = [n for b in record["ballots"] for n in b["nominations"] + b["extras"]]
    assert rows and all("doc" not in n and "item" not in n and n["draft"] in TEXT and n["mid"] for n in rows)
    assert "方案一-1能防错" in raw and "方案一的主架构最完整" in raw
    cited = record["sources"][0]["sources"]
    assert [x["url"] for x in cited] == ["https://example.org/a/b", "compute-9.py"] and cited[0]["finding"] == "方案一-1的门槛写反了"
    got = record["candidates"]
    assert (got[O]["status"], got[M]["status"]) == ("delivered", "not-selected")
    assert files[got[O]["file"]] == TEXT["d1"].encode() and files[got[M]["file"]] == MERGE["text"].encode()
    for d in TEXT:
        name = record["drafts"][d]["file"]
        assert files[name] == TEXT[d].encode() and record["files"][name] == vote.digest(TEXT[d].encode())
    with pytest.raises(Bad) as bad:
        fin.verify_delivery(bundle, dict(files, **{"drafts/方案二.md": b"x"}))
    assert bad.value.errors[0]["pointer"] == "/drafts/方案二.md"


def test_a_conditional_result_still_shows_the_other_texts_decisive_defect():
    """B7: section 四 marked every blocker as shown whenever any condition existed."""
    hooks = (lambda b, at: (issue(M)(b, at), decisive(O, "sign")(b, at)), issue(M))
    bundle = bundle_of(both((E, E), hooks), repairs=1)
    assert bundle["selection"]["outcome"] == "conditional" and bundle["selection"]["cited"] == []
    files = fin.render(bundle)
    four = files["summary.md"].decode().split("## 四")[1].split("## 五")[0]
    assert "（重要，整合稿）：整合稿的检验步骤前后矛盾" in four
    branches = bundle_of(both((O, M)), repairs=0)
    assert branches["selection"]["cited"] == []
    assert fin.verify_delivery(bundle, files) is True


def test_a_pass_beside_a_material_finding_goes_back_for_those_fields_only():
    """B9a: the checker reconciles its own signature; the host does not reinterpret it."""
    regression = lambda b, at: b["issues"].append({"kind": "regression", "doc": at[M], "item": None, "impact": "material",
                                                   "why": "检验步骤前后矛盾", "refs": [{"doc": at[M], "quote": "## 吸收"}],
                                                   "fix": "统一检验步骤"})
    with pytest.raises(Bad) as bad:
        report(L, MERGE, hook=lambda b, at: (regression(b, at), omit(b, at), variant(b, at, M).update(sign="pass")))
    assert codes(bad) == {"sign-conflict"}
    assert {x["pointer"] for x in bad.value.errors} == {"/body/variants/1/sign", "/body/issues/0/impact",
                                                        "/body/omissions/0/impact"}
    assert report(L, MERGE, hook=lambda b, at: (regression(b, at), variant(b, at, M).update(sign="fail")))["complete"]
    minor = lambda b, at: (regression(b, at), b["issues"][0].update(impact="minor"))
    assert report(L, MERGE, hook=minor)["variants"][M]["sign"] == "pass"


def test_a_record_dispute_holds_back_credit_and_says_so_but_not_the_text():
    """B9b: plan clearance and ledger clearance are separate."""
    key = GRAFTS[2]
    rename = lambda b, at: finding_of(b, at, M, "openai", key).update(implementation="另一种做法")
    bundle = bundle_of(both(hooks=(rename, None)))
    sel = bundle["selection"]
    assert sel["outcome"] == "merged" and [(d["variant"], d["mid"]) for d in sel["disputed"]] == [(M, MID[key])]
    assert bundle["projection"]["views"][0]["disputed"] == [MID[key]]
    c = by_family(bundle)
    assert MID[key] not in c["openai"]["originals"] and len(c["anthropic"]["integrated"]) == 7
    files = fin.render(bundle)
    assert "取舍记录有争议1处" in files["summary.md"].decode() and "暂不记入" in files["contributions.md"].decode()
    assert fin.verify_delivery(bundle, files) is True
    # the same label on a measure the checker does not find blocks the text
    def absent(b, at):
        finding_of(b, at, M, "openai", key).update(status="否决", implementation=None, dest=None, reason="找不到这一步")
        issue(M, "attribution", "material", local_item("openai", key))(b, at)
        variant(b, at, M)["sign"] = "fail"
    checks = both(hooks=(absent, None))
    assert {(x["kind"], x["clerical"]) for x in checks[0]["issues"]} == {("attribution", False), ("error", False)}
    assert chosen(checks)["outcome"] == "repair"


def test_the_recount_never_lets_one_row_vote_for_a_listed_measure_and_a_combination():
    """Ruling M4 (seat FB): a combination in extras counts only as its own row."""
    bundle = bundle_of(both())
    files = fin.render(bundle)
    mixed = copy.deepcopy(bundle)
    row = next(n for b in mixed["ballots"] for n in b["nominations"] if n["mid"] and n["advice"] == KEEP)
    row["combination"] = [dict(row["loc"])]
    with pytest.raises(Bad) as bad:
        fin.verify_delivery(mixed, files)
    assert any(x["pointer"].startswith("/ballots/") and "combination" in x["detail"] for x in bad.value.errors)


def test_a_measure_two_families_want_kept_cannot_be_parked_as_pending_without_a_reason():
    body = merge_body()
    row = graft_row(body)          # a priority item (two supporters)
    row["after"] = {**NONE, "status": "待验", "why": "还要再看", "missing": "样例之外的短文", "criterion": "误报率低于一成"}
    with pytest.raises(Bad) as bad:
        fin.validate("merge", body, CTX)
    assert "priority-rejected" in codes(bad)
    row["after"]["evidence"] = [{"doc": "question.md", "quote": "写明检验"}]      # with a cited cost or conflict it may wait
    assert fin.validate("merge", body, CTX)["rows"]


# ---- judgment integrity regressions (AC2) ----

@pytest.mark.parametrize("side", ["before", "after"])
@pytest.mark.parametrize("field,value", [("test", "未检验"), ("result", "未检验"), ("test", "主稿已经这样做"),
                                         ("result", "主稿已经这样做"), ("test", "跑样例")])
def test_trial_retained_as_original_needs_evidence_on_each_side(side, field, value):
    body = merge_body()
    row = trunk_row(body)
    assert CTX["items"][row["item"]]["priority"] == "test"
    row[side][field] = value
    with pytest.raises(Bad) as bad:
        merge_of(body)
    assert [(x["pointer"], x["code"]) for x in bad.value.errors] == [
        (f"/body/rows/0/{side}/{field}", "trial-untested")]
    merge = copy.deepcopy(MERGE)
    merge["rows"][0][side][field] = value
    if side == "after":
        with pytest.raises(Bad) as bad:
            fin.ledger(COUNT, merge)
        assert codes(bad) == {"trial-untested"}
    else:
        led = fin.ledger(COUNT, merge)
        checks = both((O, O), led=led, merge=merge)
        bundle = bundle_of(checks, led=led, merge=merge)
        assert bundle["selection"]["outcome"] == "conditional"
        assert not bundle["selection"]["cleared"] and not bundle["projection"]["views"]
        assert not any(c["originals"] for c in bundle["credit"])
        assert fin.verify_delivery(bundle, fin.render(bundle))
        assert chosen(both(led=led, merge=merge), led=led)["cleared"] == [M]


def test_trial_only_no_support_is_rechecked_from_inventory_before_original_delivery():
    ballots = copy.deepcopy(BALLOTS)
    next(n for n in ballots[0]["nominations"] if n["mid"] == L["rows"][0]["mid"])["advice"] = TRY
    count = count_of(ballots)
    merge = copy.deepcopy(MERGE)
    merge["rows"][0]["before"].update(test="未检验", result="未检验")
    led = fin.ledger(count, merge)
    checks = both((O, E), led=led, merge=merge)
    bundle = bundle_of(checks, led=led, merge=merge, count=count, ballots=ballots)
    assert bundle["selection"]["cleared"] == [O]  # legacy context cannot infer trial-only nominations
    with pytest.raises(Bad) as bad:
        fin.verify_delivery(bundle, fin.render(bundle))
    assert "selection" in codes(bad)
    sel = fin.select(led, checks, {"repairs": 0, "structural": None,
                                   "trialMids": [r["mid"] for r in count["inventory"] if r["priority"] == "test"]})
    assert sel["outcome"] == "conditional" and sel["cleared"] == []
    bundle.update(selection=sel, projection=fin.project(sel, led))
    bundle["credit"] = fin.credit(bundle["projection"], count, checks)
    assert fin.verify_delivery(bundle, fin.render(bundle))


@pytest.mark.parametrize("status,field", [("待验", "criterion"), ("待验", "missing"), ("否决", "why")])
def test_no_placeholder_in_alternative_trial_dispositions(status, field):
    body = merge_body()
    row = next(r for r in body["rows"] if r["item"] == "winner-1")
    row["after"] = {**NONE, "status": status, "why": "误报率更高", "missing": "真实样本", "criterion": "无误报",
                    field: "主稿已经这样做"}
    with pytest.raises(Bad) as bad:
        merge_of(body)
    assert bad.value.errors[0]["pointer"] == f"/body/rows/0/after/{field}"


@pytest.mark.parametrize("key", [GRAFTS[-1], GRAFTS[0]])
@pytest.mark.parametrize("with_minor", [False, True])
def test_absence_outranks_verdict_support_and_unrelated_attribution(key, with_minor):
    def absent(b, at):
        f = finding_of(b, at, M, "openai", key)
        f.update(status="否决", verdict="fail", implementation=None, dest=None, reason="没有落实",
                 refs=[{"doc": at[M], "quote": "## 吸收"}])
        if with_minor:
            issue(M, "attribution", "minor", f["item"])(b, at)
    with pytest.raises(Bad) as bad:
        report(L, MERGE, hook=absent)
    i = next(i for i, r in enumerate(L["rows"]) if r["mid"] == MID[key])
    assert codes(bad) == {"sign-conflict"}
    assert {x["pointer"] for x in bad.value.errors} == {"/body/variants/1/sign"} | {
        f"/body/variants/1/findings/{i}/{k}" for k in ("status", "dest", "verdict")}
    fail = lambda b, at: (absent(b, at), variant(b, at, M).update(sign="fail"))
    checks = both(hooks=(fail, None))
    blocker, = fin._blockers(checks[0], M)
    assert (blocker["kind"], blocker["mid"], blocker["impact"], blocker["clerical"]) == ("error", MID[key], "material", False)
    assert chosen(checks)["repair"] == [blocker["id"]]
    bundle = bundle_of(checks, repairs=1)
    assert bundle["selection"]["cleared"] == [O]
    assert not any(c["integrated"] for c in bundle["credit"])
    assert fin.verify_delivery(bundle, fin.render(bundle))


@pytest.mark.parametrize("dest", [None, {"doc": "Y", "quote": "此句不在正文"}])
def test_bad_claimed_placement_implicates_sign_and_destination(dest):
    with pytest.raises(Bad) as bad:
        report(L, MERGE, hook=lambda b, at: finding_of(b, at, M, "openai", GRAFTS[-1]).update(dest=dest))
    assert {x["pointer"] for x in bad.value.errors if x["code"] == "sign-conflict"} == {
        "/body/variants/1/sign", "/body/variants/1/findings/9/dest"}


def test_hard_failure_implicates_precise_verdict_and_issue():
    with pytest.raises(Bad) as bad:
        report(L, MERGE, hook=lambda b, at: (breach(M)(b, at), variant(b, at, M).update(sign="pass")))
    assert codes(bad) == {"sign-conflict"}
    assert {x["pointer"] for x in bad.value.errors} == {
        "/body/variants/1/sign", "/body/variants/1/hard/0/verdict", "/body/issues/0/impact"}


@pytest.mark.parametrize("how", ["sign", "hard"])
def test_undecided_branch_only_projects_positive_clearances(how):
    for choices, outcome, cleared in (((M, M), "conditional", []), ((O, M), "branches", [O])):
        bundle = bundle_of(both(choices, hooks=(decisive(M, how), None)))
        s = bundle["selection"]
        assert (s["outcome"], s["cleared"], s["cited"]) == (outcome, cleared, [])
        assert [v["variant"] for v in bundle["projection"]["views"]] == cleared
        assert all(not c["integrated"] for c in bundle["credit"])
        files = fin.render(bundle)
        assert "unaccepted-merged.md" in files and ("final-plan.md" in files) == bool(cleared)
        assert json.loads(files["record.json"])["candidates"][M]["status"] == "uncleared"
        assert "整合稿通过两家复核" not in files["summary.md"].decode()
        assert fin.verify_delivery(bundle, files)
    # One outright refusal and no positive original clearance after repair.
    checks = both(hooks=(issue(M), decisive(O, how)))
    b = bundle_of(checks, repairs=1)
    assert b["selection"]["outcome"] == "conditional" and b["selection"]["cleared"] == []
    files = fin.render(b)
    assert "final-plan.md" not in files and "整合稿的检验步骤前后矛盾" in files["summary.md"].decode()
    assert "原胜稿通过两家复核" not in files["summary.md"].decode() and fin.verify_delivery(b, files)


def test_clearance_requires_named_side_coverage_and_complete_distinct_current_reports():
    for key in ("cleared", "variants"):
        s = chosen(both())
        del s[key]
        assert not fin.project(s, L)["views"]
    for mutate in (lambda c: c.update(pair=None), lambda c: c.update(comparison=None), lambda c: c.update(checker="unknown"),
                   lambda c: c["variants"][O]["findings"].pop(), lambda c: c["variants"][M]["hard"].pop(),
                   lambda c: c["variants"][M]["hard"].append(c["variants"][M]["hard"][0])):
        checks = both()
        mutate(checks[0])
        checks[0]["hash"] = fin._hash(checks[0])
        assert chosen(checks)["outcome"] == "incomplete"
    assert chosen(both((O, O), (issue(O), None)))["cleared"] == [M]
    assert chosen(both((M, M), (issue(O), None)))["cleared"] == [M]


def test_unknown_on_one_noncritical_item_or_both_name_disputes_withholds_every_credit():
    key = GRAFTS[-1]
    mid = MID[key]

    def hook(family, unknown):
        def change(body, at):
            f = finding_of(body, at, M, family, key)
            if unknown:
                f["verdict"] = "unknown"
            else:
                f["implementation"] = "共同错名"
            issue(M, "improvement", "material", f["item"])(body, at)
        return change
    for unknown in (False, True):
        checks = both(hooks=tuple(hook(f, unknown) for f in ("openai", "google")))
        bundle = bundle_of(checks)
        assert bundle["selection"]["cleared"] == [M]
        view, = bundle["projection"]["views"]
        assert view["disputed"] == [mid] and len(fin._kept(view, "采纳")) == 7
        for row in bundle["credit"]:
            assert all(mid not in row[k] for k in ("nominated", "integrated", "originals", "recognized"))
            assert all(key[1] not in x["quote"] for x in row["evidence"])
            assert row["verifiedErrors"] == row["verifiedImprovements"] == row["confirmations"] == []
        files = fin.render(bundle)
        summary = files["summary.md"].decode()
        assert "**采纳7项**，记录8条，争议或未核实1条，核实实现7项" in summary
        assert "**采纳8项**" not in summary and "暂不计入：方案三-4" in summary
        assert "采纳记录8条，争议或未核实1条，核实实现7项" in files["contributions.md"].decode()
        record = json.loads(files["record.json"])
        assert record["implementationCounts"][M]["byStatus"]["采纳"] == {"recorded": 8, "disputed": [mid], "certified": 7}
        assert not next(r for r in record["projection"]["views"][0]["rows"] if r["mid"] == mid)["certified"]
        assert fin.verify_delivery(bundle, files)
        forged = copy.deepcopy(bundle)
        forged["credit"][1]["verifiedErrors"].append(checks[0]["issues"][0]["id"])
        with pytest.raises(Bad) as bad:
            fin.verify_delivery(forged, fin.render(forged))
        assert codes(bad) == {"credit"}


def test_disputed_mechanism_group_withholds_related_rows_only_on_that_variant():
    body = merge_body()
    for r in body["rows"]:
        if MERGE_MAP["items"][r["item"]] in (MID[GRAFTS[0]], MID[GRAFTS[-1]]):
            r["after"]["implementation"] = "同一实现"
    merge = merge_of(body)
    led = fin.ledger(COUNT, merge)
    hook = lambda b, at: finding_of(b, at, M, "openai", GRAFTS[0]).update(implementation="独立实现")
    bundle = bundle_of(both((O, M), (hook, None), led=led, merge=merge), led=led, merge=merge)
    original, merged = bundle["projection"]["views"]
    assert not original["disputed"] and set(merged["disputed"]) == {MID[GRAFTS[0]], MID[GRAFTS[-1]]}
    assert len(fin._kept(merged, "采纳")) == 6 and fin.verify_delivery(bundle, fin.render(bundle))


def _shared_dispute(control=False):
    """AC3 Finding 8: the first and last graft share one implementation; both checkers rename the first and agree on a
    material error about the last graft's grouping. `control` adds an unrelated defect both checkers confirm."""
    body = merge_body()
    for r in body["rows"]:
        if MERGE_MAP["items"][r["item"]] in (MID[GRAFTS[0]], MID[GRAFTS[-1]]):
            r["after"]["implementation"] = "同一实现"
    merge = merge_of(body)
    led = fin.ledger(COUNT, merge)

    def hook(fam):
        def run(b, at):
            finding_of(b, at, M, fam, GRAFTS[0]).update(implementation="独立实现")
            issue(M, "error", "material", local_item(fam, GRAFTS[-1]))(b, at)
            b["issues"][-1]["why"] = "本项被错归到同一实现"
            if control:
                issue(M, "error", "material", local_item(fam, GRAFTS[1]))(b, at)
                b["issues"][-1].update(why="复核步骤漏掉第二行", refs=[{"doc": at[M], "quote": f"复核时{GRAFTS[1][1]}"}])
        return run
    checks = both(hooks=(hook("openai"), hook("google")), led=led, merge=merge)
    assert chosen(checks, led=led)["outcome"] == "repair"
    assert {MID[GRAFTS[0]], MID[GRAFTS[-1]]} <= {x["mid"] for x in fin._withheld(led, checks, M)}
    return led, merge, checks


def errors_of(bundle_or_credit):
    rows = bundle_or_credit["credit"] if isinstance(bundle_or_credit, dict) else bundle_or_credit
    return [len(c["verifiedErrors"]) for c in rows]


def test_a_disputed_grouping_earns_no_checker_credit_on_any_branch_or_version():
    led, merge, checks = _shared_dispute()
    fallback = bundle_of(checks, 1, led=led, merge=merge)              # repair budget used: the original goes out
    assert fallback["selection"]["outcome"] == O
    newer = bundle_of(checks + both(), 1)                              # a clean new merged ledger keeps the old reports
    assert newer["ledger"]["hash"] != led["hash"]
    for bundle in (fallback, newer):
        assert errors_of(bundle) == [0, 0, 0]
        assert all(not c["verifiedImprovements"] and not c["confirmations"] for c in bundle["credit"])
        assert fin.verify_delivery(bundle, fin.render(bundle)) is True
        stale = dict(bundle, credit=fin.credit(bundle["projection"], COUNT, bundle["checks"]))   # the legacy result
        assert errors_of(stale) != [0, 0, 0]
        with pytest.raises(Bad) as bad:
            fin.verify_delivery(stale, fin.render(stale))
        assert codes(bad) == {"credit"}
    # The prior ledger supplied: the grouping is expanded there instead of withheld wholesale.
    prior = {led["hash"]: (led, {})}
    assert errors_of(fin.credit(newer["projection"], COUNT, newer["checks"], ledger=L, prior_ledgers=prior)) == [0, 0, 0]


def test_an_unrelated_confirmed_defect_keeps_its_credit_beside_a_dispute():
    led, merge, checks = _shared_dispute(control=True)
    fallback = bundle_of(checks, 1, led=led, merge=merge)
    newer = bundle_of(checks + both(), 1)
    prior = {led["hash"]: (led, {})}
    for got in (fallback["credit"],
                fin.credit(newer["projection"], COUNT, newer["checks"], ledger=L, prior_ledgers=prior)):
        by = {c["family"]: c for c in got}
        assert errors_of(got) == [0, 1, 1]                             # anthropic, openai, google
        assert not by["anthropic"]["verifiedErrors"]
        for fam in ("openai", "google"):
            (only,) = by[fam]["verifiedErrors"]
            x = next(x for c in checks if c["checker"] == fam for x in c["issues"] if x["id"] == only)
            assert x["mid"] == MID[GRAFTS[1]]
    # Without the old ledger the historical grouping is uncertain: its credit is withheld conservatively.
    assert errors_of(newer) == [0, 0, 0]


@pytest.mark.parametrize("claim,other", [("逗号规范化把数字改错", "Markdown 表格遮罩丢行"),
                                         ("日期顺序写反", "同一行重复计数"), ("金额重复", "金额没有重复")])
def test_confirmation_needs_same_proposition_kind_reference_and_item(claim, other):
    def fault(family, text, kind="error", item=True, quote=None):
        def add(b, at):
            issue(M, kind, "material", local_item(family, GRAFTS[0]) if item else None)(b, at)
            b["issues"][-1].update(why=text, refs=[{"doc": at[M], "quote": quote or f"复核时{GRAFTS[0][1]}"}])
        return add
    one = report(L, MERGE, hook=fault("openai", claim))
    point = one["issues"][0]
    for control in (fault("google", other), fault("google", claim, kind="regression"),
                    fault("google", claim, item=False), fault("google", claim, quote=GRAFTS[0][1])):
        two = report(L, MERGE, "google", hook=control)
        assert fin._confirmed(one, point, [one, two]) == []
        assert not any(c["verifiedErrors"] for c in bundle_of([one, two], repairs=1)["credit"])
    two = report(L, MERGE, "google", hook=fault("google", claim))
    assert fin._confirmed(one, point, [one, two]) == [two["issues"][0]["id"]]
    for wrong in (dict(two, ledger="old"), dict(two, complete=False), dict(two, checker=one["checker"])):
        assert fin._confirmed(one, point, [one, wrong]) == []
    two["issues"][0]["refs"][0]["ambiguous"] = True
    assert fin._confirmed(one, point, [one, two]) == []


@pytest.mark.parametrize("kind,other,confirm", [
    ("improvement", "10% -> 1%", False), ("improvement", " 10%  ->  100% ", True),
    ("error", "10% -> 1%", True), ("regression", "10% -> 1%", True),
    ("conflict", "10% -> 1%", True), ("hard", "10% -> 1%", True), ("omission", "10% -> 1%", True)])
def test_only_improvements_need_matching_proposed_actions(kind, other, confirm):
    def propose(action):
        def hook(b, at):
            issue(M, kind)(b, at)
            b["issues"][0].update(why="校验开销需要调整", fix=f"{at[M]} 采样率 {action}")
        return hook
    checks = both(hooks=(propose("10% -> 100%"), propose(other)))
    bundle = bundle_of(checks, repairs=1)
    credit = by_family(bundle)
    field = "verifiedImprovements" if kind == "improvement" else "verifiedErrors"
    for c in checks:
        assert credit[c["checker"]][field] == ([c["issues"][0]["id"]] if confirm else [])
    assert fin.verify_delivery(bundle, fin.render(bundle))


def private_maps(bundle):
    judge = {"anthropic": (["d2", "d1", "d3"], ["A2", "B3", "C4"]),
             "openai": (["d1", "d3", "d2"], ["D5", "E6", "F7"]),
             "google": (["d3", "d2", "d1"], ["J8", "L9", "N2"])}
    return {"ballots": {b["hash"]: reader(b["family"], *judge[b["family"]]) for b in bundle["ballots"]},
            "reports": {c["hash"]: copy.deepcopy(CHECK_MAP[c["checker"]]) for c in bundle["checks"]},
            "merger": copy.deepcopy(MERGE_MAP), "sources": {}}


def test_literal_self_in_plan_and_ledger_and_exact_checker_echo_of_impl_x():
    body = merge_body()
    literal = "Run the self-check.\ndef f(self): return self.state"
    body["text"] += "\n" + literal + "\nThe word self is a Python convention."
    row = graft_row(body)
    row["after"].update(implementation="impl-X", why="self 对照 " + literal)
    mid = MERGE_MAP["items"][row["item"]]
    merge = merge_of(body)
    led = fin.ledger(COUNT, merge)
    checks = both(led=led, merge=merge)
    for c in checks:
        f = next(f for f in c["variants"][M]["findings"] if f["mid"] == mid)
        assert f["implementation"] == "impl-X" and not c["issues"]
    bundle = bundle_of(checks, led=led, merge=merge)
    bundle["readerMaps"] = private_maps(bundle)
    assert not bundle["selection"]["disputed"]
    files = fin.render(bundle)
    assert files["final-plan.md"] == body["text"].encode() and fin.verify_delivery(bundle, files)
    record = json.loads(files["record.json"])
    shown = next(r["after"] for r in record["ledger"]["rows"] if r["mid"] == mid)
    assert shown["why"] == "整合稿 对照 " + literal and shown["implementation"] == "impl-X"


@pytest.mark.parametrize("drop,legacy", [(True, False), (False, False), (False, True)])
def test_repair_on_identical_text_preserves_each_ledgers_novelty_order(drop, legacy):
    body = with_new_item()
    first = "NEW-1" if drop else "N1"
    second = "N3" if legacy else "N2"  # N2 is a judge code in the legacy global namespace
    body["new"][0]["item"] = body["rows"][-1]["item"] = first
    body["new"].append(dict(body["new"][0], item=second, action="复核交接"))
    body["rows"].append(dict(body["rows"][-1], item=second))
    old_merge = merge_of(body)
    prior = fin.ledger(COUNT, old_merge)

    def earlier(b, at):
        issue(M)(b, at)
        b["issues"][0].update(why="NEW-2 与 NEW-1 冲突")

    old = both(hooks=(earlier, earlier), led=prior, merge=old_merge)
    assert chosen(old, led=prior)["outcome"] == "repair"
    if drop:
        body["new"].pop(0)
        body["rows"].pop(-2)
    else:
        body["new"].reverse()
    merge = merge_of(body)
    led = fin.ledger(COUNT, merge)
    assert prior["merge"] == led["merge"] and prior["hash"] != led["hash"]
    assert prior["new"][1]["mid"] == led["new"][0]["mid"]
    current = both(led=led, merge=merge)
    b = bundle_of(current + old, 1, led=led, merge=merge, priorLedgers={prior["hash"]: (prior, MERGE_MAP)})
    if not legacy:
        maps = b["readerMaps"] = private_maps(b)
        for c in b["checks"]:
            entries = (led if c["ledger"] == led["hash"] else prior)["new"]
            maps["reports"][c["hash"]]["extras"] = {f"NEW-{i}": n["mid"] for i, n in enumerate(entries, 1)}
    files = fin.render(b)
    assert fin.verify_delivery(b, files)
    record = json.loads(files["record.json"])
    assert record["ledger"]["new"][0]["item"] == "新增-1"
    assert [c["issues"][0]["why"] for c in record["checks"][2:]] == ["旧稿新增-2 与 旧稿新增-1 冲突"] * 2
    if legacy:
        return
    maps["reports"][old[0]["hash"]]["extras"]["NEW-2"] = "unknown"
    with pytest.raises(Bad, match="unknown measure"):
        fin.render(b)
    maps["reports"][old[0]["hash"]]["extras"]["NEW-2"] = prior["new"][0]["mid"]
    with pytest.raises(Bad, match="wrong novelty order"):
        fin.render(b)


def test_public_names_follow_sorted_families_global_extra_order_and_separate_new_items():
    extra = [{"mid": "a", "listed": False, "draft": "d3"}, {"mid": "b", "listed": False, "draft": "d1"}]
    rows = COUNT["inventory"] + extra
    first = fin.public_names(dict(reversed(list(FAMILY.items()))), rows, [{"mid": "n"}])
    assert first["draft"] == {"d1": "方案一", "d2": "方案二", "d3": "方案三"}
    assert first["judge"] == {"anthropic": "评委一", "openai": "评委二", "google": "评委三"}
    assert [first["item"][x] for x in (MID[GRAFTS[-1]], "a", "b", "n")] == ["方案三-4", "方案三-补1", "方案一-补2", "新增-1"]
    assert fin.public_names([{"id": d, "family": f} for d, f in FAMILY.items()], [])["draft"] == first["draft"]


def test_private_maps_recode_each_origin_without_rewriting_seals_or_quotes(monkeypatch):
    # A2 is d2 for the first judge, d3 for the second checker, d1 for the first checker.
    monkeypatch.setitem(CHECK_MAP, "openai", reader("checker-1", ["d1", "d2", "d3"], ["A2", "K3", "T6"]))
    monkeypatch.setitem(CHECK_MAP, "google", reader("checker-2", ["d3", "d1", "d2"], ["A2", "H8", "P9"]))
    body = with_new_item()
    body["constraints"] = ["K3-1和winner-1不冲突"]
    body["new"][0].update(assumption="N1依赖K3-1", action="依据winner-1增加换人")
    body["rows"][-1]["after"].update(why="N1补足K3", test="对照K3-1", result="N1有效", implementation="换人-N1")
    body["conflicts"] = [{"items": ["N1", "K3-1"], "step": "检查N1", "input": "K3", "tradeoff": "K3-1",
                          "resolution": "保留N1", "evidence": [{"doc": "K3", "quote": GRAFTS[-1][1]}]}]
    merge = merge_of(body)
    led = fin.ledger(COUNT, merge)

    def crossed(b, at):
        b.update(disagreement="A2-1与NEW-1")
        b["issues"].append({"kind": "error", "doc": at[M], "item": None, "impact": "minor",
                            "why": "A2-1有误", "refs": [{"doc": "A2", "quote": "共同要求是只用标准库"}], "fix": "复查A2"})
    checks = both(hooks=(crossed, crossed), led=led, merge=merge)
    # The checker was shown NEW-1. The merger's N1 is a different local vocabulary.
    for c in checks:
        c["variants"][M]["findings"][-1]["implementation"] = "换人-NEW-1"
        c["hash"] = fin._hash(c)
    b = bundle_of(checks, led=led, merge=merge, codes={"A2": "d3"}, structural=None,
                  provenance={"job": "/private/unpublished"}, structuralProof="DO-NOT-PUBLISH")
    maps = b["readerMaps"] = private_maps(b)
    for mp in maps["reports"].values():
        mp["extras"] = {"NEW-1": led["new"][0]["mid"]}
    maps["sources"] = {"source-" + c["checker"]: maps["reports"][c["hash"]] for c in checks}
    b["sources"] = [{"record": "source-" + c["checker"], "role": "checker", "family": c["checker"], "sources": [
        {"id": "A2", "url": "/private/report.md?x=private", "finding": "A2-1需核实", "access": "opened", "date": "today"}]}
                    for c in checks]
    snapshot = copy.deepcopy(b)
    files = fin.render(b)
    assert fin.verify_delivery(b, files) and b == snapshot
    record = json.loads(files["record.json"])
    text = files["record.json"].decode()
    assert not any(x in text for x in ("readerMaps", "provenance", "structural", "DO-NOT-PUBLISH", "/private", "x=private"))
    assert record["count"]["tally"]["first"] == {"评委一": "方案一", "评委二": "方案一", "评委三": "方案三"}
    assert record["count"]["tally"]["leaders"] == ["方案一"]
    assert record["ballots"][0]["first"] == "方案一" and "方案二" in record["ballots"][0]["scores"]
    assert record["ballots"][0]["scores"]["方案二"]["strongest"] == "方案二步骤清楚"
    assert [x["sources"][0]["finding"] for x in record["sources"]] == ["方案一-1需核实", "方案三-1需核实"]
    assert [c["issues"][0]["refs"][0]["doc"] for c in record["checks"]] == ["方案一", "方案三"]
    assert all(x["sources"][0]["id"] == "A2" for x in record["sources"])
    assert record["ledger"]["new"][0]["assumption"] == "新增-1依赖方案三-1"
    assert record["ledger"]["rows"][-1]["after"]["test"] == "对照方案三-1"
    assert record["ledger"]["rows"][-1]["after"]["result"] == "新增-1有效"
    assert record["ledger"]["diff"] == led["diff"] and files["final-plan.md"] == merge["text"].encode()
    assert record["constraints"] == ["方案三-1和方案一-1不冲突"]
    assert "保留新增-1。证据：方案三第" in files["merge-ledger.md"].decode()
    assert all(f"{d}-1与新增-1" in files["checks.md"].decode() for d in ("方案一", "方案三"))
    assert all(x not in text for x in ("A2-1", "NEW-1", "换人-N1", "K3-1", "winner-1"))
    with pytest.raises(Bad):
        fin.verify_delivery(b, {**files, "record.json": files["record.json"].replace("方案一".encode(), b"A2", 1)})


def test_public_combination_action_uses_judge_map_in_ledger_projection_and_summary():
    extra = ("d3", ACTIONS["d3"][3], "用D5-1核查E6-4", (("d2", ACTIONS["d2"][0]),))
    ballots = [BALLOTS[0], ballot("openai", {"d1": 90, "d2": 85, "d3": 71}, "d1", {g: KEEP for g in GRAFTS[:-1]},
                                  [extra]), BALLOTS[2]]
    ballots[1]["extras"][0].update(test="检查E6-4", assumption="依赖D5-1")
    count = count_of(ballots)
    row = count["inventory"][-1]
    merge = copy.deepcopy(MERGE)
    merge["text"] += "\n补充核查组合。\n"
    merge["rows"].append({"mid": row["mid"], "before": {**NONE, "status": "否决", "why": "原稿遗漏交叉检查"},
                          "after": {**NONE, "status": "采纳", "why": "K3-1需要交叉核查", "implementation": "补充核查",
                                    "test": "用重复记录核对漏查", "result": "发现漏查",
                                    "dest": {"doc": "self", "quote": "补充核查组合"}}})
    led = fin.ledger(count, merge)
    b = bundle_of(both(led=led, merge=merge), led=led, merge=merge, count=count, ballots=ballots)
    b["readerMaps"] = private_maps(b)
    files = fin.render(b)
    assert fin.verify_delivery(b, files)
    for path in ("nominations.md", "record.json", "summary.md", "merge-ledger.md", "contributions.md"):
        assert "用方案一-1核查方案三-4" in files[path].decode()
        assert "D5-1" not in files[path].decode() and "E6-4" not in files[path].decode()
    assert "依赖方案一-1" in files["nominations.md"].decode()


@pytest.mark.parametrize("change", [
    lambda b, maps: maps["reports"].pop(b["checks"][0]["hash"]),
    lambda b, maps: maps["ballots"][b["ballots"][1]["hash"]]["docs"].update(D5="d3"),
    lambda b, maps: maps["merger"]["copies"].update(K3="not-sealed"),
    lambda b, maps: maps["merger"]["items"].update({"K3-1": MID[GRAFTS[-1]]}),
    lambda b, maps: b["texts"].update(merged="K3-1\n" + b["texts"]["merged"]),
])
def test_private_maps_fail_closed_for_wrong_writer_stale_map_or_plan_alias(change):
    b = bundle_of(both())
    b["readerMaps"] = private_maps(b)
    files = fin.render(b)
    assert fin.verify_delivery(b, files)
    change(b, b["readerMaps"])
    with pytest.raises(Bad) as bad:
        fin.verify_delivery(b, files)
    assert {"map", "recode"} & codes(bad)


def test_every_novelty_and_conflict_reference_survives_the_display_copy():
    # Synthetic reproduction of the archived shape. N2 is also a judge's
    # unrelated document code and must be decoded by origin.
    body = merge_body()
    for i in range(1, 10):
        name = f"N{i}"
        quote = f"增加第{i}类交叉检验"
        body["text"] += f"\n{quote}。\n"
        body["new"].append({"item": name, "action": f"{name}检验", "refs": [{"doc": "self", "quote": quote}],
                            "assumption": f"第{i}组假设依赖N9和M7-1"})
        body["rows"].append({"item": name, "before": {**NONE, "status": "否决", "why": "缺少输入"},
                             "after": {**NONE, "status": "采纳", "why": "交叉检验", "dest": {"doc": "self", "quote": quote},
                                       "implementation": f"impl-{name}"}})
    body["conflicts"] = [{"items": ["N1", "N9"], "step": "核对N9", "input": "N1", "tradeoff": "漏项",
                          "resolution": "增加N9", "evidence": [{"doc": "K3", "quote": ACTIONS["d3"][0]} for _ in range(26)]}]
    merge = merge_of(body)
    led = fin.ledger(COUNT, merge)
    b = bundle_of(both(led=led, merge=merge), led=led, merge=merge)
    b["readerMaps"] = private_maps(b)
    for mp in b["readerMaps"]["reports"].values():
        mp["extras"] = {f"NEW-{i}": n["mid"] for i, n in enumerate(led["new"], 1)}
    files = fin.render(b)
    assert fin.verify_delivery(b, files)
    page = files["merge-ledger.md"].decode()
    assert page.count("组假设依赖新增-9和方案二-1") == 9
    assert page.split("## 冲突")[1].split("## 原胜稿")[0].count("方案三第") == 26
    record = json.loads(files["record.json"])
    assert len(record["ledger"]["conflicts"][0]["evidence"]) == 26
    assert all(c["variants"][M]["findings"][-1]["implementation"] == "impl-新增-9" for c in record["checks"])
    assert vote.digest(files["final-plan.md"]) == led["merge"]


def test_cited_ids_are_linked_to_the_exact_decisive_conditions():
    b = bundle_of(both(hooks=(issue(M), breach(O))), repairs=1)
    files = fin.render(b)
    assert b["selection"]["outcome"] == "unresolved" and len(b["selection"]["cited"]) == 2
    for ident in b["selection"]["cited"]:
        assert f"checks.md#issue-{ident}" in files["summary.md"].decode()
        assert f'id="issue-{ident}"' in files["checks.md"].decode()
    assert fin.verify_delivery(b, files)


def test_no_structural_or_job_detail_reaches_the_public_copy():
    proof = {"constraint": "H1", "proof": "private proof", "reason": "private diagnostics"}
    checks = both()
    b = bundle_of(checks, structural=proof, provenance={"dependencies": "private dependencies"})
    b["usage"][0].update(job="private job", anomalies=["private diagnostics"])
    b["selection"] = chosen(checks, structural=proof)
    b["projection"] = fin.project(b["selection"], L)
    b["credit"] = fin.credit(b["projection"], COUNT, checks)
    b["limits"] = ["openai 家族自 checker-2 起改用备用模型（private diagnostics）"]
    files = fin.render(b)
    assert fin.verify_delivery(b, files)
    assert b"private" not in b"".join(files.values()) and b"openai" not in files["summary.md"]
    assert "票选第一、不可验收" in files["summary.md"].decode()


def test_same_missing_hard_constraint_in_both_reports_cannot_be_certified():
    checks = both()
    for c in checks:
        for v in c["variants"].values():
            v["hard"].pop()
        c["hash"] = fin._hash(c)
    b = bundle_of(checks)
    with pytest.raises(Bad) as bad:
        fin.render(b)
    assert codes(bad) == {"coverage"}
    with pytest.raises(Bad) as bad:
        fin.verify_delivery(b, {})
    assert codes(bad) == {"coverage"}
