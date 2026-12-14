"""Panel protocol v3: reading a seat's answer, checking drafts and ballots, anonymous maps, counting, invalidation.

Pure functions: no file, clock, random or network use. Every refusal is a `Bad` that carries all the problems found in
one pass, each with a JSON Pointer into the seat's submission, so the seat can correct exactly those places."""
import hashlib
import json
import re
import unicodedata
from copy import deepcopy

FAMILIES = ("anthropic", "openai", "google")
RANKED = "rank-321"
LEGACY = "first-choice"
RUBRIC = [{"criterion": "总体架构与目标适配", "max": 35}, {"criterion": "关键事实与推理", "max": 25},
          {"criterion": "实施与验证", "max": 20}, {"criterion": "创新与适应性", "max": 15},
          {"criterion": "成本与复杂度", "max": 5}]
KEEP, TRY, AGAINST, SILENT = ADVICE = ("优先保留", "值得试验", "反对", "无此建议")
STATUSES = ("active", "withdrawn", "superseded", "quarantined")
ACCESS = ("opened", "snippet", "measured")
TEXT_KINDS = ("draft", "merge")   # long Markdown stands between delimiter lines, outside the JSON
OPEN, CLOSE = "<<<P3-TEXT", "P3-TEXT>>>"


# ---- errors, canonical bytes ----

class Bad(ValueError):
    """`Bad(code, pointer, detail)` for one problem, `Bad(errors)` for a list of {"code","pointer","detail"}."""

    def __init__(self, errors, pointer="", detail=""):
        self.errors = ([{"code": errors, "pointer": pointer, "detail": detail}] if isinstance(errors, str)
                       else [dict(e) for e in errors])
        super().__init__("; ".join(f"{e['pointer']}: {e['detail']}" for e in self.errors))


