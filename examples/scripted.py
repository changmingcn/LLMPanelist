"""Synthetic responses for the local demo. No live models or external data."""
import json
import re

MARK = {"anthropic": "逐条登记", "openai": "双向核对", "google": "边界检查"}
STEPS = {
    "逐条登记": ["把每个数字登记成一行记录", "逐行核对表头和脚注单位", "列出缺少来源的数字清单"],
    "双向核对": ["从正文定位附表的行列", "从附表反查正文的遗漏项", "单列方向相反的变动"],
    "边界检查": ["标明四舍五入前后的精度", "区分同比和环比的时间段", "用 29.9 和 30.1 检查门槛附近的舍入"],
}


def steps_of(mark):
    return [f"{mark} 的第{n}步是{step}" for n, step in zip("一二三", STEPS[mark])]


def plan_text(mark):
    return (f"# {mark}\n\n{mark} 先读正文再读附表。\n\n" +
            "".join(s + "。\n\n" for s in steps_of(mark)) + "只用标准库，不改正文。\n")


def answer(kind, view, body, text=None):
    raw = json.dumps({"kind": kind, "view": view, "body": body, "sources": []}, ensure_ascii=False)
    return (f"<<<P3-TEXT\n{text}\nP3-TEXT>>>\n{raw}" if text is not None else raw).encode()


