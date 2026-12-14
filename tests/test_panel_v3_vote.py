"""panel_v3_vote: reading answers, checking ballots, anonymous maps, counting, invalidation. Pure calls, no engine."""
import ast
import json
import random
import sys
from copy import deepcopy
from itertools import permutations, product
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import panel_v3_vote as vote
from panel_v3_vote import Bad, FAMILIES, RUBRIC, canon, digest, parse, resolve_loc, validate

A, B, C = FAMILIES
IDS = ("d1", "d2", "d3")            # drafts of A, B, C
STEPS = ("先把每个数字登记成一行记录", "用 29.9 和 30.1 检查门槛附近的舍入", "遮住章标题再测一次导语")
COMMON = {"question.md": "只用标准库。不得自动改正文。", "evidence/table.csv": "年份,余额\n2025,165.1\n"}


def text_of(d):
    return f"# 方案\n\n本方案编号 {d}。\n\n" + "\n\n".join(f"{d} 第{i}步：{s}。" for i, s in enumerate(STEPS, 1)) + "\n"


def draft_body(d):
    return {"text": text_of(d), "basis": "样例", "conditions": "有附表", "failure": "表头改名", "measures": [
        {"action": f"{d}：{s}", "loc": {"doc": "self", "quote": f"第{i}步：{s}"}, "why": "防漏", "conditions": "总是",
         "risk": "慢一点"} for i, s in enumerate(STEPS, 1)]}


DRAFTS = [{"id": d, "version": digest(draft_body(d)), "family": f, "body": validate("draft", draft_body(d), {})}
          for d, f in zip(IDS, FAMILIES)]
CATALOG = vote.catalog(DRAFTS)
FREEZE = {"hash": "f" * 64, "epoch": 1, "drafts": {d["id"]: {"version": d["version"], "family": d["family"]} for d in DRAFTS}}


def mid(d, n):
    return [m["mid"] for m in CATALOG if m["draft"] == d][n - 1]


def a_map(slot="judge-1", order=IDS, labels=("K3", "M8", "R5"), basis=FREEZE["hash"]):
    docs = [{"id": d["id"], "text": d["body"]["text"], "mids": [m["mid"] for m in CATALOG if m["draft"] == d["id"]]}
            for d in DRAFTS]
    return vote.make_map({"slot": slot, "basis": basis, "stage": "review", "docs": docs}, list(order), list(labels))


def ctx_of(mp):
    quotes = {m["mid"]: m for m in CATALOG}
    return {"rubric": RUBRIC, "docs": {k: text_of(d) for k, d in mp["docs"].items()}, "common": COMMON,
            "items": {i: {"doc": i.rsplit("-", 1)[0], "action": quotes[m]["action"], "quote": quotes[m]["loc"]["quote"]}
                      for i, m in mp["items"].items()}}


def parts(total):
    out = []
    for rule in RUBRIC:
        out.append(min(total, rule["max"]))
        total -= out[-1]
    return out


def nomination(doc, quote, advice, item=None, action="做这一步", **more):
    return {"doc": doc, "item": item, "loc": {"doc": doc, "quote": quote}, "action": action, "advice": advice,
            "reason": "能防漏", "benefit": "少漏一类", "conditions": "有附表", "cost": "多一步", "insertion": "第二节",
            "test": "用样例跑一次", "combination": [], "assumption": None, **more}


def a_ballot(mp, totals, first, advice=None, extras=()):
    """Model-written body. totals {draft: total}; advice {(draft, n): advice}; a draft without any goes to `none`."""
    local = {d: k for k, d in mp["docs"].items()}
    advice = advice or {}
    body = {"scores": [], "first": local[first], "why": "主架构更完整", "nominations": [], "extras": [], "none": {}}
    for code, d in mp["docs"].items():
        body["scores"].append({"doc": code, "parts": parts(totals[d]), "total": totals[d], "strongest": "步骤清楚",
                               "defect": "没有给出反例", "refs": [{"doc": code, "quote": f"{d} 第1步"}]})
        if any(x == d for x, _ in advice):
            for n, s in enumerate(STEPS, 1):
                body["nominations"].append(nomination(code, f"第{n}步：{s}", advice.get((d, n), "无此建议"), f"{code}-{n}"))
        else:
            body["none"][code] = "没有超出别稿的做法"
    for d, quote, adv, more in extras:
        body["extras"].append(nomination(local[d], quote, adv, **more))
    return body


def cast(family, body, mp, status="active"):
    sealed = validate("ballot", body, ctx_of(mp))
    return vote.decode({"hash": digest([family, sealed]), "family": family, "basis": FREEZE["hash"],
                        "map_hash": digest(mp), "status": status, "body": sealed}, mp)


def ballots(scores, first, advice=None):
    """scores and first in family order, drafts as the family that wrote them."""
    advice = advice or {}
    return [cast(f, a_ballot(a_map(), dict(zip(IDS, row)), IDS[FAMILIES.index(w)], advice.get(f)), a_map())
            for f, row, w in zip(FAMILIES, scores, first)]


def bad(call, *args, **kw) -> dict:
    """{pointer: code} of the refusal."""
    with pytest.raises(Bad) as got:
        call(*args, **kw)
    assert got.value.errors and all(set(e) == {"code", "pointer", "detail"} and e["detail"] for e in got.value.errors)
    return {e["pointer"]: e["code"] for e in got.value.errors}


# ---- helpers ----