def canon(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def digest(x) -> str:
    return hashlib.sha256(bytes(x) if isinstance(x, (bytes, bytearray)) else canon(x)).hexdigest()


def _at(pointer, *parts) -> str:
    return pointer + "".join("/" + str(p).replace("~", "~0").replace("/", "~1") for p in parts)


class _Errors(list):
    """Collects problems; the readers below return a usable value, or None after reporting one."""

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
                self.add("unknown-field", _at(pointer, key),
                         f"unknown field, remove it (null removes); the fields are {', '.join(keys)}")
        return value

    def text(self, row, pointer, key, optional=False):
        value = row.get(key)
        if value is None and optional:
            return None
        if type(value) is not str or not value.strip():
            self.add("missing" if key not in row else "type", _at(pointer, key), "must be a non-empty string")
            return None
        return value

    def choice(self, row, pointer, key, allowed):
        value = row.get(key)
        if type(value) is not str or value not in allowed:
            self.add("missing" if key not in row else "choice", _at(pointer, key), f"must be one of {', '.join(allowed)}")
            return None
        return value

    def rows(self, row, pointer, key, least=0):
        value = row.get(key)
        if type(value) is not list or len(value) < least:
            self.add("missing" if key not in row else "type", _at(pointer, key),
                     f"must be a list with at least {least} entry" if least else "must be a list")
            return []
        return value

    def loc(self, value, docs, pointer, *, unique, near=None):
        try:
            return _resolve(value, docs, pointer, unique, near)
        except Bad as bad:
            self.extend(bad.errors)
            return None


# ---- quotes ----

# What a Markdown reader keeps literally: code, math, escapes, addresses.
_LITERAL = re.compile(r"(?ms)^[ \t>]*(?P<fence>`{3,}(?=[^`\n]*$)|~{3,})[^\n]*(?:\n.*?^[ \t>]*(?P=fence)[`~]*[ \t]*$|.*\Z)"
                      r"|(?<!`)(?P<tick>`+)(?!`)(?:(?!\n[ \t]*\n).)+?(?<!`)(?P=tick)(?!`)"
                      r"|\\[!-/:-@\[-`{-~]"
                      r"|\$\$.+?\$\$|\$(?=\S)[^$\n]*?(?<=\S)\$(?!\d)"
                      r"|https?://[^\s*<>]+")
_BLOCK = re.compile(r"\n(?=[ \t]*(?:\n|[-+*][ \t]|\d+[.)][ \t]|#|\||>))")


def _delimiters(text, literal) -> set:
    """Offsets of the `*` and `_` that a Markdown reader takes as emphasis marks (CommonMark's flanking rules, with
    two changes: `*` between ASCII letters or digits is an operator, and `**` may touch Chinese characters)."""
    hidden, openers, breaks = set(), [], [m.start() for m in _BLOCK.finditer(text) if not literal[m.start()]]
    for m in re.finditer(r"\*+|_+", text):
        pos, size, mark = m.start(), len(m[0]), m[0][0]
        if literal[pos]:
            continue
        before, after = text[pos - 1:pos] or " ", text[m.end():m.end() + 1] or " "

        def soft(ch):   # a neighbour that lets a mark open or close next to punctuation
            return ch.isspace() or _punct(ch) or (size > 1 and ord(ch) > 0x2E7F)
        left = not after.isspace() and (not _punct(after) or soft(before))
        right = not before.isspace() and (not _punct(before) or soft(after))
        if mark == "_":
            opens, closes = left and (not right or _punct(before)), right and (not left or _punct(after))
        else:
            word = before.isascii() and before.isalnum() and after.isascii() and after.isalnum()
            opens, closes = left and not word, right and not word
        while breaks and breaks[0] < pos:
            breaks.pop(0)
            openers.clear()
        rest, i = size, len(openers) - 1
        while closes and rest and i >= 0:
            o = openers[i]
            if o["mark"] != mark or ((o["both"] or (opens and closes)) and (o["size"] + size) % 3 == 0
                                     and (o["size"] % 3 or size % 3)):
                i -= 1
                continue
            n = 2 if rest > 1 and o["rest"] > 1 else 1
            hidden.update(range(o["pos"] + o["rest"] - n, o["pos"] + o["rest"]))
            hidden.update(range(m.end() - rest, m.end() - rest + n))
            o["rest"] -= n
            rest -= n
            del openers[i + (o["rest"] > 0):]
            i = len(openers) - 1
        if opens and rest:
            openers.append({"pos": m.end() - rest, "mark": mark, "size": size, "rest": rest, "both": opens and closes})
    return hidden


def _punct(ch) -> bool:
    return unicodedata.category(ch)[0] in "PS"


def _masked(text, mark, space) -> str:
    """The text at the same length, emphasis marks replaced by `mark` and white space in prose by `space`."""
    literal = bytearray(len(text))
    for m in _LITERAL.finditer(text):
        literal[m.start():m.end()] = b"\1" * (m.end() - m.start())
    hidden = _delimiters(text, literal)
    return "".join(mark if i in hidden else space if ch.isspace() and not literal[i] else ch
                   for i, ch in enumerate(text))


def _spans(text, quote) -> tuple:
    """("exact", spans), or ("loose", spans) when white space in prose or emphasis marks had to be set aside."""
    found, at = [], text.find(quote)
    while at >= 0:
        found.append((at, at + len(quote)))
        at = text.find(quote, at + 1)
    if found:
        return "exact", found
    free = (chr(c) for c in range(0xE000, 0xF900) if chr(c) not in text and chr(c) not in quote)
    mark, space = next(free), next(free)
    quote = quote.strip()
    shown = _masked(quote, mark, space)
    tokens, i = [], 0
    while i < len(shown):
        j = i + 1
        if shown[i] == space:
            while shown[j:j + 1] == space:
                j += 1
            tokens.append(f"(?:{space}+|{re.escape(quote[i:j])})")
        elif shown[i] in "*_":   # a cut-off quote holds one half of a pair
            tokens.append(f"[{shown[i]}{mark}]")
        elif shown[i] != mark:
            tokens.append(re.escape(shown[i]))
        i = j
    if not tokens:
        return "loose", []
    pattern = re.compile((f"{mark}*" if shown[0] == mark else "") + f"{mark}*".join(tokens)
                         + (f"{mark}*" if shown[-1] == mark else ""))
    source, hit = _masked(text, mark, space), None
    while hit := pattern.search(source, hit.start() + 1 if hit else 0):
        if not found or hit.end() != found[-1][1]:   # the same passage again, entered after its first mark
            found.append(hit.span())
    return "loose", found


def _resolve(loc, docs, pointer, unique, near=None) -> dict:
    errs = _Errors()
    if errs.obj(loc, pointer, ("doc", "quote")) is None:
        errs.stop()
    doc, quote = errs.choice(loc, pointer, "doc", docs), errs.text(loc, pointer, "quote")
    errs.stop()
    text, (mode, spans) = docs[doc], _spans(docs[doc], quote)
    if not spans:
        raise Bad("quote-missing", _at(pointer, "quote"), f"this text is not in {doc}; copy it from there unchanged")
    if near and len(spans) > 1:
        spans = [s for s in spans if s[0] < near[1] and near[0] < s[1]] or spans
    if unique and len(spans) > 1:
        raise Bad("quote-ambiguous", _at(pointer, "quote"),
                  f"this text stands {len(spans)} times in {doc}; quote more of the passage so that only one place fits")
    start, end = spans[0]
    out = {"doc": doc, "quote": text[start:end], "start": start, "end": end, "line": text.count("\n", 0, start) + 1,
           "end_line": text.count("\n", 0, end - 1) + 1, "mode": mode, "ambiguous": len(spans) > 1}
    return out if mode == "exact" else {**out, "given": quote}


def resolve_loc(loc, docs, *, unique, pointer) -> dict:
    """Find a quoted passage: exact text first, then white space in prose and emphasis marks set aside. The returned
    `quote` is the source slice [start:end] in characters; a loose match also keeps the seat's wording as `given`."""
    return _resolve(loc, docs, pointer, unique)


# ---- reading an answer ----

_THING = r"(?:json|json object|answer|response|result|output|submission|draft|plan|ballot|review|patch|correction)"
_HEAD = re.compile(r"(?i)(?:(?:sure|ok|okay|certainly|of course|understood)[,.!]?)?\s*"
                   rf"(?:here(?:'s|’s| is) (?:my|the|your) (?:final |complete |requested )?{_THING}[:.]?)?"
                   r"|(?:(?:好的|好|当然|可以|明白|收到)[，,。！!]?)?\s*"
                   r"(?:(?:以下|下面|这)(?:是|为)(?:我的|本席的|本席)?(?:完整|最终)?(?:的)?\s*"
                   r"(?:json|json\s*对象|方案|选票|评分|评阅|评阅结果|结果|回复|答复|输出|提交件|提交内容|修正|补正)[：:。]?)?")
_TAIL = re.compile(r"(?i)(?:(?:i )?hope this helps|let me know if you need anything else|done|end of (?:answer|submission))[.!]?"
                   r"|(?:以上(?:是|为|即为)?(?:我的|本席的)?(?:完整|最终)?(?:方案|选票|评阅|结果|回复|答复|提交件|提交内容)?"
                   r"|提交完毕|完毕|希望对(?:你|您)有(?:所)?帮助|如需调整请告知)[。.！!]?")
_FENCE_OPEN = r"(`{3,}|~{3,})[ \t]*(?:json)?[ \t]*\r?\n"
_FENCE = re.compile(_FENCE_OPEN + r"(.*)\n[ \t]*\1[ \t]*", re.I | re.S)


def _unwrap(text) -> tuple:
    """Set aside one courtesy line before, one after, and one outer fence; any other text stays and is refused."""
    text, how = text.strip(), []
    head, _, rest = text.partition("\n")
    if rest and head.strip() and _HEAD.fullmatch(head.strip()):
        text, how = rest.strip(), ["courtesy"]
    rest, _, tail = text.rpartition("\n")
    if rest and _TAIL.fullmatch(tail.strip()):
        text, how = rest.strip(), ["courtesy"]
    if fence := _FENCE.fullmatch(text):
        text, how = fence[2].strip(), how + ["fence"]
    return text, "+".join(how)


def _pairs(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise Bad("duplicate-key", "", f"the field {key!r} stands twice in one object")
        out[key] = value
    return out


def _load(text) -> dict:
    def constant(name):
        raise Bad("json", "", f"{name} is not a JSON number")
    if not text.startswith("{"):
        raise Bad("wrapper", "", "the answer must be one JSON object and nothing else"
                  if text else "the JSON object is missing")
    try:
        value, end = json.JSONDecoder(object_pairs_hook=_pairs, parse_constant=constant).raw_decode(text)
        if text[end:].strip():
            raise Bad("wrapper", "", "there is more text after the first JSON object; send exactly one object")
        canon(value)   # lone surrogates and numbers beyond range have no canonical bytes
    except Bad:
        raise
    except json.JSONDecodeError as e:
        raise Bad("json", "", f"not valid JSON: {e.msg} at line {e.lineno} column {e.colno} of the object") from None
    except (ValueError, RecursionError):
        raise Bad("json", "", "not valid JSON: broken characters, a number out of range or too much nesting") from None
    return value


def _cut_text(answer) -> tuple:
    """(Markdown between the delimiter lines, the rest of the answer)."""
    opens = list(re.finditer(rf"(?m)^{OPEN}(\r?\n|\r?\Z)", answer))
    closes = list(re.finditer(rf"(?m)^{CLOSE}(?:\r?\n|\r?\Z)", answer))
    if len(opens) != 1 or len(closes) != 1 or opens[0].start() > closes[0].start():
        raise Bad("text-block", "/body/text", f"the text must stand between exactly one line {OPEN} and one later line "
                  f"{CLOSE}; found {len(opens)} and {len(closes)}. Neither line may occur inside the text")
    text = answer[opens[0].end():closes[0].start()]
    framing = "\r\n" if opens[0][1] == "\r\n" and text.endswith("\r\n") else "\n"
    return text.removesuffix(framing), answer[:opens[0].start()] + "\n" + answer[closes[0].end():]


def _sources(value, errs):
    ids = set()
    for i, row in enumerate(errs.rows(value, "", "sources")):
        p = _at("/sources", i)
        if errs.obj(row, p, ("id", "url", "date", "access", "finding")) is None:
            continue
        name = errs.text(row, p, "id")
        if name in ids:
            errs.add("duplicate-id", _at(p, "id"), f"the source id {name} is used twice")
        ids.add(name)
        for key in ("url", "date", "finding"):
            errs.text(row, p, key)
        errs.choice(row, p, "access", ACCESS)


def parse(raw: bytes, spec) -> dict:
    """The seat's answer as {"kind","view","body","sources","format_repair"}; `body` is not yet validated."""
    try:
        answer = raw.decode("utf-8")
    except UnicodeDecodeError as e:
        raise Bad("encoding", "", f"not valid UTF-8 at byte {e.start}") from None
    text = None
    if spec["kind"] in TEXT_KINDS:
        text, answer = _cut_text(answer)
    inner, how = _unwrap(answer)
    value, errs = _load(inner), _Errors()
    errs.obj(value, "", ("kind", "view", "body", "sources"))
    for key in ("kind", "view"):
        errs.choice(value, "", key, (spec[key],))
    body = value.get("body")
    if type(body) is not dict:
        errs.add("type", "/body", "must be an object")
    elif text is not None and "text" in body:
        errs.add("text-block", "/body/text", f"the text stands between {OPEN} and {CLOSE}; leave it out of the JSON")
    elif text is not None:
        body = {"text": text, **body}
    _sources(value, errs)
    errs.stop()
    return {"kind": value["kind"], "view": value["view"], "body": body, "sources": value["sources"],
            "format_repair": {"how": how, "raw_sha256": digest(raw)} if how else None}


# ---- format corrections: a resent answer may change the form, never a judgment ----

_WS = " \t\r\n"
_SCALAR = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?|true|false|null")
_START = '"{[-0123456789tfn'
_MISSING = object()


class _Cut(Exception):
    """No further token can be placed at a unique path."""


class _Salvage:
    """Read from the envelope root only. Keep even an open container's known
    children, including a key whose value is cut. Never resume at a nested '{'."""

    def __init__(self, text):
        self.s, self.i = text, 0
        self.shape, self.children, self.leaves, self.closed = {}, {}, {}, set()
        self.duplicate, self.unread, self.dups = None, set(), set()
        try:
            self.value(())
        except (_Cut, RecursionError, ValueError):
            pass

    def peek(self):
        while self.i < len(self.s) and self.s[self.i] in _WS:
            self.i += 1
        return self.s[self.i:self.i + 1]

    def value(self, path):
        c = self.peek()
        if c in ("{", "["):
            self.container(path, c)
        elif c == '"':
            self.leaves[path] = self.string()
        else:
            m = _SCALAR.match(self.s, self.i)
            if m:
                # At EOF "9" could be the start of "91". Whitespace or a
                # delimiter ends a number. A literal has an intrinsic end.
                if m.end() == len(self.s):
                    if c in "-0123456789":
                        raise _Cut
                elif self.s[m.end()] not in _WS + ',]}"[{':
                    m = None
            if m:
                self.i = m.end()
                self.leaves[path] = json.loads(m[0])
                return
            # A missing or malformed bare scalar can leave an unambiguous
            # separator. Preserve the later siblings, never guess its value
            # or resume through an unbalanced quote or container.
            gap = re.compile(r'[^",{}\[\]\\]*(?=[,}\]])').match(self.s, self.i)
            if not gap:
                raise _Cut
            self.unread.add(path)
            self.i = gap.end()

    def container(self, path, mark):
        obj = mark == "{"
        close, starts = ("}", '"') if obj else ("]", _START)
        self.shape[path] = dict if obj else list
        keys = self.children[path] = {}
        self.i += 1
        while obj and self.peek() == ",":
            self.i += 1  # an unambiguous empty member right after "{" (AC4 Blocker 4); arrays are never renumbered
        while (c := self.peek()) != close:
            if not c or c not in starts:
                raise _Cut
            key = self.string(key=True) if obj else len(keys)
            duplicate = key in keys
            if duplicate:
                self.duplicate = path + (key,)
                self.dups.add(path + (key,))
            keys[key] = None
            if obj:
                if self.peek() == ":":
                    self.i += 1
                elif not self.peek() or self.peek() not in _START:
                    raise _Cut
            if duplicate:
                # Keep the first value pinned. A complete duplicate can be
                # skipped without losing the paths of later siblings.
                self.peek()
                _, self.i = json.JSONDecoder().raw_decode(self.s, self.i)
            else:
                self.value(path + (key,))
            if self.peek() == ",":
                self.i += 1
                while obj and self.peek() == ",":
                    self.i += 1  # an empty delimiter between complete members; arrays are never renumbered
            # Otherwise allow only the closing mark or the unique start
            # of the next key/element (one missing comma).
        self.i += 1
        self.closed.add(path)

    def string(self, key=False):
        s, start = self.s, self.i
        self.i += 1
        # Literal line breaks and a paired, unescaped quotation inside
        # prose are recoverable. Never look through a possible separator.
        inner = []
        while self.i < len(s):
            j = self.i
            self.i += 1
            if s[j] == "\\":
                self.i += 1
            elif s[j] == '"':
                if not key and self.i < len(s) and s[self.i] not in _WS + ',]}":{[':
                    if not inner or len(inner) % 2:
                        inner.append(j)
                        continue
                if len(inner) % 2 and s[self.i:self.i + 1] == '"':
                    inner.append(j)
                    continue
                if len(inner) % 2:
                    raise _Cut
                token = s[start:self.i]
                if inner:
                    parts = [start, *inner, j + 1]
                    token = "\\".join(s[a:b] for a, b in zip(parts, parts[1:]))
                value = json.loads(token, strict=False)
                value.encode()
                return value
        raise _Cut


def _nullable(kind, path):
    """Only fields for which the body reader explicitly accepts absence and null."""
    p = tuple("*" if type(k) is int else k for k in path)
    if kind == "ballot":
        return p in (("body", "extras", "*", "item"), ("body", "extras", "*", "assumption"),
                     ("body", "nominations", "*", "assumption"))
    if kind == "merge":
        return (p[:-2] == ("body", "rows", "*") and p[-2] in ("before", "after")
                and p[-1] in ("dest", "implementation", "missing", "criterion"))
    if kind == "items":
        return (p in (("body", "gain"), ("body", "disagreement"), ("body", "issues", "*", "item"))
                or p[:-1] == ("body", "variants", "*", "findings", "*") and p[-1] in ("dest", "implementation"))
    return False


def _squeeze(text) -> str:
    return unicodedata.normalize("NFC", re.sub(r"[\s\\\"“”'`]+", "", text))


def _unframed_envelope(text):
    """After a delimiter error, keep an envelope outside the plan blocks.
    A missing close may leave it on its own line after the plan."""
    parts = re.split(rf"(?m)^({OPEN}|{CLOSE})\r?$", text)
    for i in range(0, len(parts), 2):
        if i and parts[i - 1] != CLOSE:
            continue
        inner, _ = _unwrap(parts[i])
        if inner.startswith("{") or re.match(_FENCE_OPEN, inner, re.I):
            return parts[i]
    start = re.search(r'(?m)^[ \t]*\{(?=\s*"(?:kind|view|body|sources)"\s*:)', parts[-1])
    return parts[-1][start.start():] if start else ""


def changed_fields(raw: bytes, kind: str, body: dict, *, sources=None, view=None) -> list | None:
    """Compare the strict resend before scrubbing. Return every known change,
    [] for an unchanged judgment, or None for an indeterminate replacement.
    A three-argument call omits source and view comparisons."""
    out, indeterminate = [], False

    def say(path, detail):
        out.append({"code": "changed", "pointer": _at("", *path),
                    "detail": detail + "; a format correction keeps every judgment of the first answer as it was"})

    try:
        text = raw.decode()
    except UnicodeDecodeError as exc:
        text = raw[:exc.start].decode()  # preserve the valid prefix, never insert replacement characters
    if text.startswith("\ufeff"):
        text = text[1:]  # recovery reads past one leading byte-order mark; parse() still refuses it
    if kind in TEXT_KINDS:
        try:
            plan, text = _cut_text(text)
        except Bad:
            indeterminate, text = True, _unframed_envelope(text)
        else:
            if type(body.get("text")) is not str or plan.encode() != body["text"].encode():
                say(("body", "text"), "the plan bytes changed")

    inner, wrapper = _unwrap(text)
    # Recovery alone can set aside a dangling fence. parse() still requires
    # a complete wrapper and exactly one object.
    inner = re.sub(r"\A" + _FENCE_OPEN, "", inner, flags=re.I).lstrip()
    if inner.startswith("\ufeff"):
        inner = inner[1:].lstrip()  # one byte-order mark at the fenced payload's start (AC4 Blocker 4)
    text = inner + (" " if wrapper or text.endswith(tuple(_WS)) else "")
    if not text.startswith("{"):
        return out or None
    got = _Salvage(text)
    tail = text[got.i:].strip()
    if (got.duplicate is not None or re.search(r'[}\]]\s*\{', tail)
            or () in got.closed and re.search(r'\{\s*["}]', tail)):
        indeterminate = True

    def walk(path, new):
        if path in got.dups and new is not _MISSING:
            # A duplicated key is ambiguous (indeterminate is set). Its first
            # value stays pinned unless the strict resend shows that it could
            # never stand there: another JSON type at a path without null.
            old = got.leaves[path] if path in got.leaves else _MISSING
            first = type(old) if path in got.leaves else got.shape.get(path)
            if first is not None and first is not type(new) and not (old is None and _nullable(kind, path)):
                return
        if new is _MISSING:
            if got.leaves.get(path, _MISSING) is not None or not _nullable(kind, path):
                say(path, "a field or list element was removed")
        elif path in got.leaves:
            old = got.leaves[path]
            if type(new) is not type(old) or old != new:
                say(path, "the value or its JSON type changed")
        elif path in got.shape:
            if type(new) is not got.shape[path]:
                say(path, "the container type changed")
                return
            old = got.children[path]
            now = new if type(new) is dict else dict(enumerate(new))
            for key in old:
                walk(path + (key,), now.get(key, _MISSING))
            if path in got.closed:
                for key in (k for k in now if k not in old):
                    if now[key] is not None or not _nullable(kind, path + (key,)):
                        say(path + (key,), "a field or list element was added")

    keys = got.children.get((), {})
    if not keys.keys() & {"body", "view", "sources", "kind"}:
        return out or None
    if kind in TEXT_KINDS and "text" in keys:
        indeterminate = True
        if ("text",) in got.leaves and got.leaves[("text",)] != body.get("text"):
            say(("body", "text"), "the plan in the envelope changed")
    if got.leaves.get(("kind",)) != kind or view is not None and got.leaves.get(("view",)) != view:
        indeterminate = True
    if sources is not None:
        if "sources" in keys:
            walk(("sources",), sources)
        elif () in got.closed and sources != []:
            say(("sources",), "sources were added to an answer without a source list")
        errs = _Errors()
        _sources({"sources": sources}, errs)
        for err in errs:
            say(_tokens(err["pointer"]), err["detail"])
    if got.shape.get(("body",)) is dict:
        if kind in TEXT_KINDS:
            if "text" in got.children[("body",)]:
                indeterminate = True  # compare a plan supplied inside the JSON too
            else:
                body = {k: v for k, v in body.items() if k != "text"}
        walk(("body",), body)
    if out or indeterminate or got.shape.get(("body",)) is not dict or ("body",) not in got.closed:
        return out or None
    if any(p[0] == "body" or p[0] == "sources" and sources is not None for p in got.unread if p):
        return None
    if sources is not None and ("sources",) not in got.closed and ("sources" in keys or () not in got.closed):
        # A trailing source list can be completed. No other unknown
        # judgment is covered by this exception.
        if got.shape.get(("sources",)) is not list or tail.strip(" \r\n\t]}"):
            return None
    return []


# ---- validated bodies ----

_NAME = (r"(?:(?<![A-Za-z0-9])(?:claude|anthropic|opus|fable|openai|chatgpt|gpt|codex|astra|google|gemini|deepmind|"
         r"antigravity|agy)(?![A-Za-z])|谷歌|〔名隐[0-9]+〕)")   # the last is a name that panel.Scrubber already hid
_PLAN = r"(?:方案|草案|提案|原稿|初稿|稿子|稿件|稿)"
_NAMED = re.compile(_NAME, re.I)
_GUESS = re.compile(rf"(?<![日资基])本家(?![电具庭居])|自家的?{_PLAN}"
                    rf"|(?:我|本席|本人)(?:自己)?(?:所?写|起草|提交)?的(?:那份|这份)?{_PLAN}"
                    rf"|(?:是|为|选|投|投给|支持|偏向)自己(?:所?写|起草)?的?{_PLAN}"
                    r"|\bmy (?:own )?(?:draft|plan|proposal)\b|\bI (?:wrote|drafted|authored)\b"
                    rf"|(?:作者|出自|手笔|文风|written by|authored by)[^。.;；!！?？\n]{{0,12}}{_NAME}"
                    rf"|{_NAME}[^。.;；!！?？\n]{{0,6}}(?:写的|所写|手笔|文风|(?:'s |’s )?(?:draft|style))", re.I)
_N_TEXT = ("action", "reason", "benefit", "conditions", "cost", "insertion", "test")
_N_FIELDS = ("doc", "item", "loc", "action", "advice", "reason", "benefit", "conditions", "cost", "insertion", "test",
             "combination", "assumption")


def validate(kind, body, ctx) -> dict:
    """The checked body with every loc resolved and every nullable field present; `body` is left as it is."""
    check = {"draft": _draft, "ballot": _ballot, "patch": _patch}.get(kind)
    if check is None:
        raise Bad("kind", "/kind", f"no such kind here: {kind}")
    errs = _Errors()
    out = check(body, ctx, errs)
    errs.stop()
    return out


def _draft(body, ctx, errs):
    out, seen = {}, {}
    if errs.obj(body, "/body", ("text", "basis", "conditions", "failure", "measures")) is None:
        return out
    for key in ("text", "basis", "conditions", "failure"):
        out[key] = errs.text(body, "/body", key)
    out["measures"] = []
    for i, row in enumerate(errs.rows(body, "/body", "measures", least=1)):
        p = _at("/body/measures", i)
        if errs.obj(row, p, ("action", "loc", "why", "conditions", "risk")) is None:
            continue
        new = {key: errs.text(row, p, key) for key in ("action", "why", "conditions", "risk")}
        new["loc"] = (errs.loc(row.get("loc"), {"self": out["text"]}, _at(p, "loc"), unique=True)
                      if out["text"] else None)
        out["measures"].append(new)
        if new["loc"] and new["action"]:
            key = new["loc"]["start"], new["loc"]["end"], new["action"]
            if key in seen:
                errs.add("duplicate-measure", p, f"the same passage and action as {seen[key]}")
            seen.setdefault(key, p)
    return out


def _ballot(body, ctx, errs):
    docs, items, common = ctx["docs"], ctx["items"], ctx.get("common") or {}
    if clash := sorted(set(docs) & set(common)):
        raise Bad("context", "", f"one name for a proposal and a common document: {', '.join(clash)}")
    cited = {**docs, **common}
    out = {"scores": [], "nominations": [], "extras": [], "none": {}}
    ranked = ctx.get("voting", RANKED if isinstance(body, dict) and "ranking" in body else LEGACY) == RANKED
    choice = "ranking" if ranked else "first"
    if errs.obj(body, "/body", ("scores", choice, "why", "nominations", "extras", "none")) is None:
        return out

    def reason(row, p, key):
        value = errs.text(row, p, key)
        for m in _NAMED.finditer(value or ""):   # a name the proposals use themselves is subject matter
            if not any(m[0].lower() in text.lower() for text in cited.values()):
                errs.add("author-guess", _at(p, key), f"names {m[0]}; argue from the proposal's content, not its author")
                return value
        if guess := _GUESS.search(value or ""):
            errs.add("author-guess", _at(p, key), f"guesses who wrote a proposal ({guess[0]}); argue from its content")
        return value

    sums = {}
    for i, row in enumerate(errs.rows(body, "/body", "scores")):
        p = _at("/body/scores", i)
        if errs.obj(row, p, ("doc", "parts", "total", "strongest", "defect", "refs")) is None:
            continue
        doc = errs.choice(row, p, "doc", docs)
        if doc in sums:
            errs.add("doc-twice", p, f"{doc} is scored twice; keep one row (null removes this one)")
        parts, total, good = row.get("parts"), row.get("total"), False
        if type(parts) is not list or len(parts) != len(ctx["rubric"]):
            errs.add("parts", _at(p, "parts"), f"must be a list of {len(ctx['rubric'])} whole numbers")
        else:
            wrong = [(n, rule["max"]) for n, (part, rule) in enumerate(zip(parts, ctx["rubric"]))
                     if type(part) is not int or not 0 <= part <= rule["max"]]
            for n, cap in wrong:
                errs.add("parts", _at(p, "parts", n), f"must be a whole number from 0 to {cap}")
            good = not wrong
        if type(total) is not int:
            errs.add("total", _at(p, "total"), "must be a whole number")
        elif good and total != sum(parts):
            errs.add("total", _at(p, "total"), f"parts add up to {sum(parts)}, total says {total}")
        if doc:
            sums.setdefault(doc, sum(parts) if good else None)
        out["scores"].append({"doc": doc, "parts": parts, "total": total,
                              "strongest": reason(row, p, "strongest"), "defect": reason(row, p, "defect"),
                              "refs": [errs.loc(ref, cited, _at(p, "refs", n), unique=False)
                                       for n, ref in enumerate(errs.rows(row, p, "refs", least=1))]})
    for doc in docs:
        if doc not in sums:
            errs.add("doc-missing", "/body/scores/-", f"no score row for {doc}; append it under this pointer, unless a row "
                     "named above is meant for it")
    if ranked:
        order = body.get("ranking")
        out["why"] = reason(body, "/body", "why")
        if not valid_order(order, docs):
            errs.add("ranking", "/body/ranking", "rank all three proposal codes once each, best to worst, without ties")
        elif None not in sums.values() and set(sums) == set(docs) and not descending(order, sums):
            errs.add("ranking", "/body/ranking", "rank higher rubric totals first and decide equal totals yourself")
        else:
            out["ranking"] = order
    else:
        out["first"], out["why"] = errs.choice(body, "/body", "first", docs), reason(body, "/body", "why")
        if out["first"] and len(sums) == len(docs) and None not in sums.values():
            best = [doc for doc in docs if sums[doc] == max(sums.values())]
            if out["first"] not in best:
                errs.add("first", "/body/first", f"{out['first']} has {sums[out['first']]}, but the highest total is "
                         f"{max(sums.values())} ({', '.join(best)}); name one with the highest total")

    none = body.get("none")
    if type(none) is not dict:
        errs.add("missing" if "none" not in body else "type", "/body/none", "must be an object {proposal: reason}")
        none = {}
    for doc in none:
        if doc not in docs:
            errs.add("choice", _at("/body/none", doc), f"must be one of {', '.join(docs)}")
        else:
            out["none"][doc] = errs.text(none, "/body/none", doc)
    places = {}
    for name, item in items.items():
        mode, spans = _spans(docs[item["doc"]], item["quote"])
        places[name] = spans[0] if len(spans) == 1 else None
    said, rated = {}, set()

    def once(key, advice, p):   # one measure, one advice; both rows are named, the seat decides which one is right
        at, before = said.setdefault(key, (p, advice))
        if advice and before and advice != before:
            errs.add("contradiction", at, f"{p} gives the same measure another advice ({before} here, {advice} there)")
            errs.add("contradiction", p, f"{at} gives the same measure another advice ({advice} here, {before} there)")

    for field in ("nominations", "extras"):
        for i, row in enumerate(errs.rows(body, "/body", field)):
            p = _at("/body", field, i)
            if errs.obj(row, p, _N_FIELDS) is None:
                continue
            doc, name = errs.choice(row, p, "doc", docs), None
            if field == "extras" and row.get("item") is not None:
                errs.add("item", _at(p, "item"), "an extra nomination has no item number; use null")
            elif field == "nominations" and (name := errs.choice(row, p, "item", items)):
                rated.add(name)
                if doc and items[name]["doc"] != doc:
                    errs.add("item", _at(p, "item"), f"{name} belongs to {items[name]['doc']}, not to {doc}")
            place = places.get(name)
            loc = errs.loc(row.get("loc"), {doc: docs[doc]}, _at(p, "loc"), unique=True, near=place) if doc else None
            new = {"doc": doc, "item": name, "loc": loc,
                   "advice": errs.choice(row, p, "advice", ADVICE[:3] if field == "extras" else ADVICE),
                   **{key: reason(row, p, key) if key == "reason" else errs.text(row, p, key) for key in _N_TEXT},
                   "combination": [errs.loc(ref, cited, _at(p, "combination", n), unique=True)
                                   for n, ref in enumerate(errs.rows(row, p, "combination"))],
                   "assumption": errs.text(row, p, "assumption", optional=True)}
            out[field].append(new)
            if name and doc in none and new["advice"] not in (None, SILENT):   # an extra may come from such a draft
                errs.add("none", _at("/body/none", doc), f"{doc} stands here as having no listed measure to nominate, but "
                         f"{p} says {new['advice']}; null removes this reason")
            if name and loc and place and items[name]["doc"] == doc:
                _one_measure(errs, p, name, new["action"], (loc["start"], loc["end"]), places, items)
            if name:
                once((*(place or (name,)), items[name]["doc"], items[name]["action"]), new["advice"], p)
            if name and new["combination"]:   # one row, one advice: a combination is never a vote for its parts
                errs.add("combination", _at(p, "combination"), f"this row gives advice on {name} alone; use [] here")
                errs.add("combination", "/body/extras/-", f"a combination is a measure of its own: if the one in {p} is "
                         "meant, append it here as its own row (item null) with its own advice and assumption")
                continue
            if loc is None or None in new["combination"]:
                continue
            if new["combination"]:
                sources = {(s["doc"], s["start"], s["end"]) for s in (loc, *new["combination"])}
                if len(sources) < 2:
                    errs.add("combination", _at(p, "combination"), "must cite a passage other than loc")
                if new["assumption"] is None and row.get("assumption") is None:
                    errs.add("combination", _at(p, "assumption"), "a combination must state its assumption")
                once((frozenset(sources), new["action"], new["assumption"]), new["advice"], p)
            elif not name:
                once((loc["start"], loc["end"], doc, new["action"]), new["advice"], p)
    for doc in docs:
        left = [name for name, item in items.items() if item["doc"] == doc and name not in rated]
        if left and doc not in none:
            errs.add("item-missing", "/body/nominations/-", f"no row for {', '.join(left)}; append each "
                     "under this pointer, unless a row named above is meant for it")
            if not any(row["doc"] == doc for row in out["nominations"] + out["extras"]):
                errs.add("item-missing", _at("/body/none", doc), f"or say here why {doc} has nothing to nominate")
    return out


def _one_measure(errs, p, name, action, span, places, items):
    """A numbered row whose passage stands only at other listed measures of its draft names two measures. The row's
    action settles it when it is the listed action of `name` word for word and of none of the others; otherwise the
    seat says which one it means, and the row counts for neither until then."""
    meet = lambda a, b: a[0] < b[1] and b[0] < a[1]
    others = [o for o, item in items.items() if o != name and item["doc"] == items[name]["doc"] and places.get(o)
              and meet(places[o], span)]
    if not others or meet(places[name], span):
        return
    said, act = _squeeze(action or ""), lambda n: items[n].get("action") or ""
    if said and said == _squeeze(act(name)) and all(said != _squeeze(act(o)) for o in others):
        return
    what = lambda n: f"{n} (“{act(n)}”)" if act(n) else n
    errs.add("item-passage", _at(p, "item"), f"this row names {what(name)}, but its quote stands at "
             f"{', '.join(map(what, others))}; set item to the measure you mean")
    errs.add("item-passage", _at(p, "loc"), f"this passage belongs to {', '.join(others)}, not to {name}; quote the "
             f"passage of {name}, or change item")


# ---- targeted corrections ----

def _patch(body, ctx, errs):
    if errs.obj(body, "/body", ("target", "changes")) is None:
        return body
    if type(body.get("target")) is not str or not re.fullmatch(r"[0-9a-f]{64}", body["target"]):
        errs.add("type", "/body/target", "must be the 64-digit hash named in the request")
    for i, row in enumerate(errs.rows(body, "/body", "changes", least=1)):
        p = _at("/body/changes", i)
        if errs.obj(row, p, ("pointer", "value")) is None:
            continue
        if type(row.get("pointer")) is not str or not re.fullmatch(r"(?:/(?:[^~/]|~[01])*)+", row["pointer"]):
            errs.add("type", _at(p, "pointer"), "must be a JSON Pointer such as /body/scores/1/total")
        if "value" not in row:
            errs.add("missing", _at(p, "value"), "must be given; null removes the place")
    return deepcopy(body)


def _tokens(pointer) -> tuple:
    return tuple(t.replace("~1", "/").replace("~0", "~") for t in pointer.split("/")[1:])


def _guard_lists(body, patched, allowed, errs):
    """A request for missing entries leaves the other judgments pinned, even
    if the patch replaces or reorders the entire list. Narrow requests still
    refer to the original indices."""
    def same(a, b, path):
        if path in allowed:
            return True
        if type(a) is not type(b):
            return False
        if type(a) is dict:
            return all(same(a.get(k, _MISSING), b.get(k, _MISSING), path + (k,)) for k in a.keys() | b.keys())
        if type(a) is list:
            return len(a) == len(b) and all(same(x, y, path + (str(i),)) for i, (x, y) in enumerate(zip(a, b)))
        return a == b

    def indexed(rows, key):
        index = {}
        for i, r in enumerate(rows if type(rows) is list else ()):
            if type(r) is dict and type(r.get(key)) is str:
                index.setdefault(r[key], []).append((str(i), r))
        return index

    def guard(path, old, new, key):
        if path not in allowed:
            return
        after = indexed(new, key)
        for ident, entries in indexed(old, key).items():
            # A malformed identity or duplicate may itself have been
            # requested for correction. Keep one original verdict per ID.
            keep = [(i, r) for i, r in entries if path + (i,) not in allowed and path + (i, key) not in allowed]
            if not keep:
                continue
            matches = after.get(ident, ())
            if len(matches) != 1 or not any(same(r, matches[0][1], path + (i,)) for i, r in keep):
                # The controller reuses this pointer as the next permission.
                # Never grant a retry permission to rewrite the protected row.
                errs.add("not-requested", _at("", *path), f"keep the existing entry for {ident} unchanged")

    guard(("body", "rows"), body.get("rows"), patched.get("rows"), "item")
    variants, replacements = body.get("variants"), patched.get("variants")
    # "/body/variants" asks only for a missing variant: keep every other one by doc.
    guard(("body", "variants"), variants, replacements, "doc")
    by_doc = indexed(replacements, "doc")
    for i, v in enumerate(variants if type(variants) is list else ()):
        if type(v) is not dict:
            continue
        path = ("body", "variants", str(i))
        doc = v.get("doc")
        if type(doc) is str and path + ("doc",) not in allowed:
            current = by_doc.get(doc, ())
            new = current[0][1] if len(current) == 1 else {}
        else:
            new = replacements[i] if type(replacements) is list and i < len(replacements) else None
        for field, key in (("hard", "id"), ("findings", "item")):
            guard(path + (field,), v.get(field), new.get(field) if type(new) is dict else None, key)


def apply_patch(body, patch_body, allowed_pointers) -> dict:
    """The body with only the requested places changed. Pointers start at the submission ("/body/..."), as in the
    errors the seat was sent, and mean places in the body the patch is bound to (target = digest(body)). "-" appends
    to a list; null removes a field or a list entry (an absent nullable field is null)."""
    patch_body, errs = validate("patch", patch_body, {}), _Errors()
    if patch_body["target"] != digest(body):
        errs.add("stale", "/body/target", "this correction is for another version of the answer")
    allowed, done, drop = [_tokens(p) for p in allowed_pointers], [], []
    root = {"body": deepcopy(body)}
    for i, change in enumerate(patch_body["changes"]):
        p, path, value = _at("/body/changes", i, "pointer"), _tokens(change["pointer"]), change["value"]
        if not any(path[:len(a)] == a for a in allowed):
            errs.add("not-requested", p, f"{change['pointer']} was not asked for; change only {', '.join(allowed_pointers)}")
            continue
        if any(path[:len(d)] == d or d[:len(path)] == path for d in done if not path[-1] == d[-1] == "-"):
            errs.add("overlap", p, f"{change['pointer']} is changed twice")
            continue
        done.append(path)
        place = root
        for token in path[:-1]:
            place = (place.get(token) if type(place) is dict
                     else place[int(token)] if type(place) is list and _index(token, place) else None)
        key = path[-1]
        if type(place) is list and key == "-" and value is not None:
            place.append(value)
        elif type(place) is list and _index(key, place) or type(place) is dict and (value is not None or key in place):
            key = int(key) if type(place) is list else key
            if value is None:
                drop.append((place, key))
            else:
                place[key] = value
        else:
            errs.add("no-place", p, f"there is no {change['pointer']} in the answer")
    if type(root.get("body")) is not dict or any(place is root for place, _ in drop):
        errs.add("type", "/body/changes", "the body must stay an object")
    errs.stop()
    for place, key in sorted(drop, key=lambda d: d[1] if type(d[0]) is list else 0, reverse=True):
        del place[key]
    _guard_lists(body, root["body"], set(allowed), errs)
    errs.stop()
    return root["body"]


def _index(token, place) -> bool:
    return re.fullmatch(r"0|[1-9][0-9]{0,8}", token) is not None and int(token) < len(place)


# ---- measures, anonymous maps ----

def _mid(draft, version, loc, action) -> str:
    return digest([draft, version, [loc["start"], loc["end"]], action])


def catalog(drafts) -> list:
    """Every measure of the frozen drafts, in order of draft id and place in the text."""
    ids = [d["id"] for d in drafts]
    if len(set(ids)) != len(ids):
        raise Bad("draft-twice", "/drafts", "a draft id stands twice")
    out = []
    for d in drafts:
        for m in d["body"]["measures"]:
            out.append({"mid": _mid(d["id"], d["version"], m["loc"], m["action"]), "draft": d["id"],
                        "version": d["version"],
                        "loc": {key: m["loc"][key] for key in ("start", "end", "line", "end_line", "quote")},
                        "action": m["action"], "why": m["why"], "conditions": m["conditions"], "risk": m["risk"],
                        "origin": d["family"]})
    return sorted(out, key=lambda m: (m["draft"], m["loc"]["start"], m["loc"]["end"], m["mid"]))


def make_map(inputs, permutation, labels) -> dict:
    """One reader's private codes. `permutation` and `labels` are drawn by the caller; each document's `mids` come in
    catalog order, which is the order of the text."""
    docs, errs = {d["id"]: d for d in inputs["docs"]}, _Errors()
    if len(docs) != len(inputs["docs"]) or sorted(permutation) != sorted(docs):
        errs.add("map", "/permutation", "must name every document once")
    if len(set(labels)) != len(labels) or len(labels) != len(permutation) or not all(
            type(x) is str and re.fullmatch(r"\w+", x) for x in labels):
        errs.add("map", "/labels", "must be one distinct plain word per document")
    mids = [mid for d in inputs["docs"] for mid in d["mids"]]
    if len(set(mids)) != len(mids):
        errs.add("map", "/docs", "a measure stands twice")
    errs.stop()
    return {"slot": inputs["slot"], "basis": inputs["basis"], "stage": inputs["stage"],
            "docs": dict(zip(labels, permutation)),
            "items": {f"{local}-{n}": mid for local, doc in zip(labels, permutation)
                      for n, mid in enumerate(docs[doc]["mids"], 1)},
            "order": list(labels),
            "copies": {local: digest(docs[doc]["text"]) for local, doc in zip(labels, permutation)}}


_DASH = "[-‐‑]"
_ALIAS = re.compile(_DASH)


def _aliases(mp, inverse=False):
    """One namespace on the page, two stable namespaces (draft and measure)."""
    names, ids = {}, {}
    for group in ("docs", "items", "extras"):
        for name, value in mp.get(group, {}).items():
            if not isinstance(name, str) or not name.strip() or not isinstance(value, str) or not value:
                raise Bad("recode", "", "a code and its stable id must be non-empty strings")
            code, target = _ALIAS.sub("-", name), (group == "docs", value)
            if (code in names or inverse and target in ids or code == "winner" and group != "docs"
                    or group == "docs" and re.fullmatch(r"NEW-[0-9]+", code)):
                raise Bad("recode", "", f"ambiguous alias or inverse for {name}")
            names[code], ids[target] = target, name
    return ids if inverse else names


def recode(text, src_map, dst_map) -> str:
    """Decode whole local tokens once, then emit their recipient aliases.
    Populate both maps (including extras and novelty aliases) before calling."""
    return _recoder(src_map, dst_map)(text)


def _recoder(src_map, dst_map):
    """Compile once per writer when translating a whole report."""
    names, target = _aliases(src_map), _aliases(dst_map, inverse=True)
    # Include a numeric suffix in the match even for a nonexistent item:
    # replacing only its document prefix could invent a real recipient item.
    # A recipient-only private token in the original would acquire a
    # meaning merely by being forwarded. Require a source binding too.
    reserved = {_ALIAS.sub("-", s) for s in target.values() if re.fullmatch(r"[A-Z]\d+|NEW[-‐‑]\d+", s)}
    tokens = sorted(names.keys() | reserved, key=lambda x: (-len(x), x))

    def spell(name):
        if name == "self" and name in src_map.get("docs", {}):
            # A bare document reference is distinct from self.attr,
            # (self), impl-self, and self-check. The outer matcher handles _.
            return rf"(?<![(.`])(?<!{_DASH})self(?![).`]|{_DASH})"
        return _DASH.join(re.escape(x) for x in name.split("-"))

    known = "|".join(spell(x) for x in tokens)
    numbered = rf"(?:NEW|winner|[A-Z]\d+){_DASH}E?[0-9]+"
    pattern = rf"(?:{known})(?:{_DASH}E?[0-9]+)?|{numbered}" if known else numbered

    def swap(m):
        code = _ALIAS.sub("-", m[0])
        if code == "winner":
            return m[0]
        new = target.get(names.get(code))
        if new is None:
            raise Bad("recode", "", f"no unambiguous reader mapping for {code}")
        return new
    matcher = re.compile(rf"(?<![A-Za-z0-9_])(?:{pattern})(?![A-Za-z0-9_]|{_DASH}E?[0-9])")
    return lambda text: matcher.sub(swap, text)


def decode(ballot, map) -> dict:
    """The ballot on draft ids and measure ids. The map may carry its own "hash". `doc` and `item` of a nomination keep
    the judge's own codes; a loc on a common document keeps that document's id."""
    body, errs = ballot["body"], _Errors()
    if ballot["map_hash"] != digest({key: map[key] for key in map if key != "hash"}):
        errs.add("map", "/map_hash", "the ballot was cast on another map")
    if ballot["basis"] != map["basis"]:
        errs.add("basis", "/basis", "the ballot was cast on another freeze than its map")
    if ballot["family"] not in FAMILIES:
        errs.add("family", "/family", f"must be one of {', '.join(FAMILIES)}")
    if ballot["status"] not in STATUSES:
        errs.add("status", "/status", f"must be one of {', '.join(STATUSES)}")
    if "ranking" in body and not valid_order(body["ranking"], map["docs"]):
        errs.add("ranking", "/body/ranking", "rank exactly the three proposal codes in this view")
    if sorted(row["doc"] for row in body["scores"]) != sorted(map["docs"]):
        errs.add("map", "/body/scores", "the scored proposals are not those of the map")
    for field in ("nominations", "extras"):
        for i, n in enumerate(body[field]):
            if n["doc"] not in map["docs"] or n["item"] is not None and (
                    n["item"] not in map["items"] or n["item"].rpartition("-")[0] != n["doc"]):
                errs.add("map", _at("/body", field, i), "this proposal or item is not in the map")
    errs.stop()

    def at(loc):
        return {**loc, "doc": map["docs"].get(loc["doc"], loc["doc"])}

    def nominated(rows):
        out = [{**n, "loc": at(n["loc"]), "combination": [at(c) for c in n["combination"]],
                "mid": map["items"][n["item"]] if n["item"] else None, "draft": map["docs"][n["doc"]]} for n in rows]
        return sorted(out, key=lambda n: (n["draft"], n["loc"]["start"], n["loc"]["end"], n["mid"] or "",
                                          canon({key: n[key] for key in n if key not in ("doc", "item")})))
    return {"hash": ballot["hash"], "family": ballot["family"], "basis": ballot["basis"], "status": ballot["status"],
            **({"ranking": [map["docs"][d] for d in body["ranking"]]} if "ranking" in body else {}),
            "first": map["docs"][body["ranking"][0] if "ranking" in body else body["first"]], "first_why": body["why"],
            "scores": {map["docs"][row["doc"]]: {"parts": list(row["parts"]), "total": row["total"],
                                                 "strongest": row["strongest"], "defect": row["defect"],
                                                 "refs": [at(ref) for ref in row["refs"]]} for row in body["scores"]},
            "nominations": nominated(body["nominations"]), "extras": nominated(body["extras"]),
            "none": {map["docs"][doc]: why for doc, why in body["none"].items()}}


# ---- counting ----

def _cast(ballots) -> dict:
    """{family: its one active ballot}; anything but one per family on one basis is refused."""
    active, errs = [b for b in ballots if b["status"] == "active"], _Errors()
    for family in FAMILIES:
        n = sum(b["family"] == family for b in active)
        if n != 1:
            errs.add("ballot-missing" if n == 0 else "ballot-twice", "/ballots", f"{family} has {n} active ballots, not 1")
    if len(active) != len(FAMILIES):
        errs.add("ballots", "/ballots", f"{len(active)} active ballots, not {len(FAMILIES)}")
    if len({b["basis"] for b in active}) > 1:
        errs.add("basis", "/ballots", "the ballots were cast on different freezes")
    errs.stop()
    return {family: next(b for b in active if b["family"] == family) for family in FAMILIES}


def valid_order(order, docs):
    return (type(order) is list and len(order) == len(docs) == 3
            and all(type(d) is str for d in order) and set(order) == set(docs))


def descending(order, totals):
    return all(totals[a] >= totals[b] for a, b in zip(order, order[1:]))


def tally(freeze, ballots) -> dict:
    """Count three complete rankings. A session frozen before the rule change retains its original tally."""
    method = freeze.get("voting", LEGACY)
    if method not in (RANKED, LEGACY):
        raise Bad("voting", "/freeze/voting", "unknown voting rule")
    cast, drafts, errs = _cast(ballots), freeze["drafts"], _Errors()
    if sorted(d["family"] for d in drafts.values()) != sorted(FAMILIES):
        errs.add("drafts", "/freeze/drafts", "must hold one draft of each family")
    for family, b in cast.items():
        if b["basis"] != freeze["hash"]:
            errs.add("basis", "/ballots", f"the ballot of {family} was cast on another freeze")
        totals = {d: row["total"] for d, row in b["scores"].items()}
        if sorted(totals) != sorted(drafts) or not all(
                type(row["total"]) is int and all(type(x) is int and x >= 0 for x in row["parts"])
                and sum(row["parts"]) == row["total"] <= 100 for row in b["scores"].values()):
            errs.add("scores", "/ballots", f"the ballot of {family} does not hold one whole-number total per draft")
        elif method == RANKED:
            order = b.get("ranking")
            if not valid_order(order, drafts) or not descending(order, totals) or b.get("first") != order[0]:
                errs.add("ranking", "/ballots", f"{family} needs a complete ranking consistent with its scores")
        elif "ranking" in b:
            errs.add("voting", "/ballots", "a ranked ballot cannot enter a legacy vote")
        elif totals.get(b["first"]) != max(totals.values()):
            errs.add("first", "/ballots", f"the first choice of {family} is not among its highest totals")
    errs.stop()
    first = {family: b["first"] for family, b in cast.items()}
    votes = {d: list(first.values()).count(d) for d in drafts}
    full = {d: sum(b["scores"][d]["total"] for b in cast.values()) for d in drafts}
    external = {d: full[d] - cast[drafts[d]["family"]]["scores"][d]["total"] for d in drafts}
    if method == RANKED:
        points = {d: sum(3 - b["ranking"].index(d) for b in cast.values()) for d in drafts}
        leaders = sorted(d for d in drafts if points[d] == max(points.values()))
        rows = [{"draft": d, "family": drafts[d]["family"], "points": points[d],
                 "rank": 1 + sum(x > points[d] for x in points.values()),
                 "votes": votes[d], "full": full[d], "external": external[d],
                 "full_rank": 1 + sum(x > full[d] for x in full.values()),
                 "external_rank": 1 + sum(x > external[d] for x in external.values())} for d in sorted(drafts)]
        # The external-score note is diagnostic. Its threshold cannot depend on an anonymous draft ID.
        best_external = max(external[d] for d in leaders)
        return {"voting": method, "status": "ranked" if len(leaders) == 1 else "tie",
                "leaders": leaders, "rows": rows, "first": first,
                "rank_changed": any(r["full_rank"] != r["external_rank"] for r in rows),
                "dissent": [d for d in sorted(drafts) if d not in leaders and external[d] >= best_external]}
    top = max(votes.values())
    decisive = votes if top > 1 else external
    leaders = sorted(d for d in drafts if decisive[d] == max(decisive.values()))
    rows = [{"draft": d, "family": drafts[d]["family"], "votes": votes[d], "full": full[d], "external": external[d],
             "rank": 1 + sum(x > full[d] for x in full.values()),
             "external_rank": 1 + sum(x > external[d] for x in external.values())} for d in sorted(drafts)]
    return {"status": {3: "unanimous", 2: "majority"}.get(top) or ("external" if len(leaders) == 1 else "tie"),
            "leaders": leaders, "rows": rows, "rank_changed": any(r["rank"] != r["external_rank"] for r in rows),
            "dissent": [d for d in sorted(drafts) if d not in leaders and external[d] >= external[leaders[0]]],
            "first": first}


def nominations(catalog, ballots) -> list:
    """Families per measure: listed measures first, then extras and combinations. A measure is one passage of one
    draft version with one action, so two judges who like different measures of a draft never add up."""
    cast, versions, rows = _cast(ballots), {m["draft"]: m["version"] for m in catalog}, {}

    def row(mid, draft, action, loc, listed, combination=()):
        return rows.setdefault(mid, {"mid": mid, "draft": draft, "action": action, "loc": loc, "listed": listed,
                                     "said": {}, "reasons": [], "combination": list(combination)})

    def say(r, family, n):
        if r["said"].setdefault(family, n["advice"]) != n["advice"]:
            raise Bad("contradiction", "/ballots", f"{family} gives one measure of {r['draft']} two different advices")
        why = {"family": family, **{key: n[key] for key in ("advice", "reason", "benefit", "conditions", "cost",
                                                            "insertion", "test", "assumption")}}
        if why not in r["reasons"]:
            r["reasons"].append(why)
    for m in catalog:
        row(m["mid"], m["draft"], m["action"],
            {"doc": m["draft"], **m["loc"], "mode": "exact", "ambiguous": False}, True)
    for family, b in cast.items():
        for n in b["nominations"] + b["extras"]:
            if n["draft"] not in versions or n["mid"] is not None and n["mid"] not in rows:
                raise Bad("measure", "/ballots", f"{family} nominates a measure that is not in this catalog")
            if n["mid"] is not None and n["combination"]:
                raise Bad("combination", "/ballots", f"{family} gives one row to a listed measure and a combination; "
                          "each needs its own row")
            if n["mid"] is not None:
                say(rows[n["mid"]], family, n)
            if n["combination"]:
                found = {(s["doc"], s["start"], s["end"]): s for s in (*n["combination"], n["loc"])}
                sources = [found[key] for key in sorted(found)]
                mid = digest(["combo", [[s["doc"], versions.get(s["doc"]), [s["start"], s["end"]]] for s in sources],
                              n["action"], n["assumption"]])
                home = next(s for s in sources if s["doc"] in versions)
                say(row(mid, home["doc"], n["action"], home, False, sources), family, n)
            elif n["mid"] is None:
                mid = _mid(n["draft"], versions[n["draft"]], n["loc"], n["action"])
                say(row(mid, n["draft"], n["action"], n["loc"], False), family, n)
    out = []
    for r in rows.values():
        said = r.pop("said")
        for key, advice in (("support", KEEP), ("trial", TRY), ("against", AGAINST)):
            r[key] = [family for family in FAMILIES if said.get(family) == advice]
        r["reasons"].sort(key=lambda x: (FAMILIES.index(x["family"]), canon(x)))
        r["priority"] = "priority" if len(r["support"]) > 1 else "test" if r["support"] or r["trial"] else "review"
        out.append(r)
    return sorted(out, key=lambda r: (not r["listed"], bool(r["combination"]), r["draft"], r["loc"]["start"],
                                      r["loc"]["end"], r["mid"]))


# ---- what a change turns into history ----

_CHECKS = {"items", "check", "selection", "delivery"}
_AFTER = {"merge": {"ledger", "pair", "compare"} | _CHECKS, "ledger": _CHECKS}
_AFTER["ballot"] = {"count", "merge"} | _AFTER["merge"]
_AFTER["draft"] = {"freeze", "catalog", "map", "ballot"} | _AFTER["ballot"]
_INPUT_EVENTS = {"question", "evidence", "rubric"}


def invalidate(state, event) -> dict:
    """Which artifacts become history and which slots work again. Artifact kinds: inputs under any other name, then
    draft | freeze | catalog | map | ballot | count | merge | ledger | pair | compare | items | check | selection |
    delivery; dependents (`deps`) always follow their source.

    An event on the question or the evidence redoes the drafts named in `targets`, or every draft that depends on the
    changed input when none is named; a rubric event redoes only drafts that are named. The other drafts are kept for
    the new freeze. `blind_restart` says that all three blind reviews start again because results had been seen."""
    kind, targets = event["type"], set(event["targets"])
    arts = {a["id"]: a for a in state["artifacts"]}
    active = {i for i, a in arts.items() if a["status"] == "active"}
    wanted = {"draft": {"draft"}, "structural": {"draft"}, "ballot": {"ballot"}, "merge": {"merge"}, "ledger": {"ledger"}}
    if kind not in wanted and kind not in _INPUT_EVENTS | {"format"}:
        raise Bad("event", "/type", f"unknown event {kind}")
    errs = _Errors()
    for i in sorted(targets):
        if i not in active:
            errs.add("target", "/targets", f"{i} is not an active artifact")
        elif kind in wanted and arts[i]["kind"] not in wanted[kind]:
            errs.add("target", "/targets", f"{i} is a {arts[i]['kind']}, not a {' or '.join(wanted[kind])}")
        elif kind in _INPUT_EVENTS and arts[i]["kind"] in _AFTER["draft"]:
            errs.add("target", "/targets", f"{i} is a {arts[i]['kind']}, not an input or a draft")
    if not targets:
        errs.add("target", "/targets", "names nothing")
    errs.stop()

    def followers(ids, spared=frozenset()):
        found, grew = set(ids), True
        while grew:
            new = {i for i, a in arts.items() if i not in found and i not in spared and found & set(a["deps"])}
            grew = bool(new)
            found |= new
        return found

    phase, epoch, restart = state["phase"], state["epoch"], False
    if kind == "format":
        retire = set()
    elif kind in ("draft", "structural") or kind in _INPUT_EVENTS:
        phase, epoch = "draft", epoch + 1
        drafts = {i for i in active if arts[i]["kind"] == "draft"}
        redone = drafts & targets
        if not redone and kind != "rubric":
            redone = drafts & followers(targets)
        retire = followers(targets | redone, drafts - redone) | {i for i in active if arts[i]["kind"] in _AFTER["draft"]}
    else:
        phase = "review" if kind == "ballot" else "merge"
        if kind == "ballot":
            if restart := bool(state["disclosed"]):
                targets = {i for i in active if arts[i]["kind"] == "ballot"}
            targets |= {d for i in targets for d in arts[i]["deps"] if d in arts and arts[d]["kind"] == "map"}
        # the comparison was sealed before the ledger was seen and stands as long as the pair of texts does
        spared = {i for i in active if kind == "ledger" and arts[i]["kind"] in ("pair", "compare")}
        retire = followers(targets, spared) | {i for i in active if arts[i]["kind"] in _AFTER[kind]}
    retire &= active
    return {"phase": phase, "epoch": epoch, "retire": sorted(retire), "keep": sorted(active - retire),
            "redo": sorted({arts[i]["slot"] for i in retire if arts[i]["slot"]}), "blind_restart": restart}