class Seats:
    """Scripted answers. `first` and `totals` are by family; `keep` says which families want which measures."""

    def __init__(self):
        self.first = {"anthropic": "anthropic", "openai": "anthropic", "google": "google"}
        self.totals = {f: {g: 60 for g in MARK} for f in MARK}
        self.keep = {}              # (draft family, step n) -> {judge family: advice}
        self.prefer = {}            # checker family -> original|merged|equal
        self.checker_hook = None
        self.forget = set()         # (draft family, n) the merger claims adopted but never writes
        self.new_item = False       # the merger adds an idea of its own

    def author(self, spec, view):
        mark = MARK[spec["family"]]
        text = plan_text(mark)
        steps = steps_of(mark)
        return answer("draft", view, {"basis": "样例", "conditions": "有附表", "failure": "表头改名", "measures": [
            {"action": s, "loc": {"doc": "self", "quote": s}, "why": "防漏", "conditions": "总是", "risk": "慢一点"}
            for s in steps]}, text)

    @staticmethod
    def owners(files):
        """local code -> family, as a test can tell from the marks in the plans it was shown."""
        out = {}
        for rel, raw in files.items():
            m = re.fullmatch(r"(?:b/)?plan/([A-Z]\d|winner)\.md", rel)
            if m:
                out[m[1]] = next(f for f, mark in MARK.items() if raw.decode().startswith("# " + mark))
        return out

    def judge(self, spec, view):
        me, own = spec["family"], self.owners(spec["files"])
        assert len(own) == 3 and not any("评分" in k for k in spec["files"])
        want = dict(self.totals[me])
        want[self.first[me]] = max(want.values()) + 5
        scores, noms = [], []
        for code, fam in own.items():
            rest, parts = want[fam], []
            for cap in (35, 25, 20, 15, 5):
                parts.append(min(cap, rest))
                rest -= parts[-1]
            quote = f"{MARK[fam]} 先读正文再读附表"
            scores.append({"doc": code, "parts": parts, "total": want[fam], "strongest": "步骤清楚", "defect": "缺少样例",
                           "refs": [{"doc": code, "quote": quote}]})
            for n, word in enumerate(("一", "二", "三"), 1):
                advice = self.keep.get((fam, n), {}).get(me, "无此建议")
                noms.append({"doc": code, "item": f"{code}-{n}", "loc": {"doc": code, "quote": f"{MARK[fam]} 的第{word}步是"},
                             "action": f"第{n}步", "advice": advice, "reason": f"{code}-{n} 有用", "benefit": "更准",
                             "conditions": "总是", "cost": "慢", "insertion": "正文第二步", "test": "跑样例",
                             "combination": [], "assumption": None})
        first = next(c for c, f in own.items() if f == self.first[me])
        # Give equal totals an explicit order. Cyclic preferences make three self-first ballots tie.
        order = list(MARK)
        start = order.index(self.first[me])
        cycle = order[start:] + order[:start]
        ranking = sorted(own, key=lambda code: (-want[own[code]], cycle.index(own[code])))
        return answer("ballot", view, {"scores": scores, "ranking": ranking, "why": f"{first} 的主架构最完整",
                                       "nominations": noms, "extras": [], "none": {}})

    def merger(self, spec, view):
        files, own = spec["files"], self.owners(spec["files"])
        winner = files["plan/winner.md"].decode()
        blocks = re.findall(r"^## (\S+) \((\w+)\)\n- Action: (.*?)\n- Place: (\S+),", files["plan/inventory.md"].decode(), re.M)
        text, rows = winner, []
        none = {"dest": None, "implementation": None, "test": "未检验", "result": "未检验", "evidence": [],
                "missing": None, "criterion": None, "critical": False}
        for item, priority, action, code in blocks:
            if code == "winner":
                here = dict(none, status="原有", why="原稿已有", implementation=f"impl-{item}")
                rows.append({"item": item, "before": dict(here, dest={"doc": "winner", "quote": action}),
                             "after": dict(here, dest={"doc": "self", "quote": action})})
                continue
            before = dict(none, status="否决", why="会和登记步骤重复，多读一遍附表")
            n = int(item.rsplit("-", 1)[1])
            if priority == "priority":
                line = f"吸收 {action}"
                if (own[code], n) not in self.forget:
                    text += line + "。\n\n"
                after = dict(none, status="采纳", why="两家支持", dest={"doc": "self", "quote": line},
                             implementation=f"impl-{item}", test="跑样例", result="通过")
            else:
                after = dict(none, status="否决", why="会和登记步骤重复，多读一遍附表")
            rows.append({"item": item, "before": before, "after": after})
        new = []
        if self.new_item:
            text += "新增一条自检：输出前核对每行都有出处。\n\n"
            new = [{"item": "N1", "action": "输出前核对每行都有出处", "refs": [{"doc": "self", "quote": "新增一条自检：输出前核对每行都有出处"}],
                    "assumption": "编辑需要出处"}]
            rows.append({"item": "N1", "before": dict(none, status="否决", why="原稿没有出处自检，漏标出处的行会直接交付给编辑"),
                         "after": dict(none, status="采纳", why="防漏", dest={"doc": "self", "quote": "新增一条自检：输出前核对每行都有出处"},
                                       implementation="impl-N1", test="跑样例", result="通过")})
        return answer("merge", view, {"constraints": ["不改正文"], "new": new, "rows": rows, "conflicts": []}, text)

    def checker(self, spec, view, seal):
        files = spec["files"]
        pair = {k: files[f"plan/{k}.md"].decode() for k in "XY"}
        merged = next((k for k in "XY" if "吸收" in pair[k]), None)
        want = self.prefer.get(spec["family"], "merged")
        choice = "equal" if want == "equal" or merged is None else merged if want == "merged" else "XY".replace(merged, "")
        refs = [{"doc": k, "quote": "只用标准库，不改正文"} for k in "XY"]
        if seal is None:        # part 1 was sealed in an earlier session: part 2 is in the view from the start
            released = {k[2:]: v for k, v in files.items() if k.startswith("b/")}
        else:
            assert not any(rel.startswith("b/") for rel in files), "part 2 was visible before the seal"
            released = seal({"choice": choice, "why": "按题卡比较", "changes": ["多了一步"], "refs": refs})
        ledger = released["ledger.md"].decode()
        receipt = re.search(r'"seal":"([^"]+)"', released["instructions.md"].decode())[1]
        findings = {k: [] for k in "XY"}
        for item, body in re.findall(r"^## (?!Conflict)(\S+)\n(.*?)(?=^## |\Z)", ledger, re.M | re.S):
            for k in "XY":
                m = re.search(rf"^- {k}: (\S+?)(?: at line \d+: “(.*?)”)?\. ", body, re.M)
                impl = re.search(rf"^- {k}: .*? Implementation: (\S+?)\. ", body + " ", re.M)
                findings[k].append({"item": item, "status": m[1], "implementation": impl[1] if impl else None,
                                    "dest": {"doc": k, "quote": m[2]} if m[2] else None, "verdict": "pass",
                                    "reason": "对照原文一致", "refs": []})
        body = {"seal": receipt, "variants": [
            {"doc": k, "hard": [{"id": h, "verdict": "pass", "refs": [{"doc": k, "quote": "只用标准库，不改正文"}]}
                                for h in ("H1", "H2")], "findings": findings[k], "sign": "pass"} for k in "XY"],
            "omissions": [], "issues": [], "disagreement": None, "common": [{"doc": "X", "quote": "只用标准库，不改正文"}],
            "gain": {"why": "门槛附近不再误判", "refs": [{"doc": merged, "quote": "吸收"}]} if merged and choice == merged else None}
        if self.checker_hook:
            self.checker_hook(spec, body, {"merged": merged, "released": released})
        return answer("items", view, body)


def respond(family, stage, packet, tie=False):
    seats = Seats()
    seats.keep = {("google", 3): {"anthropic": "优先保留", "openai": "优先保留"}}
    if tie:
        seats.first = {f: f for f in MARK}
    files = {k: v.encode() for k, v in packet["files"].items()}
    spec = {"family": family, "files": files}
    view = re.search(r'"view":"(\w+)"', packet["instructions"] + packet["files"].get("b/instructions.md", ""))[1]
    if stage == "compare":
        assert not any(k.startswith("b/") for k in files)
        choice = next((k for k in "XY" if "吸收" in files[f"plan/{k}.md"].decode()), "equal")
        refs = [{"doc": k, "quote": "只用标准库，不改正文"} for k in "XY"]
        return json.dumps(dict(view=view, choice=choice, why="按题卡比较", changes=["多了一步"], refs=refs)).encode()
    if stage == "items":
        return seats.checker(spec, view, None)
    return getattr(seats, {"draft": "author", "ballot": "judge", "merge": "merger"}[stage])(spec, view)


if __name__ == "__main__":
    import sys
    sys.stdout.buffer.write(respond(sys.argv[1], sys.argv[2], json.load(sys.stdin)))