def test_module_is_pure():
    tree = ast.parse((SCRIPTS / "panel_v3_vote.py").read_text())
    names = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    names |= {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert names == {"hashlib", "json", "re", "unicodedata", "copy"}
    assert not any(isinstance(n, ast.Name) and n.id in ("open", "print", "input") for n in ast.walk(tree))


def test_canonical_bytes():
    assert canon({"b": 1, "a": "甲"}) == '{"a":"甲","b":1}'.encode()
    assert digest(b"x") == "2d711642b726b04401627ca9fbac32f5c8530fb1903cc4db02258717921a4881"
    assert digest({"a": 1, "b": 2}) == digest({"b": 2, "a": 1}) != digest('{"a":1,"b":2}')
    with pytest.raises(ValueError):
        canon(float("nan"))


def test_bad_takes_one_problem_or_many():
    one = Bad("code", "/a", "why")
    assert one.errors == [{"code": "code", "pointer": "/a", "detail": "why"}] and str(one) == "/a: why"
    assert Bad(one.errors * 2).errors == one.errors * 2 and isinstance(one, ValueError)


# ---- quotes ----

SOURCE = ("先登记**重点**内容\n再核对数字。\n\n**“门槛”**附近要 *单独* 处理，价格 a * b 与 2*3*4 不变。\n\n"
          "用 `x  *y* z` 计算，snake_case_name 保留。\n\n```\nfor i in x:\n    y = *i*\n```\n\n重复一句。又重复一句。\n")


@pytest.mark.parametrize("quote, mode, found", [
    ("登记**重点**内容", "exact", "登记**重点**内容"),
    ("登记重点内容 再核对", "loose", "登记**重点**内容\n再核对"),
    ("登记重点内容\n\n  再核对", "loose", "登记**重点**内容\n再核对"),
    ("**重点**内容 再核对", "loose", "**重点**内容\n再核对"),
    ("重点**内容 再核对", "loose", "重点**内容\n再核对"),        # cut off inside the bold words
    ("“门槛”附近要 单独 处理", "loose", "“门槛”**附近要 *单独* 处理"),
    ("价格 **a * b** 与", "loose", "价格 a * b 与"),            # the seat added bold itself
    ("a * b 与  2*3*4", "loose", "a * b 与 2*3*4"),
    ("x  *y* z", "exact", "x  *y* z"),
    ("y = *i*", "exact", "y = *i*"),
])
def test_quote_found(quote, mode, found):
    loc = resolve_loc({"doc": "self", "quote": quote}, {"self": SOURCE}, unique=True, pointer="/l")
    assert (loc["mode"], loc["quote"], loc["ambiguous"]) == (mode, found, False)
    assert SOURCE[loc["start"]:loc["end"]] == found
    assert loc["line"] == SOURCE[:loc["start"]].count("\n") + 1 and loc["end_line"] == loc["line"] + found.count("\n")
    assert loc.get("given") == (quote if mode == "loose" else None)


@pytest.mark.parametrize("quote", [
    "价格 a b 与", "2 3 4 不变", "234 不变",     # operators are content
    "x *y* z", "x  y z",                        # code keeps its spaces and stars
    "for i in x: y = *i*", "y = i",
    "snakecasename", "登记重点内容再核对", "没有这句", "**",
])
def test_quote_not_found(quote):
    assert bad(resolve_loc, {"doc": "self", "quote": quote.replace("**", "***")}, {"self": SOURCE}, unique=False,
               pointer="/body/refs/0") == {"/body/refs/0/quote": "quote-missing"}


@pytest.mark.parametrize("text, quote, starts", [
    ("重复一句。又重复一句。", "重复一句", (0, 6)),                         # exact
    ("**甲**乙 丙。\n\n甲*乙*\n丙。", "甲乙  丙", (2, 10)),                  # loose
])
def test_ambiguous_quote(text, quote, starts):
    loc = {"doc": "x", "quote": quote}
    got = resolve_loc(loc, {"x": text}, unique=False, pointer="/l")
    assert got["ambiguous"] and got["start"] == starts[0]
    assert bad(resolve_loc, loc, {"x": text}, unique=True, pointer="/l") == {"/l/quote": "quote-ambiguous"}
    only = text[:starts[1]]
    assert resolve_loc(loc, {"x": only}, unique=True, pointer="/l")["ambiguous"] is False


def test_inline_code_at_the_start_of_a_line_opens_no_fence():
    text = "```x``` 是代码。\n\n这里**加粗**了\n一段。"
    assert resolve_loc({"doc": "x", "quote": "加粗了 一段"}, {"x": text}, unique=True, pointer="/l")["mode"] == "loose"


def test_loose_match_entered_after_its_first_mark_counts_once():
    got = resolve_loc({"doc": "x", "quote": "***重点*** 内容"}, {"x": "看***重点***\n内容。"}, unique=True, pointer="/l")
    assert got["quote"] == "***重点***\n内容"


@pytest.mark.parametrize("loc, errors", [
    (None, {"/l": "type"}), ({"doc": "x"}, {"/l/quote": "missing"}), ({"doc": "y", "quote": "重"}, {"/l/doc": "choice"}),
    ({"doc": ["x"], "quote": " "}, {"/l/doc": "choice", "/l/quote": "type"}),
    ({"doc": "x", "quote": "重", "line": 3}, {"/l/line": "unknown-field"}),
])
def test_malformed_loc(loc, errors):
    assert bad(resolve_loc, loc, {"x": "重点"}, unique=True, pointer="/l") == errors


# ---- reading an answer ----

SPEC = {"kind": "ballot", "view": "v1"}
OBJECT = {"kind": "ballot", "view": "v1", "body": {"why": "写着 ``` 与 {}"}, "sources": [
    {"id": "S1", "url": "https://example.org", "date": "2026-12-11", "access": "opened", "finding": "有数"}]}
JSON = json.dumps(OBJECT, ensure_ascii=False, indent=1)


def test_parse_plain_object():
    got = parse(f"\n{JSON}\n".encode(), SPEC)
    assert got == {**OBJECT, "format_repair": None}


@pytest.mark.parametrize("raw, how", [
    (f"```json\n{JSON}\n```", "fence"), (f"~~~\r\n{JSON}\r\n~~~\n", "fence"), (f"以下是我的选票：\n{JSON}", "courtesy"),
    (f"Here is the JSON:\n\n{JSON}\nHope this helps!", "courtesy"), (f"好的。\n```json\n{JSON}\n```\n提交完毕。", "courtesy+fence"),
])
def test_wrapper_is_set_aside_and_recorded(raw, how):
    got = parse(raw.encode(), SPEC)
    assert got["body"] == OBJECT["body"] and got["format_repair"] == {"how": how, "raw_sha256": digest(raw.encode())}


@pytest.mark.parametrize("raw, code", [
    (f"{JSON}\n{JSON}", "wrapper"), (f"```json\n{JSON}\n```\n```json\n{JSON}\n```", "wrapper"),
    (f"{JSON}\n更正：总分应为 88。", "wrapper"), (f"我把分数改了，以下是选票：\n{JSON}", "wrapper"),
    (f"好的。\n以下是我的选票：\n{JSON}", "wrapper"),            # one courtesy line, not a chain
    (f"```\n```json\n{JSON}\n```\n```", "wrapper"), (f"[{JSON}]", "wrapper"), ("", "wrapper"),
    (JSON[:-2], "json"), (JSON.replace('"v1"', "NaN"), "json"), (JSON.replace('"v1"', "1e999"), "json"),
    (JSON.replace('"v1"', '"\\ud800"'), "json"), ("{\"a\":" * 100000, "json"),
    (JSON.replace('"view": "v1"', '"view": "v1", "view": "v1"'), "duplicate-key"),
])
def test_anything_else_is_refused(raw, code):
    assert bad(parse, raw.encode(), SPEC) == {"": code}


def test_nested_object_is_never_taken_for_the_answer():
    assert bad(parse, json.dumps({"answer": OBJECT}).encode(), SPEC) == {
        "/answer": "unknown-field", "/kind": "missing", "/view": "missing", "/body": "type", "/sources": "missing"}


def test_envelope_errors_come_together():
    wrong = {**OBJECT, "view": "v0", "note": 1, "sources": [
        {**OBJECT["sources"][0], "access": "read"}, {**OBJECT["sources"][0], "date": ""}, 7]}
    assert bad(parse, json.dumps(wrong).encode(), SPEC) == {
        "/view": "choice", "/note": "unknown-field", "/sources/0/access": "choice", "/sources/1/id": "duplicate-id",
        "/sources/1/date": "type", "/sources/2": "type"}
    assert bad(parse, b"\xff{}", SPEC) == {"": "encoding"}


DRAFT = {"kind": "draft", "view": "v1"}
TAIL = json.dumps({**DRAFT, "body": {"basis": "x"}, "sources": []})


@pytest.mark.parametrize("text", [
    "# 题\n\n正文  \n", "", "\n\n首尾空行\n\n", "a\r\nb\r\n", "tab\t和\u3000空格 \n```json\n{\"kind\": 1}\n```",
    "行内的 <<<P3-TEXT 与 P3-TEXT>>> 不是界线\n  P3-TEXT>>>\n"])
@pytest.mark.parametrize("nl", ["\n", "\r\n"])
def test_text_block_is_kept_byte_for_byte(text, nl):
    raw = f"<<<P3-TEXT{nl}{text}{nl}P3-TEXT>>>{nl}{TAIL}".encode()
    got = parse(raw, DRAFT)
    assert got["body"] == {"text": text, "basis": "x"} and got["format_repair"] is None
    assert got["body"]["text"].encode() in raw


def test_text_block_wrappers():
    inside = f"<<<P3-TEXT\n正文\nP3-TEXT>>>\n{TAIL}"
    assert parse(f"```\n{inside}\n```".encode(), DRAFT)["format_repair"]["how"] == "fence"
    assert parse(f"以下是方案：\n{inside}".encode(), DRAFT)["body"]["text"] == "正文"
    assert parse(inside.replace(TAIL, f"```json\n{TAIL}\n```").encode(), DRAFT)["format_repair"]["how"] == "fence"
    assert bad(parse, f"我先说明一下思路。\n{inside}".encode(), DRAFT) == {"": "wrapper"}


@pytest.mark.parametrize("raw", [
    f"<<<P3-TEXT\n正文\n{TAIL}",                                                     # no close
    f"正文\nP3-TEXT>>>\n{TAIL}", TAIL,                                               # no opening, no block
    f"<<<P3-TEXT\n正文\nP3-TEXT>>>\n又一段\nP3-TEXT>>>\n{TAIL}",                       # the text holds the closing line
    f"<<<P3-TEXT\n正文\n<<<P3-TEXT\nP3-TEXT>>>\n{TAIL}",
    f"P3-TEXT>>>\n正文\n<<<P3-TEXT\n{TAIL}", f"<<<P3-TEXT\n正文\nP3-TEXT>>> \n{TAIL}",
    f"<<<P3-TEXT\n正文\nP3-TEXT>>>\n" + json.dumps({**DRAFT, "body": {"text": "正文"}, "sources": []}),   # two texts
])
def test_text_block_refusals(raw):
    assert bad(parse, raw.encode(), DRAFT) == {"/body/text": "text-block"}


# ---- drafts ----

def test_draft_measures_resolve_in_their_own_text():
    got = validate("draft", draft_body("d1"), {"common": COMMON})
    for m, s in zip(got["measures"], STEPS):
        assert m["loc"]["doc"] == "self" and s in m["loc"]["quote"]
        assert got["text"][m["loc"]["start"]:m["loc"]["end"]] == m["loc"]["quote"]


def test_draft_problems_come_together():
    body = draft_body("d1")
    body["basis"], body["extra"] = " ", 1
    del body["failure"]
    body["measures"][0]["loc"]["quote"] = "步"
    body["measures"][1]["loc"]["doc"] = "question.md"
    body["measures"].append(deepcopy(body["measures"][2]))
    assert bad(validate, "draft", body, {"common": COMMON}) == {
        "/body/basis": "type", "/body/extra": "unknown-field", "/body/failure": "missing",
        "/body/measures/0/loc/quote": "quote-ambiguous", "/body/measures/1/loc/doc": "choice",
        "/body/measures/3": "duplicate-measure"}
    assert bad(validate, "draft", {**draft_body("d1"), "measures": []}, {}) == {"/body/measures": "type"}


# ---- ballots ----

TOTALS = {"d1": 91, "d2": 90, "d3": 75}


def good_ballot():
    return a_ballot(a_map(), TOTALS, "d1", {("d3", 1): "优先保留", ("d3", 2): "值得试验", ("d1", 3): "反对"},
                    [("d2", "本方案编号 d2", "优先保留", {})])


def test_valid_ballot():
    body = good_ballot()
    del body["extras"][0]["assumption"]        # an absent nullable field is null
    before = deepcopy(body)
    got = validate("ballot", body, ctx_of(a_map()))
    assert body == before and got["extras"][0]["assumption"] is None
    assert [r["total"] for r in got["scores"]] == [91, 90, 75] and got["first"] == "K3"
    assert got["none"] == {"M8": "没有超出别稿的做法"}         # no listed measure, and yet an extra from that text
    assert all(set(r["loc"]) >= {"start", "end", "line", "mode"} for r in got["nominations"] + got["extras"])


def edit(path, value):
    def change(body):
        place = body
        for key in path[:-1]:
            place = place[key]
        if value is KeyError:
            del place[path[-1]]
        else:
            place[path[-1]] = value
    return change


def both(*changes):
    return lambda body: [c(body) for c in changes]


N = "/body/nominations"


@pytest.mark.parametrize("change, errors", [
    (edit(("scores", 1, "total"), 78), {"/body/scores/1/total": "total"}),
    (edit(("scores", 1, "total"), 90.0), {"/body/scores/1/total": "total"}),
    (edit(("scores", 0, "total"), True), {"/body/scores/0/total": "total"}),
    (edit(("scores", 2, "parts"), [35, 25, 15, 0, True]), {"/body/scores/2/parts/4": "parts"}),
    (edit(("scores", 2, "parts"), [36, 24, 15, 0, 0]), {"/body/scores/2/parts/0": "parts"}),
    (edit(("scores", 2, "parts"), [35, 25, 20, 0, -5]), {"/body/scores/2/parts/4": "parts"}),
    (edit(("scores", 2, "parts"), [75]), {"/body/scores/2/parts": "parts"}),
    (edit(("scores", 2), KeyError), {"/body/scores/-": "doc-missing"}),
    (edit(("scores", 2, "doc"), "K3"), {"/body/scores/2": "doc-twice", "/body/scores/-": "doc-missing",
                                        "/body/scores/2/refs/0": None}),
    (edit(("scores", 2, "refs"), []), {"/body/scores/2/refs": "type"}),
    (edit(("scores", 2, "defect"), KeyError), {"/body/scores/2/defect": "missing"}),
    (edit(("first",), "M8"), {"/body/first": "first"}),
    (edit(("first",), KeyError), {"/body/first": "missing"}),
    (edit(("first",), "question.md"), {"/body/first": "choice"}),
    (edit(("winner",), "K3"), {"/body/winner": "unknown-field"}),
    (edit(("none",), []), {"/body/none": "type"}),
    (edit(("none", "K9"), "没有"), {"/body/none/K9": "choice"}),
    (edit(("none", "R5"), "没有"), {"/body/none/R5": "none"}),
    (edit(("nominations", 0), KeyError), {f"{N}/-": "item-missing"}),
    (edit(("nominations", 0, "item"), "K3-9"), {f"{N}/0/item": "choice", f"{N}/-": "item-missing"}),
    (edit(("nominations", 0, "item"), None), {f"{N}/0/item": "choice", f"{N}/-": "item-missing"}),
    (edit(("nominations", 0, "item"), "R5-1"), {f"{N}/0/item": "item", f"{N}/-": "item-missing", f"{N}/0": "contradiction",
                                                f"{N}/3": "contradiction"}),
    (edit(("nominations", 1, "advice"), "keep"), {f"{N}/1/advice": "choice"}),
    (edit(("nominations", 1, "loc", "doc"), "R5"), {f"{N}/1/loc/doc": "choice"}),
    (edit(("nominations", 1, "loc", "doc"), "question.md"), {f"{N}/1/loc/doc": "choice"}),
    (edit(("nominations", 1, "cost"), ""), {f"{N}/1/cost": "type"}),
    (edit(("extras", 0, "item"), "M8-1"), {"/body/extras/0/item": "item"}),
    (edit(("extras", 0, "advice"), "无此建议"), {"/body/extras/0/advice": "choice"}),
    (edit(("extras", 0, "loc", "quote"), "步"), {"/body/extras/0/loc/quote": "quote-ambiguous"}),
    (edit(("extras", 0, "combination"), [{"doc": "R5", "quote": "第1步"}]), {"/body/extras/0/assumption": "combination"}),
    (both(edit(("extras", 0, "combination"), [{"doc": "M8", "quote": "本方案编号 d2"}]), edit(("extras", 0, "assumption"), "相容")),
     {"/body/extras/0/combination": "combination"}),
])
def test_ballot_refusals(change, errors):
    body = good_ballot()
    del body["none"]["M8"]
    body["none"] = {}
    body["extras"][0]["advice"] = "优先保留"
    body["nominations"] += [nomination("M8", f"第{n}步：{s}", "无此建议", f"M8-{n}") for n, s in enumerate(STEPS, 1)]
    validate("ballot", body, ctx_of(a_map()))                 # the twin without the change passes
    change(body)
    got = bad(validate, "ballot", body, ctx_of(a_map()))
    # quotes of a row moved to another document fail as well; only their place matters here
    assert {p: c for p, c in got.items() if c != "quote-missing"} == {p: c for p, c in errors.items() if c}


def test_total_message_names_the_numbers():
    body = good_ballot()
    body["none"] = {}
    with pytest.raises(Bad) as got:
        body["scores"][1]["total"] = 78
        body["none"]["K3"] = "没有"
        validate("ballot", body, ctx_of(a_map()))
    details = {e["pointer"]: e["detail"] for e in got.value.errors}
    assert details["/body/scores/1/total"] == "parts add up to 90, total says 78"
    assert set(details) == {"/body/scores/1/total", "/body/none/K3", f"{N}/-"}      # all in one pass


def test_draft_without_any_row_needs_a_reason():
    body = a_ballot(a_map(), TOTALS, "d1", {("d3", 1): "优先保留"})
    del body["none"]["M8"]
    assert bad(validate, "ballot", body, ctx_of(a_map())) == {f"{N}/-": "item-missing", "/body/none/M8": "item-missing"}


def test_tied_totals_need_the_judges_own_choice():
    for first in ("d1", "d2"):
        body = a_ballot(a_map(), {"d1": 90, "d2": 90, "d3": 75}, first)
        assert validate("ballot", body, ctx_of(a_map()))["first"] == {"d1": "K3", "d2": "M8"}[first]
    assert bad(validate, "ballot", a_ballot(a_map(), {"d1": 90, "d2": 90, "d3": 75}, "d3"), ctx_of(a_map())) == {
        "/body/first": "first"}


def test_one_measure_gets_one_advice():
    body, ctx = good_ballot(), ctx_of(a_map())
    row = next(n for n in body["nominations"] if n["item"] == "R5-1")
    body["nominations"].append(deepcopy(row))
    validate("ballot", body, ctx)                              # said twice alike: harmless
    body["nominations"][-1]["advice"] = "反对"
    at = body["nominations"].index(row)
    assert bad(validate, "ballot", body, ctx) == {f"{N}/{at}": "contradiction",
                                                  f"{N}/{len(body['nominations']) - 1}": "contradiction"}
    # the same passage and action given once as a listed item and once as an extra is one measure too
    body = good_ballot()
    body["extras"] = [nomination("R5", f"第1步：{STEPS[0]}", "反对", action=f"d3：{STEPS[0]}")]
    assert bad(validate, "ballot", body, ctx) == {f"{N}/{at}": "contradiction", "/body/extras/0": "contradiction"}
    body["extras"][0]["action"] = "另一种做法"
    validate("ballot", body, ctx)


def test_common_documents_may_be_cited_but_never_scored():
    body, ctx = good_ballot(), ctx_of(a_map())
    body["scores"][0]["refs"].append({"doc": "question.md", "quote": "不得自动改正文"})
    body["extras"][0].update(combination=[{"doc": "evidence/table.csv", "quote": "2025,165.1"}], assumption="口径相同")
    got = vote.decode({"hash": "h", "family": A, "basis": FREEZE["hash"], "map_hash": digest(a_map()), "status": "active",
                       "body": validate("ballot", body, ctx)}, a_map())
    assert got["scores"]["d1"]["refs"][1]["doc"] == "question.md"
    assert got["extras"][0]["combination"][0]["doc"] == "evidence/table.csv" and got["extras"][0]["loc"]["doc"] == "d2"
    assert bad(validate, "ballot", body, {**ctx, "common": {}}).keys() == {
        "/body/scores/0/refs/1/doc", "/body/extras/0/combination/0/doc"}
    assert bad(validate, "ballot", body, {**ctx, "common": {"K3": "x"}}) == {"": "context"}


def test_listed_quote_is_placed_by_its_item():
    ctx, body = ctx_of(a_map()), good_ballot()
    ctx["docs"]["R5"] += "\n再次遮住章标题再测一次导语。\n"
    row = next(n for n in body["nominations"] if n["item"] == "R5-3")
    row["loc"]["quote"] = "遮住章标题"                           # twice in the text, once inside the measure
    got = validate("ballot", body, ctx)
    assert next(n for n in got["nominations"] if n["item"] == "R5-3")["loc"]["line"] == 9
    body["extras"].append(nomination("R5", "遮住章标题", "优先保留"))
    assert bad(validate, "ballot", body, ctx) == {"/body/extras/1/loc/quote": "quote-ambiguous"}


@pytest.mark.parametrize("field, text, ok", [
    ("why", "这份像 GPT 写的，所以更可靠", False), ("why", "本家方案更完整", False), ("why", "我的方案步骤最全", False),
    ("strongest", "文风接近 Claude", False), ("defect", "像〔名隐3〕的老毛病", False),
     ("defect", "谷歌一贯如此", False), ("reason", "这是自己写的方案", False),
    ("reason", "I wrote this one", False), ("why", "作者没有给出反例", True), ("strongest", "本方案步骤全", True),
    ("defect", "日本家电数据没有核对", True), ("reason", "资本家庭两栏混用", True), ("benefit", "GPT 类工具也能用", True),
])
def test_guessing_the_author(field, text, ok):
    body = good_ballot()
    place = {"why": body, "strongest": body["scores"][0], "defect": body["scores"][0]}.get(field, body["extras"][0])
    place[field] = text
    pointer = {"why": "/body", "reason": "/body/extras/0"}.get(field, "/body/scores/0") + "/" + field
    if ok:
        validate("ballot", body, ctx_of(a_map()))
    else:
        assert bad(validate, "ballot", body, ctx_of(a_map())) == {pointer: "author-guess"}


def test_vendor_names_in_the_material_are_subject_matter():
    body, ctx = good_ballot(), ctx_of(a_map())
    body["why"] = "把 Google 的资本开支算错的只有一份"
    assert bad(validate, "ballot", body, ctx) == {"/body/why": "author-guess"}
    ctx["docs"]["M8"] += "\nGoogle 资本开支按季核对。\n"
    validate("ballot", body, ctx)
    body["why"] = "行文像是 Google 的手笔"
    assert bad(validate, "ballot", body, ctx) == {"/body/why": "author-guess"}


def places(node, path=()):
    yield path
    for key, value in node.items() if isinstance(node, dict) else enumerate(node) if isinstance(node, list) else ():
        yield from places(value, path + (key,))


@pytest.mark.parametrize("kind, body, ctx", [
    ("ballot", good_ballot(), ctx_of(a_map())), ("draft", draft_body("d1"), {}),
    ("patch", {"target": "0" * 64, "changes": [{"pointer": "/body/first", "value": 1}]}, {})])
def test_any_json_in_any_place_is_answered_with_bad_or_accepted(kind, body, ctx):
    refused = 0
    for path in list(places(body)):
        for value in (None, True, 1.5, -1, "", "K3", [], {}, [[]], {"doc": {}}):
            changed = deepcopy(body)
            if path:
                edit(path, value)(changed)
            else:
                changed = value
            try:
                validate(kind, changed, ctx)
            except Bad:
                refused += 1
    assert refused > 20


def test_custom_rubric():
    rubric = [{"criterion": c, "max": 20} for c in "abcde"]
    body = a_ballot(a_map(), {"d1": 80, "d2": 60, "d3": 60}, "d1")
    assert set(bad(validate, "ballot", body, {**ctx_of(a_map()), "rubric": rubric})) >= {"/body/scores/0/parts/0"}
    for row in body["scores"]:
        row["parts"] = [row["total"] // 5] * 5
    validate("ballot", body, {**ctx_of(a_map()), "rubric": rubric})


# ---- corrections ----

def patch(body, *changes, target=None):
    return {"target": target or digest(body), "changes": [{"pointer": p, "value": v} for p, v in changes]}


def test_patch_changes_only_the_requested_place():
    body = good_ballot()
    body["scores"][1]["total"] = 78
    before = deepcopy(body)
    got = vote.apply_patch(body, patch(body, ("/body/scores/1/total", 90)), ["/body/scores/1/total"])
    assert body == before and got == good_ballot()
    validate("ballot", got, ctx_of(a_map()))


@pytest.mark.parametrize("pointer, value, code", [
    ("/body/scores/0/total", 91, "not-requested"), ("/body/scores/1", {}, "not-requested"), ("/body", {}, "not-requested"),
    ("/body/scores/1/total2", 90, "not-requested"), ("/body/scores/01/total", 90, "not-requested"),
    ("/scores/1/total", 90, "not-requested"), ("/body/scores/1/total/x", 90, "no-place"), ("/body/none/K3", None, "no-place"),
    ("/body/nominations/99", {}, "no-place"), ("/body/nominations/-", None, "no-place"), ("body/first", "K3", "type"),
    ("/body/a~2", 1, "type"),
])
def test_patch_refusals(pointer, value, code):
    body = good_ballot()
    allowed = ["/body/scores/1/total", "/body/none", "/body/nominations"]
    got = bad(vote.apply_patch, body, patch(body, (pointer, value)), allowed)
    assert got == {"/body/changes/0/pointer": code}


def test_patch_binding_and_overlap():
    body = good_ballot()
    assert bad(vote.apply_patch, body, patch(body, ("/body/first", "K3"), target="0" * 64), ["/body/first"]) == {
        "/body/target": "stale"}
    twice = patch(body, ("/body/none", {}), ("/body/none/M8", "x"))
    assert bad(vote.apply_patch, body, twice, ["/body/none"]) == {"/body/changes/1/pointer": "overlap"}
    assert bad(vote.apply_patch, body, patch(body), ["/body/first"]) == {"/body/changes": "type"}
    assert bad(vote.apply_patch, body, patch(body, ("/body", 3)), ["/body"]) == {"/body/changes": "type"}


def test_patch_appends_and_removes_by_the_places_of_the_old_answer():
    body = {"rows": ["a", "b", "c", "d"], "x/y": 1, "keep": 2}
    got = vote.apply_patch(body, patch(body, ("/body/rows/0", None), ("/body/rows/2", "C"), ("/body/rows/-", "e"),
                                       ("/body/rows/1", None), ("/body/rows/-", "f"), ("/body/x~1y", None),
                                       ("/body/new", 3)), ["/body/rows", "/body/x~1y", "/body/new"])
    assert got == {"rows": ["C", "d", "e", "f"], "keep": 2, "new": 3}


@pytest.mark.parametrize("field, key", [("hard", "id"), ("findings", "item")])
def test_missing_checker_entry_does_not_authorize_rewriting_other_verdicts(field, key):
    old = {key: "A", "verdict": "fail", "refs": [{"doc": "X", "quote": "evidence"}]}
    new = {key: "B", "verdict": "pass", "refs": []}
    body = {"variants": [{"doc": "X", field: [old]}]}
    path = "/body/variants/0/" + field
    for change in ((path, [new, old]), (path + "/-", new)):
        fixed = vote.apply_patch(body, patch(body, change), [path])
        assert {x[key]: x for x in fixed["variants"][0][field]} == {"A": old, "B": new}
    for change in ((path, [new, dict(old, verdict="pass")]), (path, [new]), (path + "/0/verdict", "pass"),
                   (path + "/0/refs/0/quote", "different"), (path + "/0", None)):
        assert "not-requested" in bad(vote.apply_patch, body, patch(body, change), [path]).values()
    # A separate, precise request can still be answered together with the missing entry.
    verdict = path + "/0/verdict"
    fixed = vote.apply_patch(body, patch(body, (verdict, "unknown"), (path + "/-", new)), [path, verdict])
    assert fixed["variants"][0][field] == [dict(old, verdict="unknown"), new]


def test_every_reported_place_can_be_corrected():
    """The pointers of a refusal are the allowed pointers of the correction, so they must be enough to clear it."""
    body, ctx = good_ballot(), ctx_of(a_map())
    body["none"]["R5"] = "没有"
    body["note"] = "多余"
    row = body["nominations"].pop(0)
    body["scores"].append(deepcopy(body["scores"][0]))
    body["extras"].append({**deepcopy(body["extras"][0]), "advice": "反对"})
    got = bad(validate, "ballot", body, ctx)
    fixed = vote.apply_patch(body, patch(body, ("/body/none/R5", None), ("/body/note", None), (f"{N}/-", row),
                                         ("/body/scores/3", None), ("/body/extras/1", None)), list(got))
    assert validate("ballot", fixed, ctx)


# ---- format corrections: changed_fields ----

BROKEN = '[{"id": "s1", "url": https://example.org/a, "date": "2026-12-01", "access": "opened", "finding": "x"}]'


def raw_of(kind, body, sources=BROKEN, view="v"):
    """A first answer that parse() refuses; by default only its trailing sources are broken."""
    body = dict(body)
    text = body.pop("text", None)
    head = "" if text is None else f"{vote.OPEN}\n{text}\n{vote.CLOSE}\n"
    return (head + '{"kind": "%s", "view": "%s", "body": %s, "sources": %s}'
            % (kind, view, json.dumps(body, ensure_ascii=False), sources)).encode()


def pointers(raw, kind, body):
    got = vote.changed_fields(raw, kind, body)
    assert got is not None and all(set(e) == {"code", "pointer", "detail"} and e["code"] == "changed" for e in got)
    return {e["pointer"] for e in got}


def test_a_format_correction_may_not_change_the_votes():
    """M4: only the trailing sources were broken; the resend replaced 60/65/60 by 70/55/55 and moved the first vote."""
    mp = a_map()
    first = a_ballot(mp, {"d1": 60, "d2": 65, "d3": 60}, "d2")
    raw = raw_of("ballot", first)
    with pytest.raises(Bad):
        parse(raw, {"kind": "ballot", "view": "v"})
    assert vote.changed_fields(raw, "ballot", deepcopy(first)) == []
    again = a_ballot(mp, {"d1": 70, "d2": 55, "d3": 55}, "d1")
    assert {"/body/first", "/body/scores/0/total", "/body/scores/1/total", "/body/scores/2/total",
            "/body/scores/0/parts/2"} <= pointers(raw, "ballot", again)
    prose = deepcopy(first)
    prose["why"], prose["scores"][0]["strongest"] = "换一种说法", "也换一种说法"
    assert pointers(raw, "ballot", prose) == {"/body/why", "/body/scores/0/strongest"}


def test_every_judgment_of_a_ballot_is_pinned_by_its_path():
    first = good_ballot()
    raw = raw_of("ballot", first)
    k = next(i for i, n in enumerate(first["nominations"]) if n["advice"] == "优先保留")
    cases = [(("nominations", k, "advice"), "反对"), (("nominations", k, "item"), "R5-2"),
             (("nominations", k, "loc", "quote"), "第2步"), (("extras", 0, "action"), "另一种做法"),
             (("extras", 0, "assumption"), "新的前提"), (("extras", 0, "doc"), "R5"), (("scores", 2, "refs", 0, "doc"), "K3"),
             (("none", "R5"), "没有")]
    for path, value in cases:
        changed = deepcopy(first)
        edit(path, value)(changed)
        assert pointers(raw, "ballot", changed) == {"/body/" + "/".join(map(str, path))}, path
    assert pointers(raw, "ballot", {**deepcopy(first), "none": {}}) == {"/body/none/M8"}
    fewer, more = deepcopy(first), deepcopy(first)
    fewer["nominations"].pop()
    more["extras"].append(deepcopy(more["extras"][0]))
    assert pointers(raw, "ballot", fewer) == {f"{N}/{len(first['nominations']) - 1}"}
    assert pointers(raw, "ballot", more) == {"/body/extras/1"}
    same = deepcopy(first)
    del same["extras"][0]["assumption"]                       # absent and null say the same
    assert vote.changed_fields(raw, "ballot", same) == []
    assert vote.changed_fields(raw_of("ballot", same), "ballot", first) == []


def test_common_slips_of_form_are_read_as_meant():
    first = good_ballot()
    first["why"], first["extras"][0]["action"] = '主架构"更"完整', '写明"编号"'
    first["scores"][0]["strongest"] = "步骤\n清楚"
    body = json.dumps({**first, "why": "WHY", "extras": [{**first["extras"][0], "action": "ACT"}]}, ensure_ascii=False)
    body = body.replace('"WHY"', '"主架构"更"完整"').replace('"ACT"', '"写明"编号""').replace("\\n", "\n")
    body = body.replace(', "first": ', '\n "first": ')[:-1] + ",}"      # a missing comma and a trailing comma
    raw = ('{"kind": "ballot", "view": "v", "body": %s, "sources": []}' % body).encode()
    with pytest.raises(Bad):
        parse(raw, {"kind": "ballot", "view": "v"})
    assert vote.changed_fields(raw, "ballot", first) == []
    assert pointers(raw, "ballot", {**first, "first": "M8"}) == {"/body/first"}


def test_a_first_answer_too_broken_to_tell_gives_none():
    first = good_ballot()
    raw = raw_of("ballot", first)
    cut = raw[:raw.index("nominations".encode()) + 300]           # cut off inside the nominations
    assert vote.changed_fields(cut, "ballot", first) is None
    assert pointers(cut, "ballot", {**first, "first": "M8"}) == {"/body/first"}   # what was read still binds
    at = raw.index(b'"total": 91') + len('"total": 9')
    assert vote.changed_fields(raw[:at], "ballot", first) is None   # a cut-off 9 is not taken for 91
    for broken in (b"I cannot answer this.", b'{"answer":{"body":{"scores":[]}}}', b""):
        assert vote.changed_fields(broken, "ballot", first) is None
    assert vote.changed_fields(raw + b"\n" + raw, "ballot", first) is None
    assert vote.changed_fields(b'{"kind":"ballot","body":[1,2]}', "ballot", first) is None
    other = raw_of("ballot", first, "[]", view="other")
    assert vote.changed_fields(other, "ballot", first) == []  # no issued view supplied
    assert vote.changed_fields(other, "ballot", first, view="v") is None
    assert vote.changed_fields(other, "items", first) is None


@pytest.mark.parametrize("slip", ["bom", "extra comma"])
def test_bom_or_extra_comma_still_pins_every_judgment(slip):
    """AC3 Finding 4: a leading UTF-8 BOM or one extra comma after "kind" lost the whole
    first ballot, so a resend that moved the first choice and the scores was sealed as a replacement."""
    mp = a_map()
    first = a_ballot(mp, {"d1": 60, "d2": 65, "d3": 60}, "d2")
    raw = raw_of("ballot", first, sources="[]")
    assert parse(raw, {"kind": "ballot", "view": "v"})           # the clean answer is valid
    if slip == "bom":
        raw = b"\xef\xbb\xbf" + raw
    else:
        assert raw.count(b'"kind": "ballot",') == 1
        raw = raw.replace(b'"kind": "ballot",', b'"kind": "ballot",,')
    with pytest.raises(Bad):
        parse(raw, {"kind": "ballot", "view": "v"})               # strict parse() is unchanged
    assert vote.changed_fields(raw, "ballot", deepcopy(first), sources=[], view="v") == []
    flipped = a_ballot(mp, {"d1": 50, "d2": 55, "d3": 50}, "d1")
    got = vote.changed_fields(raw, "ballot", flipped, sources=[], view="v")
    assert got and {"/body/first", "/body/scores/0/total", "/body/scores/1/total"} <= {e["pointer"] for e in got}
    assert all(e["code"] == "changed" for e in got)


def test_an_empty_delimiter_inside_a_list_is_never_renumbered():
    first = good_ballot()
    raw = raw_of("ballot", first, sources="[]")
    at = raw.index(b'"scores": [') + len(b'"scores": [')
    end = raw.index(b'}, {', at) + 1
    broken = raw[:end] + b"," + raw[end:]                         # [s0,, s1, ...] has no unique index for s1
    assert vote.changed_fields(broken, "ballot", first, sources=[], view="v") is None


@pytest.mark.parametrize("wrapper", [b"```json\n", b"~~~JSON\r\n", b""])
def test_dangling_fence_and_trailing_prose_keep_ballot_judgments(wrapper):
    old = {"first": "K3", "scores": [{"total": 91, "defect": "完全可行"}]}
    raw = wrapper + raw_of("ballot", old, "[]") + (b"" if wrapper else b"\nNote: all scores checked.")
    assert bad(parse, raw, {"kind": "ballot", "view": "v"}) == {"": "wrapper"}
    assert vote.changed_fields(raw, "ballot", old, view="v", sources=[]) == []
    new = {"first": "M8", "scores": [{"total": 70, "defect": "缺少样例"}]}
    assert pointers(raw, "ballot", new) == {"/body/first", "/body/scores/0/total", "/body/scores/0/defect"}
    assert pointers(raw, "ballot", dict(old, scores=[dict(old["scores"][0], defect="缺少样例")])) == {
        "/body/scores/0/defect"}


def test_ambiguous_envelope_requires_replacement_only_when_known_fields_match():
    old = {"first": "K3", "why": "first"}
    raw = raw_of("ballot", old, "[]")
    for broken in (raw.replace(b'"v"', b'"other"'), raw.replace(b'"ballot"', b'null'),
                   raw.replace(b'"view":', b'"view": "v", "view":'),
                   raw.replace(b'"why":', b'"first": "K3", "why":'), raw + b'\n{}',
                   b"```json\n" + raw + b"\nNote:\n" + raw):
        assert bad(parse, broken, {"kind": "ballot", "view": "v"})
        assert vote.changed_fields(broken, "ballot", old, sources=[], view="v") is None
        changed = vote.changed_fields(broken, "ballot", dict(old, why="changed"), sources=[], view="v")
        assert [x["pointer"] for x in changed] == ["/body/why"]


@pytest.mark.parametrize("kind", ["draft", "merge"])
def test_broken_text_markers_still_bind_recoverable_envelope(kind):
    body = {"text": "plan", "why": "same"}
    raw = raw_of(kind, body, "[]")
    for mark in (b"<<<P3-TEXT\n", b"P3-TEXT>>>\n"):
        for replacement in (b"", mark * 2):
            broken = raw.replace(mark, replacement)
            assert vote.changed_fields(broken, kind, body, view="v", sources=[]) is None
            assert pointers(broken, kind, dict(body, why="changed")) == {"/body/why"}


def test_omitted_sources_allow_only_the_empty_default_with_the_same_plan():
    body = draft_body("d1")
    raw = raw_of("draft", body, "[]").replace(b', "sources": []', b'')
    assert bad(parse, raw, {"kind": "draft", "view": "v"}) == {"/sources": "missing"}
    assert vote.changed_fields(raw, "draft", body, view="v", sources=[]) == []
    assert pointers(raw, "draft", dict(body, text="changed")) == {"/body/text"}
    added = vote.changed_fields(raw, "draft", body, view="v", sources=OBJECT["sources"])
    assert [x["pointer"] for x in added] == ["/sources"]


def test_a_cut_off_first_answer_never_invents_a_change():
    """Wherever the first answer stops, the unchanged body is never refused: [] or None, no false pointer."""
    first = good_ballot()
    raw = ('{"kind": "ballot", "view": "v", "body": %s, "sources": []}'
           % json.dumps(first, ensure_ascii=False, indent=2)).encode()
    got = {repr(vote.changed_fields(raw[:k], "ballot", first)) for k in range(0, len(raw) + 1, 3)}
    assert got == {"None", "[]"}


def test_drafts_merges_and_item_checks_are_pinned_too():
    first = draft_body("d1")
    raw = raw_of("draft", first)
    assert vote.changed_fields(raw, "draft", deepcopy(first)) == []
    moved = deepcopy(first)
    moved["measures"][1]["loc"]["quote"], moved["text"] = "第3步", first["text"] + "\n补一句。\n"
    assert pointers(raw, "draft", moved) == {"/body/measures/1/loc/quote", "/body/text"}
    twice = raw.replace(vote.CLOSE.encode(), f"{vote.OPEN}\n{vote.CLOSE}".encode())  # broken delimiter lines
    assert vote.changed_fields(twice, "draft", first) is None

    state = {"status": "原有", "why": "已有", "dest": {"doc": "winner", "quote": "第1步"}, "implementation": "登记",
             "test": "未检验", "result": "未检验", "evidence": [], "missing": None, "criterion": None, "critical": False}
    merge = {"text": "# 整合稿\n", "constraints": ["只用标准库"], "conflicts": [],
             "new": [{"item": "新-1", "action": "合并两步", "refs": [{"doc": "self", "quote": "整合稿"}], "assumption": "相容"}],
             "rows": [{"item": "K3-1", "before": state, "after": {**state, "dest": {"doc": "self", "quote": "整合稿"}}}]}
    raw = raw_of("merge", merge)
    assert vote.changed_fields(raw, "merge", deepcopy(merge)) == []
    for path, value in [(("rows", 0, "after", "status"), "否决"), (("rows", 0, "after", "critical"), True),
                        (("rows", 0, "after", "implementation"), None), (("new", 0, "item"), "新-2"),
                        (("rows", 0, "before", "dest"), None)]:
        changed = deepcopy(merge)
        edit(path, value)(changed)
        assert pointers(raw, "merge", changed) == {"/body/" + "/".join(map(str, path))}, path
    assert pointers(raw, "merge", {**merge, "constraints": ["别的话"]}) == {"/body/constraints/0"}

    check = {"seal": "s" * 64, "omissions": [], "gain": None, "disagreement": None, "common": [],
             "variants": [{"doc": "X", "sign": "pass", "hard": [{"id": "H1", "verdict": "pass", "refs": []}],
                           "findings": [{"item": "K3-1", "status": "原有", "implementation": "登记", "dest": None,
                                         "verdict": "pass", "reason": "有", "refs": []}]}],
             "issues": [{"kind": "error", "doc": "X", "item": None, "impact": "minor", "why": "笔误", "refs": [], "fix": "改"}]}
    raw = raw_of("items", check)
    assert vote.changed_fields(raw, "items", deepcopy(check)) == []
    for path, value in [(("variants", 0, "sign"), "fail"), (("variants", 0, "hard", 0, "verdict"), "unknown"),
                        (("issues", 0, "impact"), "material"), (("issues", 0, "kind"), "attribution"),
                        (("gain",), {"why": "更好", "refs": []}), (("seal",), "t" * 64)]:
        changed = deepcopy(check)
        edit(path, value)(changed)
        assert pointers(raw, "items", changed) == {"/body/" + "/".join(map(str, path))}, path
    assert pointers(raw, "items", {**deepcopy(check), "issues": []}) == {"/body/issues/0"}


# ---- catalog and maps ----

def test_catalog():
    assert [m["draft"] for m in CATALOG] == ["d1"] * 3 + ["d2"] * 3 + ["d3"] * 3 and len({m["mid"] for m in CATALOG}) == 9
    assert all(m["origin"] == FAMILIES[IDS.index(m["draft"])] for m in CATALOG)
    assert all(canon(vote.catalog(p)) == canon(CATALOG) for p in permutations(DRAFTS))
    m = CATALOG[0]
    assert m["mid"] == digest(["d1", DRAFTS[0]["version"], [m["loc"]["start"], m["loc"]["end"]], m["action"]])
    assert set(m["loc"]) == {"start", "end", "line", "end_line", "quote"}
    newer = vote.catalog([{**DRAFTS[0], "version": "0" * 64}, *DRAFTS[1:]])
    assert not {x["mid"] for x in newer if x["draft"] == "d1"} & {x["mid"] for x in CATALOG}
    assert bad(vote.catalog, [DRAFTS[0], DRAFTS[0]]) == {"/drafts": "draft-twice"}


def test_map():
    mp = a_map(order=("d3", "d1", "d2"))
    assert mp["docs"] == {"K3": "d3", "M8": "d1", "R5": "d2"} and mp["order"] == ["K3", "M8", "R5"]
    assert mp["items"]["K3-1"] == mid("d3", 1) and mp["items"]["R5-3"] == mid("d2", 3) and len(mp["items"]) == 9
    assert mp["copies"]["M8"] == digest(text_of("d1"))
    for order, labels, errors in ((("d1", "d2"), ("K3", "M8"), {"/permutation": "map"}),
                                  (("d1", "d1", "d2"), ("K3", "M8", "R5"), {"/permutation": "map"}),
                                  (IDS, ("K3", "K3", "R5"), {"/labels": "map"}), (IDS, ("K3", "K3-1", "R5"), {"/labels": "map"})):
        assert bad(a_map, order=order, labels=labels) == errors


def test_decode_refuses_another_map_or_freeze():
    mp, sealed = a_map(), validate("ballot", good_ballot(), ctx_of(a_map()))
    ballot = {"hash": "h", "family": A, "basis": FREEZE["hash"], "map_hash": digest(mp), "status": "active", "body": sealed}
    got = vote.decode(ballot, {**mp, "hash": digest(mp)})      # a map that carries its own hash is the same map
    assert got["first"] == "d1" and got["none"] == {"d2": "没有超出别稿的做法"} and got["scores"]["d3"]["total"] == 75
    keep = next(n for n in got["nominations"] if n["advice"] == "优先保留")
    assert (keep["mid"], keep["draft"], keep["loc"]["doc"], keep["item"]) == (mid("d3", 1), "d3", "d3", "R5-1")
    assert got["extras"][0]["mid"] is None and got["extras"][0]["draft"] == "d2"
    swapped = a_map(order=("d2", "d1", "d3"))
    assert bad(vote.decode, ballot, swapped) == {"/map_hash": "map"}
    assert bad(vote.decode, {**ballot, "basis": "0" * 64}, mp) == {"/basis": "basis"}
    assert bad(vote.decode, {**ballot, "family": "meta", "status": "open"}, mp) == {"/family": "family", "/status": "status"}
    fewer = {**mp, "docs": {k: v for k, v in mp["docs"].items() if k != "R5"}}
    assert "/body/scores" in bad(vote.decode, {**ballot, "map_hash": digest(fewer)}, fewer)


def test_recode():
    one = a_map(labels=("K3", "M8", "winner"))
    two = a_map(order=("d3", "d1", "d2"), labels=("T4", "M8", "winner"))      # M8 means another draft here
    text = "K3-2比M8好，M8-2与winner-3、M8-K3 并用；the winner of XK3, K35 and K3_a；K3‑1。"
    assert vote.recode(text, one, two) == ("M8-2比winner好，winner-2与T4-3、winner-M8 并用；the winner of XK3, K35 and K3_a；"
                                           "M8-1。")
    assert vote.recode(vote.recode("K3、M8-1", one, two), two, one) == "K3、M8-1"
    part = {**two, "docs": {"winner": "d3"}, "items": {"winner-1": mid("d3", 1)}}
    assert vote.recode("winner-1 可取", one, part) == "winner-1 可取"
    assert bad(vote.recode, "T4 不属于这张选票", one, two) == {"": "recode"}
    assert bad(vote.recode, "M8 可取，winner-2 不可取", one, part) == {"": "recode"}


# ---- counting ----

# ballot_examples.py of the task, A, B, C in family order
EXAMPLES = [
    ("unanimous", "A", [(93, 80, 70), (98, 82, 75), (80, 70, 61)], "AAA"),
    ("majority", "B", [(85, 95, 80), (88, 92, 83), (90, 93, 95)], "BBC"),
    ("majority", "A", [(91, 90, 75), (90, 89, 83), (55, 99, 95)], "AAB"),
    ("external", "B", [(99, 87, 85), (91, 98, 80), (90, 95, 97)], "ABC"),
    ("tie", "AB", [(95, 90, 80), (90, 95, 81), (86, 86, 94)], "ABC"),
    ("tie", "ABC", [(95, 85, 85), (85, 95, 85), (85, 85, 95)], "ABC"),
]
NAME = dict(zip("ABC", FAMILIES))


def reference(scores, first):
    """The published arithmetic, written apart from the module."""
    count = [first.count(x) for x in "ABC"]
    full = [sum(row[i] for row in scores) for i in range(3)]
    ext = [full[i] - scores[i][i] for i in range(3)]
    use = count if max(count) > 1 else ext
    lead = [IDS[i] for i in range(3) if use[i] == max(use)]
    return ({3: "unanimous", 2: "majority"}.get(max(count)) or ("external" if len(lead) == 1 else "tie"), lead, count, full, ext)


def counted(scores, first):
    return vote.tally(FREEZE, ballots(scores, [NAME[x] for x in first]))


@pytest.mark.parametrize("status, winners, scores, first", EXAMPLES)
def test_published_examples(status, winners, scores, first):
    got = counted(scores, first)
    want = reference(scores, first)
    assert (got["status"], got["leaders"]) == (status, [IDS["ABC".index(x)] for x in winners]) == want[:2]
    assert [[r[k] for r in got["rows"]] for k in ("votes", "full", "external")] == [list(x) for x in want[2:]]
    assert got["first"] == {NAME[j]: IDS["ABC".index(x)] for j, x in zip("ABC", first)}
    assert all(type(r[k]) is int for r in got["rows"] for k in ("votes", "full", "external", "rank", "external_rank"))


def test_case_1_first_votes_beat_both_averages():
    got = counted(*EXAMPLES[2][2:])
    assert got["status"] == "majority" and got["leaders"] == ["d1"] and got["dissent"] == ["d2", "d3"]
    rows = {r["draft"]: r for r in got["rows"]}
    assert (rows["d1"]["full"], rows["d2"]["full"], rows["d1"]["external"], rows["d2"]["external"]) == (236, 278, 145, 189)
    assert (rows["d1"]["rank"], rows["d2"]["rank"]) == (3, 1) and rows["d1"]["external_rank"] == 3
    assert counted([(93, 80, 70), (98, 82, 75), (80, 70, 61)], "AAA")["dissent"] == []


def test_case_2_ties_are_kept():
    assert counted(*EXAMPLES[5][2:])["leaders"] == ["d1", "d2", "d3"]
    got = counted(*EXAMPLES[4][2:])
    assert (got["status"], got["leaders"], got["dissent"]) == ("tie", ["d1", "d2"], [])


def test_rank_change_is_reported():
    got = counted([(99, 87, 85), (91, 98, 80), (90, 95, 97)], "ABC")      # both tables rank B, A, C
    assert [(r["rank"], r["external_rank"]) for r in got["rows"]] == [(1, 2), (1, 1), (3, 3)] and got["rank_changed"]
    assert counted(*EXAMPLES[0][2:])["rank_changed"] is False


@pytest.mark.parametrize("status, winners, scores, first", EXAMPLES)
def test_families_are_interchangeable(status, winners, scores, first):
    """Renaming the three families throughout moves the winner with the name and changes no number."""
    base = {r["draft"]: r for r in counted(scores, first)["rows"]}
    for order in permutations(range(3)):         # family i takes the seat of family order[i]
        rows = [tuple(scores[order[i]][order[j]] for j in range(3)) for i in range(3)]
        names = "".join("ABC"[order.index("ABC".index(first[order[i]]))] for i in range(3))
        got = counted(rows, names)
        assert got["status"] == status
        assert {IDS[order[IDS.index(d)]] for d in got["leaders"]} == {IDS["ABC".index(x)] for x in winners}
        for r in got["rows"]:
            was = base[IDS[order[IDS.index(r["draft"])]]]
            assert [r[k] for k in ("votes", "full", "external", "rank")] == [was[k] for k in ("votes", "full", "external", "rank")]


def test_all_27_first_choice_patterns():
    seen = set()
    for first in product("ABC", repeat=3):
        scores = [tuple(90 if x == w else 80 for x in "ABC") for w in first]
        got = counted(scores, "".join(first))
        assert (got["status"], got["leaders"]) == reference(scores, "".join(first))[:2]
        seen.add(got["status"])
        if len(set(first)) < 3:
            assert got["leaders"] == [IDS["ABC".index(max(first, key=first.count))]]
    assert seen == {"unanimous", "majority", "tie"}


def test_random_matrices_agree_with_the_published_arithmetic():
    rng, seen = random.Random(7), set()
    for _ in range(300):
        scores = [tuple(rng.randint(80, 90) for _ in range(3)) for _ in range(3)]
        first = "".join(rng.choice([x for i, x in enumerate("ABC") if row[i] == max(row)]) for row in scores)
        got = counted(scores, first)
        want = reference(scores, first)
        assert (got["status"], got["leaders"]) == want[:2] and [r["external"] for r in got["rows"]] == want[4]
        winner = min(r["external"] for r in got["rows"] if r["draft"] in got["leaders"])
        assert got["dissent"] == [r["draft"] for r in got["rows"]
                                  if r["draft"] not in got["leaders"] and r["external"] >= winner]
        seen.add(got["status"])
    assert seen == {"unanimous", "majority", "external", "tie"}


def test_case_3_no_count_without_three_valid_ballots():
    three = ballots(*[EXAMPLES[2][2], [A, A, B]])
    vote.tally(FREEZE, three)
    same = {"/ballots"}
    assert bad(vote.tally, FREEZE, three[:2]).keys() == same
    assert bad(vote.tally, FREEZE, [*three[:2], {**three[2], "status": "withdrawn"}]).keys() == same
    assert bad(vote.tally, FREEZE, [*three[:2], {**three[1], "hash": "x"}]).keys() == same
    assert bad(vote.tally, FREEZE, [*three, {**three[1], "hash": "x"}]).keys() == same
    assert bad(vote.tally, FREEZE, [{**b, "basis": "0" * 64} for b in three]).keys() == same
    assert bad(vote.tally, FREEZE, [{**three[0], "basis": "0" * 64}, *three[1:]]).keys() == same
    assert bad(vote.tally, FREEZE, [{**three[0], "first": "d2"}, *three[1:]]).keys() == same
    for key, value in (("total", 91.0), ("total", True), ("parts", [35, 25, 20, 11, False])):
        wrong = deepcopy(three)
        wrong[0]["scores"]["d1"][key] = value
        assert bad(vote.tally, FREEZE, wrong).keys() == same
    two = {**FREEZE, "drafts": {"d1": FREEZE["drafts"]["d1"], "d2": FREEZE["drafts"]["d2"]}}
    assert "/freeze/drafts" in bad(vote.tally, two, three)
    # a ballot already replaced stays in the history and is not counted
    old = {**three[2], "hash": "old", "status": "superseded", "first": "d3"}
    assert vote.tally(FREEZE, [old, *three]) == vote.tally(FREEZE, three)


def test_codes_display_order_and_ballot_order_change_nothing():
    advice = {A: {("d3", 1): "优先保留", ("d1", 2): "反对"}, B: {("d3", 1): "优先保留"}, C: {("d2", 3): "值得试验"}}
    extra = [("d2", "本方案编号 d2", "优先保留", {}), ("d1", "本方案编号 d1", "值得试验", {
        "combination": ["d3"], "assumption": "两步相容"})]
    scores = EXAMPLES[3][2]

    def course(maps, order):
        out = []
        for f, row, first, mp in zip(FAMILIES, scores, IDS, maps):
            local = {d: k for k, d in mp["docs"].items()}
            more = [(d, q, a, {**m, **({"combination": [{"doc": local["d3"], "quote": "第1步"}]} if m else {})})
                    for d, q, a, m in extra]
            out.append(cast(f, a_ballot(mp, dict(zip(IDS, row)), first, advice[f], more), mp))
        out = [out[i] for i in order]
        strip = [{k: v for k, v in b.items() if k != "hash"} for b in sorted(out, key=lambda b: b["family"])]
        for b in strip:
            b["nominations"] = [{k: v for k, v in n.items() if k not in ("doc", "item")} for n in b["nominations"]]
            b["extras"] = [{k: v for k, v in n.items() if k not in ("doc", "item")} for n in b["extras"]]
        return canon([strip, vote.tally(FREEZE, out), vote.nominations(CATALOG, out)])

    base = course([a_map()] * 3, (0, 1, 2))
    labels = list(permutations(("Z1", "winner", "B7")))
    for i, order in enumerate(permutations(IDS)):
        maps = [a_map(f"judge-{k}", order, labels[(i + k) % 6]) for k in range(3)]
        for seats in permutations(range(3)):
            assert course(maps, seats) == base


# ---- nominations ----

def inventory(advice, extras=None):
    out = []
    for f in FAMILIES:
        body = a_ballot(a_map(), {"d1": 90, "d2": 80, "d3": 60}, "d1", advice.get(f), (extras or {}).get(f, ()))
        out.append(cast(f, body, a_map()))
    return vote.nominations(CATALOG, out)


def test_case_4_support_is_counted_per_measure_and_family():
    keep = "优先保留"
    doubled = a_ballot(a_map(), {"d1": 90, "d2": 80, "d3": 60}, "d1", {("d3", 1): keep, ("d3", 2): keep})
    doubled["nominations"] += [n for n in deepcopy(doubled["nominations"]) if n["item"] == "R5-2"]
    votes = [cast(A, doubled, a_map()),
             cast(B, a_ballot(a_map(), {"d1": 90, "d2": 80, "d3": 60}, "d1", {("d3", 1): keep}), a_map()),
             cast(C, a_ballot(a_map(), {"d1": 90, "d2": 80, "d3": 60}, "d1"), a_map())]
    assert vote.tally(FREEZE, votes)["leaders"] == ["d1"]                  # d3 is last, its measures count all the same
    got = {r["mid"]: r for r in vote.nominations(CATALOG, votes)}
    assert (got[mid("d3", 1)]["support"], got[mid("d3", 1)]["priority"]) == ([A, B], "priority")
    assert (got[mid("d3", 2)]["support"], got[mid("d3", 2)]["priority"]) == ([A], "test")
    assert [(x["family"], x["advice"]) for x in got[mid("d3", 2)]["reasons"]] == [(A, "优先保留"), (B, "无此建议")]
    assert got[mid("d3", 3)]["priority"] == "review" and len(got) == 9


def test_different_measures_of_one_draft_never_add_up():
    got = {r["mid"]: r["priority"] for r in inventory({A: {("d3", 1): "优先保留"}, B: {("d3", 2): "优先保留"}})}
    assert got[mid("d3", 1)] == got[mid("d3", 2)] == "test"


def test_trial_and_opposition_stand_apart():
    got = {r["mid"]: r for r in inventory({A: {("d2", 1): "值得试验", ("d2", 2): "反对"},
                                           B: {("d2", 1): "值得试验", ("d2", 2): "反对"},
                                           C: {("d2", 1): "反对", ("d2", 2): "反对"}})}
    one, two = got[mid("d2", 1)], got[mid("d2", 2)]
    assert (one["support"], one["trial"], one["against"], one["priority"]) == ([], [A, B], [C], "test")
    assert (two["support"], two["trial"], two["against"], two["priority"]) == ([], [], [A, B, C], "review")
    assert [x["advice"] for x in one["reasons"]] == ["值得试验", "值得试验", "反对"]
    assert set(one["reasons"][0]) == {"family", "advice", "reason", "benefit", "conditions", "cost", "insertion", "test",
                                      "assumption"}
    assert got[mid("d1", 1)]["reasons"] == []                              # silence is not a no


def test_extras_are_one_measure_only_for_one_passage_and_action():
    place = "本方案编号 d2"
    got = [r for r in inventory({}, {A: [("d2", place, "优先保留", {"action": "写明编号"})],
                                     B: [("d2", place, "优先保留", {"action": "写明编号"})],
                                     C: [("d2", place, "优先保留", {"action": "写清编号"}),
                                         ("d2", "编号 d2", "优先保留", {"action": "写明编号"})]}) if not r["listed"]]
    assert sorted((r["action"], tuple(r["support"]), r["priority"]) for r in got) == [
        ("写明编号", (A, B), "priority"), ("写明编号", (C,), "test"), ("写清编号", (C,), "test")]
    r = next(r for r in got if len(r["support"]) == 2)
    start = text_of("d2").index(place)
    assert r["mid"] == digest(["d2", DRAFTS[1]["version"], [start, start + len(place)], "写明编号"])
    assert r["loc"]["doc"] == "d2" and r["combination"] == []


def test_an_extra_on_a_listed_measure_joins_it():
    m = CATALOG[6]
    got = inventory({A: {("d3", 1): "优先保留"}}, {B: [("d3", m["loc"]["quote"], "优先保留", {"action": m["action"]})]})
    assert len(got) == 9 and next(r for r in got if r["mid"] == m["mid"])["support"] == [A, B]


def test_combinations_are_keyed_by_sources_action_and_assumption():
    def combo(home, other, assumption="两步相容", action="先登记再遮题"):
        quote = {"d1": f"第1步：{STEPS[0]}", "d3": f"第3步：{STEPS[2]}"}
        code = {"d1": "K3", "d3": "R5"}
        return (home, quote[home], "优先保留", {"action": action, "assumption": assumption, "combination": [
            {"doc": code[other], "quote": quote[other]}]})
    got = [r for r in inventory({}, {A: [combo("d1", "d3")], B: [combo("d3", "d1")], C: [combo("d1", "d3", "只在长文")]})
           if not r["listed"]]
    assert [(r["support"], r["priority"]) for r in sorted(got, key=lambda r: -len(r["support"]))] == [
        ([A, B], "priority"), ([C], "test")]
    for r in got:
        assert [s["doc"] for s in r["combination"]] == ["d1", "d3"] and r["draft"] == r["loc"]["doc"] == "d1"


def test_a_combination_needs_its_own_row_and_never_counts_for_a_listed_item():
    """M4: one row may not credit both a listed item and a combination; the template puts combinations in extras."""
    body = a_ballot(a_map(), {"d1": 90, "d2": 80, "d3": 60}, "d1", {("d3", 1): "优先保留"})
    at = next(i for i, n in enumerate(body["nominations"]) if n["item"] == "R5-1")
    combination = [{"doc": "K3", "quote": "第2步"}, {"doc": "question.md", "quote": "只用标准库"}]
    body["nominations"][at].update(combination=combination, assumption="相容")
    got = bad(validate, "ballot", body, ctx_of(a_map()))
    assert got == {f"{N}/{at}/combination": "combination", "/body/extras/-": "combination"}
    fixed = vote.apply_patch(body, patch(body, (f"{N}/{at}/combination", []), ("/body/extras/-", nomination(
        "R5", f"第1步：{STEPS[0]}", "值得试验", action="登记后遮题", combination=combination, assumption="相容"))), list(got))
    plain = a_ballot(a_map(), {"d1": 90, "d2": 80, "d3": 60}, "d1")
    others = [cast(B, plain, a_map()), cast(C, plain, a_map())]
    counted = vote.nominations(CATALOG, [cast(A, fixed, a_map()), *others])
    assert next(r for r in counted if r["mid"] == mid("d3", 1))["support"] == [A]     # the listed row's own advice
    new = counted[-1]
    assert not new["listed"] and [s["doc"] for s in new["combination"]] == ["d1", "d3", "question.md"]
    assert (new["support"], new["trial"]) == ([], [A])                                # the combination's own advice
    mixed = cast(A, fixed, a_map())          # a sealed ballot that still mixes the two is refused, never counted twice
    next(n for n in mixed["nominations"] if n["mid"] == mid("d3", 1))["combination"] = mixed["extras"][-1]["combination"]
    assert bad(vote.nominations, CATALOG, [mixed, *others]) == {"/ballots": "combination"}


def test_a_numbered_row_that_quotes_another_listed_measure_names_one_measure_only():
    """M4: R5-1 quoted at R5-2's passage gave R5-1 a second supporter; the row now says which measure it means."""
    ctx, body = ctx_of(a_map()), good_ballot()
    at = next(i for i, n in enumerate(body["nominations"]) if n["item"] == "R5-1")
    body["nominations"][at]["loc"]["quote"] = f"第2步：{STEPS[1]}"
    got = bad(validate, "ballot", body, ctx)
    assert got == {f"{N}/{at}/item": "item-passage", f"{N}/{at}/loc": "item-passage"}
    body["nominations"][at]["action"] = ctx["items"]["R5-2"]["action"]           # R5-2's own action: still two
    assert bad(validate, "ballot", body, ctx) == got
    body["nominations"][at]["action"] = ctx["items"]["R5-1"]["action"]           # R5-1's own action: unambiguous
    assert validate("ballot", body, ctx)["nominations"][at]["item"] == "R5-1"
    body["nominations"][at].update(action="做这一步", loc={"doc": "R5", "quote": "本方案编号 d3"})
    validate("ballot", body, ctx)                                # a passage of no other listed measure: an alternate
    body["nominations"][at]["loc"]["quote"] = f"第2步：{STEPS[1]}"
    fixed = vote.apply_patch(body, patch(body, (f"{N}/{at}/loc", {"doc": "R5", "quote": f"第1步：{STEPS[0]}"})), list(got))
    validate("ballot", fixed, ctx)                               # the pointers are enough for the correction


def test_nominations_count_the_same_sealed_set_as_the_tally():
    three = ballots(EXAMPLES[2][2], [A, A, B])
    assert len(vote.nominations(CATALOG, three)) == 9
    assert set(bad(vote.nominations, CATALOG, three[:2])) == {"/ballots"}
    assert set(bad(vote.nominations, CATALOG, [three[0], three[0], three[2]])) == {"/ballots"}
    assert set(bad(vote.nominations, CATALOG, [{**three[0], "status": "quarantined"}, *three[1:]])) == {"/ballots"}
    assert set(bad(vote.nominations, CATALOG, [{**three[0], "basis": "0" * 64}, *three[1:]])) == {"/ballots"}
    strange = deepcopy(ballots(EXAMPLES[2][2], [A, A, B], {A: {("d1", 1): "优先保留"}}))
    strange[0]["nominations"][0]["mid"] = "0" * 64
    assert bad(vote.nominations, CATALOG, strange) == {"/ballots": "measure"}


# ---- invalidation ----

def a_state(phase="check", disclosed=True):
    rows = [("q", "question", None, None, []), ("e", "evidence", None, None, []), ("e2", "evidence", None, None, []),
            ("r", "rubric", None, None, [])]
    rows += [(d, "draft", f"author-{i}", f, ["q", "r"] + (["e2"] if d == "d2" else ["e"]))
             for i, (d, f) in enumerate(zip(IDS, FAMILIES), 1)]
    rows += [("fz", "freeze", None, None, ["q", "r", *IDS]), ("cat", "catalog", None, None, ["fz"])]
    for i, f in enumerate(FAMILIES, 1):
        rows += [(f"m{i}", "map", f"judge-{i}", None, ["fz"]), (f"b{i}", "ballot", f"judge-{i}", f, [f"m{i}", "fz"])]
    rows += [("cnt", "count", None, None, ["b1", "b2", "b3"]), ("mg", "merge", "merger-1", A, ["cnt"]),
             ("lg", "ledger", None, None, ["mg", "cnt"])]
    for i, f in enumerate((B, C), 1):
        rows += [(f"p{i}", "pair", f"checker-{i}", None, ["mg", "lg"]), (f"c{i}", "compare", f"checker-{i}", f, [f"p{i}"]),
                 (f"i{i}", "items", f"checker-{i}", f, [f"c{i}", "lg"])]
    rows += [("sel", "selection", None, None, ["i1", "i2"]), ("old", "ballot", "judge-1", A, ["fz"])]
    return {"epoch": 4, "phase": phase, "disclosed": disclosed, "artifacts": [
        {"id": i, "kind": k, "slot": s, "family": f, "deps": d, "status": "superseded" if i == "old" else "active"}
        for i, k, s, f, d in rows]}


INPUTS = ["e", "e2", "q", "r"]
CHECKING = ["c1", "c2", "i1", "i2", "p1", "p2", "lg", "sel"]
VOTING = ["b1", "b2", "b3", "m1", "m2", "m3"]
JUDGES, CHECKERS = ["judge-1", "judge-2", "judge-3"], ["checker-1", "checker-2"]
ALL = JUDGES + CHECKERS + ["merger-1"]


@pytest.mark.parametrize("kind, targets, disclosed, phase, epoch, keep, redo, restart", [
    # case 8: one changed draft keeps two drafts and no vote
    ("draft", ["d1"], True, "draft", 5, [*INPUTS, "d2", "d3"], [*ALL, "author-1"], False),
    ("structural", ["d3"], True, "draft", 5, [*INPUTS, "d1", "d2"], [*ALL, "author-3"], False),
    ("question", ["q"], True, "draft", 5, ["e", "e2", "r"], [*ALL, "author-1", "author-2", "author-3"], False),
    ("question", ["q", "d2"], True, "draft", 5, ["e", "e2", "r", "d1", "d3"], [*ALL, "author-2"], False),
    ("question", ["d2"], True, "draft", 5, [*INPUTS, "d1", "d3"], [*ALL, "author-2"], False),
    ("evidence", ["e2"], True, "draft", 5, ["e", "q", "r", "d1", "d3"], [*ALL, "author-2"], False),
    ("rubric", ["r"], True, "draft", 5, ["e", "e2", "q", *IDS], ALL, False),
    ("rubric", ["r", "d1"], True, "draft", 5, ["e", "e2", "q", "d2", "d3"], [*ALL, "author-1"], False),
    # one ballot: the other seals stay, unless the standings were known
    ("ballot", ["b2"], False, "review", 4, [*INPUTS, *IDS, "fz", "cat", "b1", "b3", "m1", "m3"],
     ["judge-2", "merger-1", *CHECKERS], False),
    ("ballot", ["b2"], True, "review", 4, [*INPUTS, *IDS, "fz", "cat"], ALL, True),
    # case 8: a changed merge keeps the three votes
    ("merge", ["mg"], True, "merge", 4, [*INPUTS, *IDS, "fz", "cat", *VOTING, "cnt"], ["merger-1", *CHECKERS], False),
    ("ledger", ["lg"], True, "merge", 4, [*INPUTS, *IDS, "fz", "cat", *VOTING, "cnt", "mg", "p1", "p2", "c1", "c2"],
     CHECKERS, False),
    ("format", ["mg"], True, "check", 4, [*INPUTS, *IDS, "fz", "cat", *VOTING, "cnt", "mg", *CHECKING], [], False),
])
def test_invalidation(kind, targets, disclosed, phase, epoch, keep, redo, restart):
    state = a_state(disclosed=disclosed)
    before = deepcopy(state)
    got = vote.invalidate(state, {"type": kind, "targets": targets})
    active = {a["id"] for a in state["artifacts"] if a["status"] == "active"}
    assert state == before and set(got) == {"phase", "epoch", "retire", "keep", "redo", "blind_restart"}
    assert (got["phase"], got["epoch"], got["blind_restart"]) == (phase, epoch, restart)
    assert got["keep"] == sorted(keep) and got["retire"] == sorted(active - set(keep)) and got["redo"] == sorted(redo)
    state["artifacts"].reverse()
    assert canon(vote.invalidate(state, {"type": kind, "targets": targets})) == canon(got)


def test_votes_retire_by_kind_even_without_recorded_dependencies():
    state = a_state()
    for a in state["artifacts"]:
        a["deps"] = []
    assert vote.invalidate(state, {"type": "draft", "targets": ["d1"]})["keep"] == sorted([*INPUTS, "d2", "d3"])
    kept = vote.invalidate({**state, "disclosed": False}, {"type": "ballot", "targets": ["b2"]})["keep"]
    assert {"b1", "b3"} <= set(kept) and not {"b2", "cnt", "mg", "lg", "i1", "sel"} & set(kept)


@pytest.mark.parametrize("event", [
    {"type": "ballot", "targets": ["old"]}, {"type": "ballot", "targets": ["d1"]}, {"type": "draft", "targets": ["b1"]},
    {"type": "merge", "targets": ["lg"]}, {"type": "question", "targets": ["b1"]}, {"type": "draft", "targets": []},
    {"type": "format", "targets": ["nothing"]}, {"type": "taste", "targets": ["d1"]}])
def test_invalidation_refusals(event):
    assert set(bad(vote.invalidate, a_state(), event)) <= {"/targets", "/type"}


def test_case_3_withdrawal_reopens_one_seat_and_the_count():
    """validate, decode, tally, withdraw, replace: the same numbers return only with three sealed ballots."""
    three = ballots(EXAMPLES[2][2], [A, A, B])
    base = vote.tally(FREEZE, three)
    out = vote.invalidate(a_state("review", False), {"type": "ballot", "targets": ["b2"]})
    assert "judge-2" in out["redo"] and "judge-1" not in out["redo"]
    gone = [{**b, "status": "withdrawn"} if b["family"] == B else b for b in three]
    bad(vote.tally, FREEZE, gone)
    other = a_map("judge-2", ("d3", "d2", "d1"), ("H2", "P9", "Q6"))
    again = cast(B, a_ballot(other, dict(zip(IDS, EXAMPLES[2][2][1])), "d1"), other)
    assert canon(vote.tally(FREEZE, [*gone, again])) == canon(base)


def test_changed_fields_pins_prose_repetitions_and_types_without_search():
    old = {"scores": [{"defect": "完全可行"}, {"defect": "缺少样例"}], "why": "a  b", "a/b~": [1, True, "1"],
           "extra": [], "other": None}
    raw = raw_of("ballot", old, "[")
    new = {**old, "scores": old["scores"][::-1], "why": "a b", "a/b~": ["1", 1, 1], "extra": None}
    del new["other"]
    assert pointers(raw, "ballot", new) == {"/body/why", "/body/scores/0/defect", "/body/scores/1/defect",
                                             "/body/a~1b~0/0", "/body/a~1b~0/1", "/body/a~1b~0/2",
                                             "/body/extra", "/body/other"}
    assert vote.changed_fields(raw.replace("完全可行".encode(), b"\\u5b8c\\u5168\\u53ef\\u884c"), "ballot", old) == []
    assert vote.changed_fields(raw.replace(b'"scores":', b'"scores"').replace(b'}, {', b'} {'), "ballot", old) == []


def test_open_parents_keep_keys_closed_lengths_and_complete_values():
    root = b'{"kind":"items","body":{"rows":[{"a":[1,2],"b":"ok","c":'
    body = {"rows": [{"a": [1, 2], "b": "ok", "c": 93}]}
    for cut in (root, root + b"9", root + b"9e", root + b"9."):
        assert vote.changed_fields(cut, "items", body) is None
        assert pointers(cut, "items", {"rows": [{"a": [1, 2, 3]}]}) == {
            "/body/rows/0/a/2", "/body/rows/0/b", "/body/rows/0/c"}
        assert pointers(cut, "items", {"rows": []}) == {"/body/rows/0"}
    assert pointers(root + b"9 ", "items", body) == {"/body/rows/0/c"}
    assert pointers(root + b'"done"', "items", body) == {"/body/rows/0/c"}
    duplicate = root + b'93,"c":93}]}'
    assert vote.changed_fields(duplicate, "items", body) is None
    assert pointers(duplicate, "items", {"rows": [dict(body["rows"][0], c=94)]}) == {"/body/rows/0/c"}


def test_source_prefix_binds_even_when_envelope_is_unfinished():
    row = {"id": "s1", "url": "https://example.org", "date": "2026-12-01", "access": "opened", "finding": "失败"}
    old = {"why": "失败"}
    raw = raw_of("ballot", old, json.dumps([row], ensure_ascii=False))[:-2]
    compare = lambda rows: vote.changed_fields(raw, "ballot", old, view="v", sources=rows)
    assert compare([row]) == [] and compare([row, dict(row, id="s2")]) == []
    for key in row:
        assert {x["pointer"] for x in compare([{**row, key: "通过"}])} == {f"/sources/0/{key}"}
    assert [x["pointer"] for x in compare([])] == ["/sources/0"]
    assert compare([row, row])[0]["pointer"] == "/sources/1/id"
    assert vote.changed_fields(raw + b"]}", "ballot", old, sources=[row, dict(row, id="s2")])[0]["pointer"] == "/sources/1"
    assert vote.changed_fields(raw_of("ballot", old, "["), "ballot", old, sources=[]) == []


@pytest.mark.parametrize("kind", ["draft", "merge"])
def test_delimited_bytes_and_second_objects(kind):
    text = "  a\r\nb\n\n"
    body = {"text": text, "why": "x"}
    raw = raw_of(kind, body, "[]")
    assert vote.changed_fields(b"~~~json\n" + raw + b"\n~~~", kind, body, view="v", sources=[]) == []
    for changed in (text[1:], text.replace("b", "B"), text[:-1], text.replace("\r", "")):
        assert pointers(raw, kind, {**body, "text": changed}) == {"/body/text"}
    for broken in (raw + b"{}", raw + b"\n<<<P3-TEXT\np\nP3-TEXT>>>\n"):
        assert vote.changed_fields(broken, kind, body) is None
        assert pointers(broken, kind, dict(body, why="changed")) == {"/body/why"}
        assert bad(parse, broken, {"kind": kind, "view": "v"})
    assert pointers(raw.replace(b'"why"', b'"text":"x","why"'), kind, body) == {"/body/text"}
    for fields in ({"body": body}, {"body": {"why": "x"}, "text": text}):
        inline = vote.canon({"kind": kind, "view": "v", **fields, "sources": []})
        assert vote.changed_fields(inline, kind, body, view="v", sources=[]) is None
        assert pointers(inline, kind, dict(body, text="changed")) == {"/body/text"}


def test_recode_extras_novelty_and_crossed_labels_are_not_chained():
    one = {"docs": {"K3": "a", "R5": "b"}, "items": {"K3-1": "i"},
           "extras": {"R5-E1": "e", "R5-E10": "later", "N1": "n", "新-2": "m"}}
    two = {"docs": {"R5": "a", "K3": "b"}, "items": {"R5-1": "i"},
           "extras": {"K3-E4": "later", "K3-E3": "e", "NEW-1": "m", "NEW-2": "n"}}
    text = "R5-E10和R5‑E1配K3‐1，N1、 新-2，winner XR5-E1 K3-1a"
    out = vote.recode(text, one, two)
    assert out == "K3-E4和K3-E3配R5-1，NEW-2、 NEW-1，winner XR5-E1 K3-1a"
    assert vote.recode("NEW‑1与NEW-2", two, one) == "新-2与N1"
    for unknown in ("K3-9", "R5-E2", "NEW-1", "R5-11", "Z9-E1"):
        assert bad(vote.recode, unknown, one, two) == {"": "recode"}
    for src, dst in ((one, {**two, "extras": {**two["extras"], "ALT": "n"}}),
                     ({**one, "extras": {"K3‑1": "e"}}, two), (one, {**two, "extras": {}})):
        assert bad(vote.recode, "N1", src, dst) == {"": "recode"}


def test_self_reference_and_literal_self_in_the_same_prose():
    src, dst = {"docs": {"self": "merged"}}, {"docs": {"Y": "merged"}}
    literal = "Run the self-check. def f(self): return self.state, self_check, impl-self"
    assert vote.recode("self 对照 " + literal, src, dst) == "Y 对照 " + literal


def test_malformed_bare_scalar_does_not_release_known_siblings():
    raw = b'{"kind":"items","view":"v","body":{"unclear":?, "known": "no"}, "sources":[]}'
    assert vote.changed_fields(raw, "items", {"unclear": 4, "known": "no"}) is None
    assert pointers(raw, "items", {"unclear": 4, "known": "yes"}) == {"/body/known"}
    row = {"id": "s1", "url": "https://example.org/a", "date": "2026-12-01", "access": "opened", "finding": "y"}
    got = vote.changed_fields(raw_of("ballot", {}), "ballot", {}, sources=[row], view="v")
    assert [x["pointer"] for x in got] == ["/sources/0/finding"]
    assert vote.changed_fields(raw_of("ballot", {}, "[") + b"\n{}", "ballot", {}) is None


# ---- W4D item 12: omitted sources, duplicate sources, the list-level variant pointer ----

ITEM12_SOURCES = [{"id": "S1", "url": "https://example.org/a", "date": "2026-12-01", "access": "opened", "finding": "y"}]


def test_item12_a_cut_before_sources_takes_a_nonempty_resend_and_a_closed_envelope_only_the_empty_list():
    body = {"first": "K3", "why": "ok"}
    cut = b'{"kind": "ballot", "view": "v", "body": {"first": "K3", "why": "ok"}'
    for raw in (cut, cut + b",", cut + b', "sour'):
        assert bad(parse, raw, {"kind": "ballot", "view": "v"})
        for resend in (ITEM12_SOURCES, []):
            assert vote.changed_fields(raw, "ballot", body, view="v", sources=resend) is None, (raw, resend)
        changed = vote.changed_fields(raw, "ballot", dict(body, why="changed"), view="v", sources=ITEM12_SOURCES)
        assert [x["pointer"] for x in changed] == ["/body/why"]
    closed = cut + b"}"
    assert bad(parse, closed, {"kind": "ballot", "view": "v"}) == {"/sources": "missing"}
    assert vote.changed_fields(closed, "ballot", body, view="v", sources=[]) == []
    added = vote.changed_fields(closed, "ballot", body, view="v", sources=ITEM12_SOURCES)
    assert [x["pointer"] for x in added] == ["/sources"]


def test_item12_duplicate_sources_null_then_list_is_ambiguous_at_that_path_only():
    body = {"first": "K3", "why": "ok"}
    raw = raw_of("ballot", body, 'null, "sources": []')
    assert bad(parse, raw, {"kind": "ballot", "view": "v"}) == {"": "duplicate-key"}
    for resend in ([], ITEM12_SOURCES):     # the invalid first null pins nothing; the answer is a replacement
        assert vote.changed_fields(raw, "ballot", body, view="v", sources=resend) is None
    changed = vote.changed_fields(raw, "ballot", dict(body, why="changed"), view="v", sources=ITEM12_SOURCES)
    assert [x["pointer"] for x in changed] == ["/body/why"]
    # A null elsewhere stays pinned: the ambiguity covers only the duplicated path.
    nulled = raw_of("ballot", dict(body, why=None), 'null, "sources": []')
    changed = vote.changed_fields(nulled, "ballot", body, view="v", sources=ITEM12_SOURCES)
    assert [x["pointer"] for x in changed] == ["/body/why"]
    # A valid first list at a duplicated path keeps its source entries locked.
    pinned = raw_of("ballot", body, json.dumps(ITEM12_SOURCES) + ', "sources": null')
    assert vote.changed_fields(pinned, "ballot", body, view="v", sources=ITEM12_SOURCES) is None
    dropped = vote.changed_fields(pinned, "ballot", body, view="v", sources=[])
    assert [x["pointer"] for x in dropped] == ["/sources/0"]
    edited = vote.changed_fields(pinned, "ballot", body, view="v", sources=[dict(ITEM12_SOURCES[0], finding="z")])
    assert [x["pointer"] for x in edited] == ["/sources/0/finding"]
    # A valid first null at a nullable duplicated field stays pinned too.
    extra = {"extras": [{"item": None}]}
    twice = raw_of("ballot", extra, "[]").replace(b'"item": null', b'"item": null, "item": "K3-1"')
    assert vote.changed_fields(twice, "ballot", extra, view="v", sources=[]) is None
    changed = vote.changed_fields(twice, "ballot", {"extras": [{"item": "K3-1"}]}, view="v", sources=[])
    assert [x["pointer"] for x in changed] == ["/body/extras/0/item"]


def test_item12_a_missing_variant_request_cannot_rewrite_an_existing_variant():
    def variant(doc, verdict):
        return {"doc": doc, "sign": verdict, "hard": [{"id": "H1", "verdict": verdict, "refs": []}],
                "findings": [{"item": "K3-1", "status": "原有", "implementation": "登记", "dest": None,
                              "verdict": verdict, "reason": "有", "refs": []}]}
    x, y = variant("X", "fail"), variant("Y", "pass")
    body = {"seal": "s" * 64, "variants": [x]}
    allowed = ["/body/variants"]
    for change in (("/body/variants", [x, y]), ("/body/variants", [y, x]), ("/body/variants/-", y)):
        fixed = vote.apply_patch(body, patch(body, change), allowed)
        assert {v["doc"]: v for v in fixed["variants"]} == {"X": x, "Y": y}
    flipped = [dict(x, sign="pass"), dict(x, hard=[dict(x["hard"][0], verdict="pass")]),
               dict(x, findings=[dict(x["findings"][0], verdict="pass")]), variant("X", "pass")]
    for change in [("/body/variants", [v, y]) for v in flipped] + [
            ("/body/variants", [y]), ("/body/variants", [x, x, y]), ("/body/variants/0/sign", "pass"),
            ("/body/variants/0", variant("X", "pass"))]:
        assert bad(vote.apply_patch, body, patch(body, change), allowed) == {"/body/variants": "not-requested"}, change
    # A separate, precise request is still honored together with the missing entry.
    sign = "/body/variants/0/sign"
    fixed = vote.apply_patch(body, patch(body, ("/body/variants", [dict(x, sign="pass"), y])), [*allowed, sign])
    assert fixed["variants"] == [dict(x, sign="pass"), y]
    fixed = vote.apply_patch(body, patch(body, (sign, "pass"), ("/body/variants/-", y)), [*allowed, sign])
    assert fixed["variants"] == [dict(x, sign="pass"), y]


# The unversioned fixtures above exercise the rule pinned for pre-upgrade sessions.
def ranked_ballots(orders):
    result = []
    for family, order in zip(FAMILIES, orders):
        mp = a_map()
        body = a_ballot(mp, dict.fromkeys(IDS, 85), order[0])
        del body["first"]
        aliases = {d: code for code, d in mp["docs"].items()}
        body["ranking"] = [aliases[d] for d in order]
        result.append(cast(family, body, mp))
    return result


def test_all_216_strict_panels_follow_points_only():
    freeze = dict(FREEZE, voting=vote.RANKED)
    counts = [0, 0, 0]
    for orders in product(list(permutations(IDS)), repeat=3):
        ballots_in_order = ranked_ballots(orders)
        result = vote.tally(freeze, ballots_in_order)
        expected = dict.fromkeys(IDS, 0)
        for order in orders:
            for doc, points in zip(order, (3, 2, 1)):
                expected[doc] += points
        assert sum(expected.values()) == 18
        assert {r["draft"]: r["points"] for r in result["rows"]} == expected
        leaders = sorted(d for d in IDS if expected[d] == max(expected.values()))
        assert result["leaders"] == leaders
        assert result["status"] == ("ranked" if len(leaders) == 1 else "tie")
        counts[len(leaders)-1] += 1
    assert counts == [186, 18, 12]


def test_first_vote_majority_can_share_the_lead_and_does_not_break_the_tie():
    a, b, c = IDS
    cast_votes = ranked_ballots([(a, b, c), (a, b, c), (b, c, a)])
    result = vote.tally(dict(FREEZE, voting=vote.RANKED), cast_votes)
    assert result["leaders"] == [a, b]
    assert [r["points"] for r in result["rows"]] == [7, 7, 4]
    assert [r["votes"] for r in result["rows"]] == [2, 1, 0]
    with pytest.raises(Bad):
        vote.tally(FREEZE, cast_votes)


def test_ranked_ballot_needs_a_permutation_and_respects_the_rubric():
    mp = a_map()
    ctx = dict(ctx_of(mp), voting=vote.RANKED)
    original = a_ballot(mp, dict(zip(IDS, (90, 85, 85))), IDS[0])
    assert "/body/ranking" in bad(validate, "ballot", original, ctx)
    del original["first"]
    a, b, c = [next(code for code, d in mp["docs"].items() if d == key) for key in IDS]
    for order in ([a, b, c], [a, c, b]):
        assert validate("ballot", dict(original, ranking=order), ctx)["ranking"] == order
    for order in (None, a, [], [a, b], [a, b, b], [a, c, []], [a, b, "unknown"], [b, a, c]):
        assert "/body/ranking" in bad(validate, "ballot", dict(original, ranking=order), ctx)
    assert "/body" in bad(validate, "ballot", None, ctx)


def test_tied_dissent_is_independent_of_private_draft_ids():
    a, b, c = IDS
    orderings = [(a, b, c), (a, b, c), (b, c, a)]
    totals = [(95, 70, 69), (79, 75, 74), (50, 95, 60)]
    for perm in permutations(IDS):
        rename = dict(zip(IDS, perm))
        freeze = dict(FREEZE, voting=vote.RANKED, drafts={rename[d]: v for d, v in FREEZE["drafts"].items()})
        rows = ranked_ballots(orderings)
        for row, scores in zip(rows, totals):
            row["first"] = rename[row["first"]]
            row["ranking"] = [rename[d] for d in row["ranking"]]
            row["scores"] = {rename[d]: {"total": n, "parts": parts(n)} for d, n in zip(IDS, scores)}
        result = vote.tally(freeze, rows)
        assert set(result["leaders"]) == {rename[a], rename[b]}
        assert result["dissent"] == []
