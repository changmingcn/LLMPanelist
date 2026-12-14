"""Atomic state writes, identity masking and question contracts for panel v3."""
from __future__ import annotations

import datetime as dt
import os
from pathlib import Path
import re
import tempfile

MASK = "〔名隐{}〕"
TOKEN_RE = re.compile(r"[A-Za-z0-9]+(?:[-._][A-Za-z0-9]+)*")
ALPHA_RE = re.compile(r"[A-Za-z]+")
CAMEL_RE = re.compile(r"[A-Z]+(?=s?(?![a-z]))|[A-Z]?[a-z]+")   # ChatGPTs -> Chat, GPT, s

EXTRA_RESIDUE_RE = re.compile(r"scope\s*=[^\n]{0,60}?seat\s*:\s*[^\s|]*"
                              r"|(?<![A-Za-z0-9])(?P<card>panelists?)(?![A-Za-z0-9])", re.I)

class Refusal(Exception):
    """A refusal: exit 2, one line on stderr."""


# ------------------------------------------------------------------ helpers

def now_utc() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sync_directory(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_atomic(path: Path, text: str | bytes, *, durable=False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(text if isinstance(text, bytes) else text.encode("utf-8"))
            if durable:
                fh.flush()
                os.fsync(fh.fileno())
        os.replace(tmp, path)
        if durable:
            sync_directory(path.parent)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise

def fold(name: str) -> str:
    return " ".join(name.split()).lower()


class Scrubber:
    """Names out, case-insensitive. A name that is an ASCII id (letters, digits, - . _) hits a whole token: the
    token is replaced whole when the name appears in it as a joined part, as a letter run glued to digits (gpt4o) or
    as a CamelCase part (ChatGPT), plural s allowed; a name glued to letters (solution, carbonate) stays. Any other
    name (spaces, non-ASCII) is replaced as a phrase first, longest first. Each distinct hit (case-folded) gets a
    numbered placeholder 〔名隐N〕 from `placeholders` (the panel's map, extended in place), so "retain X, reject Y"
    stays two names. keep: shared paths (the task dir, evidence) left whole, so a cited path still opens; they say
    nothing about which seat wrote the text. terms: the panel's keep terms (research subjects), dropped from the
    names and left alone wherever they stand as a word. The residue check reads the same list (it is not an
    independent check) plus seat-scope tails and the card name."""

    def __init__(self, names: list, keep: list = (), terms: list = (), placeholders: dict | None = None,
                 authors=()):
        keep = sorted({k for k in keep if k}, key=lambda k: -len(k))
        self.keep_re = re.compile("|".join(map(re.escape, keep))) if keep else None
        terms = sorted({t.strip() for t in terms if isinstance(t, str) and t.strip()}, key=lambda t: -len(t))
        self.term_re = (re.compile(r"(?<![A-Za-z0-9])(?<![A-Za-z0-9][-._])(?:"
                                   + "|".join(r"\s+".join(map(re.escape, t.split())) for t in terms)
                                   + r")(?![A-Za-z0-9])(?![-._][A-Za-z0-9])", re.I) if terms else None)
        kept = {fold(t) for t in terms}
        self.kept_cards = {re.sub(r"s$", "", t) for t in kept}   # the card-name residue check reads it, plural aside
        self.names = sorted({n for n in names if fold(n) not in kept}, key=lambda n: (-len(n), n.lower()))
        self.lower = {n.lower() for n in self.names}
        tokenish = [n for n in self.names if TOKEN_RE.fullmatch(n)]
        phrases = [n for n in self.names if not TOKEN_RE.fullmatch(n)]
        self.phrase_re = (re.compile("|".join(r"\s+".join(map(re.escape, p.split())) for p in phrases), re.I)
                          if phrases else None)
        self.inner_re = (re.compile(r"(?<![A-Za-z0-9])(?:" + "|".join(map(re.escape, tokenish))
                                    + r")s?(?![A-Za-z0-9])", re.I) if tokenish else None)
        self.placeholders = placeholders if placeholders is not None else {}
        self.counts = {}   # placeholder -> replacements made by this scrubber
        names_pat = "|".join(map(re.escape, sorted(names, key=len, reverse=True)))
        codes_pat = "|".join(map(re.escape, authors))
        self.byline = (re.compile(rf"(?P<intro>\bI am\s+|\bmy (?:model|engine) is\s+|我的(?:模型|引擎)是\s*|"
                                  rf"我是\s*|\b(?:written|authored) by\s+|(?:\bauthor|作者)\s*[:：]\s*|"
                                  rf"(?<![A-Za-z0-9])(?:方案|proposal\s+)?(?:{codes_pat})\s*[=:：＝]\s*)"
                                  rf"(?P<author>{names_pat})(?![a-z0-9_-])", re.I)
                       if codes_pat and names_pat else None)

    def _hit_piece(self, piece: str) -> bool:
        p = piece.lower()
        return p in self.lower or (len(p) > 2 and p.endswith("s") and p[:-1] in self.lower)

    def token_hit(self, token: str) -> bool:
        if self.inner_re and self.inner_re.search(token):
            return True
        for run in ALPHA_RE.findall(token):
            if self._hit_piece(run) or any(self._hit_piece(c) for c in CAMEL_RE.findall(run)):
                return True
        return False

    def _shield(self, text: str) -> tuple:
        saved = []

        def stash(m):
            saved.append(m.group(0))
            return f"\x00{len(saved) - 1}\x00"
        for rx in (self.keep_re, self.term_re):
            if rx:
                text = rx.sub(stash, text)
        return text, saved

    def placeholder(self, name: str) -> str:
        key = fold(name)
        if key not in self.placeholders:
            self.placeholders[key] = max(self.placeholders.values(), default=0) + 1
        mask = MASK.format(self.placeholders[key])
        self.counts[mask] = self.counts.get(mask, 0) + 1
        return mask

    def scrub(self, text: str) -> tuple:
        count = 0
        if self.byline:
            text, count = self.byline.subn(lambda m: m["intro"] + self.placeholder(m["author"]), text)
        text, saved = self._shield(text)

        def phrase(m):
            nonlocal count
            count += 1
            saved.append(self.placeholder(m.group(0)))   # stashed: the token pass never reads a placeholder
            return f"\x00{len(saved) - 1}\x00"

        def repl(m):
            nonlocal count
            if self.token_hit(m.group(0)):
                count += 1
                return self.placeholder(m.group(0))
            return m.group(0)

        if self.phrase_re:
            text = self.phrase_re.sub(phrase, text)
        text = TOKEN_RE.sub(repl, text)
        return re.sub(r"\x00(\d+)\x00", lambda m: saved[int(m.group(1))], text), count

    def hits(self, text: str) -> list:
        """The listed names left in text (shared paths and keep terms aside), in order, once each (case-folded)."""
        text, _ = self._shield(text)
        found = [m.group(0) for m in self.phrase_re.finditer(text)] if self.phrase_re else []
        found += [m.group(0) for m in TOKEN_RE.finditer(text) if self.token_hit(m.group(0))]
        out = {}
        for f in found:
            out.setdefault(fold(f), f)
        return list(out.values())

    def residue(self, text: str) -> list:
        """hits() plus seat-scope tails (scope=…seat:…) and the word panelist. The card name kept as a term (a
        question about the panel tooling) is no residue, also where the term shield stops: a file name
        (agents/panelist.md) or a joined id (architect_panelist)."""
        found = self.hits(text)
        if self.byline:
            found += [m[0] for m in self.byline.finditer(text)]
        shielded, _ = self._shield(text)
        found += [m.group(0) for m in EXTRA_RESIDUE_RE.finditer(shielded)
                  if not (m.group("card") and re.sub(r"s$", "", fold(m.group("card"))) in self.kept_cards)]
        return list(dict.fromkeys(found))

def blind_text(scrubber, text, what, *, exact=False):
    """Check the bytes about to become visible. Evidence and executable records must remain reproducible."""
    if "\x00" in text:
        raise Refusal(f"{what} contains non-text bytes")
    clean, count = scrubber.scrub(text)
    if scrubber.residue(clean) or (exact and count):
        raise Refusal(f"{what} contains identifying residue; supply a blind version before publication")
    return clean

QUESTION_KINDS = ("design", "research", "plan", "assessment", "writing", "investment")

def question_contract(kind):
    path = Path(__file__).resolve().parents[1] / "references/panel-kinds.md"
    for line in path.read_text(encoding="utf-8").splitlines():
        cells = md_cells(line)
        if len(cells) == 4 and cells[0] == kind:
            return {"acceptance": cells[1], "closing": cells[2], "scores": cells[3].split(", ")}
    raise Refusal(f"{path}: missing acceptance criteria and closing section for {kind}")

CELL_SPLIT_RE = re.compile(r"(?<!\\)\|")

def md_cells(line: str) -> list:
    s = line.strip()
    s = s[1:] if s.startswith("|") else s
    s = s[:-1] if s.endswith("|") and not s.endswith("\\|") else s
    return [c.strip().replace("\\|", "|").strip("*`").strip() for c in CELL_SPLIT_RE.split(s)]
