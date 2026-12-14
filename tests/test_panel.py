"""Exercise the public host and its actual subprocess boundary without contacting any models."""
from pathlib import Path
import json
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / folder) for folder in ("scripts", "examples")]
import chat_adapter
import panel
import panel_v3 as core
import panel_v3_vote as vote
import scripted


def cli(*args, code=0):
    out = subprocess.run([sys.executable, str(ROOT / "scripts/panel.py"), *args],
                         capture_output=True, text=True, cwd=ROOT)
    assert out.returncode == code, out.stdout + out.stderr
    return out.stdout


def new(tmp_path):
    folder = tmp_path / "private panel"
    cli("init", folder, "--question", ROOT / "examples/question.md")
    return core.Session(folder)


def test_demo_verification_and_tampering(tmp_path):
    folder = tmp_path / "demo"
    cli("demo", folder)
    assert "verified" in cli("verify", folder)
    results = folder / "results"
    assert "离线演示" in (results / "summary.md").read_text()
    assert "吸收 边界检查" in (results / "final-plan.md").read_text()
    cli("demo", folder, code=2)
    (results / "scores.md").write_text("changed")
    cli("verify", folder, code=2)


@pytest.mark.parametrize("tie", [True, False])
def test_blind_packets_and_tie(tmp_path, tie):
    session = new(tmp_path)
    maps = []
    stages = []
    while True:
        state = panel.advance(session)
        if state["delivered"]:
            break
        slot, s = next(iter(core.open_work(state).items()))
        stage = panel.stage(s)
        stages.append(stage)
        raw = panel.issue(session, state, slot)
        assert raw == panel.issue(session, session.store.load(), slot)
        packet = json.loads(raw)
        assert set(packet) == {"instructions", "files"}
        assert "{{" not in packet["instructions"]
        assert all(f not in raw.decode().lower() for f in vote.FAMILIES)
        assert not any(name.startswith("b/") for name in packet["files"]) or stage == "items"
        if stage == "ballot":
            codes = {k for k in packet["files"] if k.startswith("plan/")}
            assert len(codes) == 6 and all(codes.isdisjoint(old) for old in maps)
            maps.append(codes)
        reply = scripted.respond(s["family"], stage, packet, tie=tie)
        if stage == "compare":
            assert "b/ledger.md" not in packet["files"]
            with pytest.raises(panel.Refusal):
                panel.submit(session, state, slot, reply.replace(s["view"].encode(), b"wrong"))
        if stage == "items":
            assert core.eligible_seal(session, state, slot)
            assert "b/ledger.md" in packet["files"]
            assert s["receipt"] in packet["files"]["b/instructions.md"]
        panel.submit(session, state, slot, reply)
        if stage != "compare":
            with pytest.raises(panel.Refusal):
                panel.submit(session, state, slot, reply)
    assert stages.count("ballot") == 3 and len(stages) == (6 if tie else 11)
    assert (state["disposition"] == "tie") == tie
    assert (session.dir / "results/final-plan.md").exists() != tie
    panel.verify(session, state)


def test_manual_roundtrip_and_budget(tmp_path):
    session = new(tmp_path)
    folder = session.dir
    slot = "author-1"
    family = session.store.load()["slots"][slot]["family"]
    packet = json.loads(cli("packet", folder, slot))
    answer = tmp_path / "answer.txt"
    answer.write_bytes(scripted.respond(family, "draft", packet))
    cli("submit", folder, slot, answer)
    cli("submit", folder, slot, answer, code=2)
    adapter = ROOT / "examples/scripted.py"
    cli("run", folder, "--adapter", adapter, "--max-calls", "2", code=1)
    assert "phase=review" in cli("status", folder)
    cli("run", folder, "--adapter", adapter, "--max-calls", "8")
    cli("verify", folder)
    assert len(session.store.load()["jobs"]) == 11


def test_invalid_answer_gets_private_correction(tmp_path):
    session = new(tmp_path)
    slot = "author-1"
    state = session.store.load()
    packet = json.loads(panel.issue(session, state, slot))
    family = state["slots"][slot]["family"]
    reply = scripted.respond(family, "draft", packet)
    with pytest.raises(vote.Bad):
        panel.submit(session, state, slot, b"unreadable")
    state = session.store.load()
    packet = json.loads(panel.issue(session, state, slot))
    assert packet["files"]["own/answer.md"] == "unreadable"
    panel.submit(session, state, slot, reply)
    assert session.store.load()["slots"][slot]["state"] == "sealed"


def test_identity_masking_and_evidence(tmp_path):
    card = tmp_path / "card.md"
    card.write_text("Claude and Gemini.\n## Hard constraints\n- Read both rows\n")
    evidence = tmp_path / "confidential-name.txt"
    evidence.write_text("A 1\nB 2\n")
    folder = tmp_path / "panel"
    cli("init", folder, "--question", card, "--evidence", evidence)
    evidence.write_text("new values")
    text = cli("packet", folder, "author-1")
    assert "Claude" not in text and "Gemini" not in text
    assert str(tmp_path) not in text and evidence.name not in text
    assert json.loads(text)["files"]["evidence/E1.txt"] == "A 1\nB 2\n"


def test_gateway_is_stateless_and_requires_configuration(monkeypatch):
    calls = []
    class Gateway:
        status = 200

        def __init__(self, host, port, timeout):
            assert host == "example.org"

        def request(self, method, path, body, headers):
            assert method == "POST" and path == "/v1/chat/completions"
            calls.append(json.loads(body))

        def getresponse(self):
            return self

        def read(self):
            return b'{"choices":[{"message":{"content":"example"}}]}'

        def close(self):
            pass

    monkeypatch.setattr(chat_adapter.http.client, "HTTPSConnection", Gateway)
    packet = {"instructions": "role", "files": {"question.md": "question"}}
    monkeypatch.setenv("PANEL_CHAT_KEY", "unused")
    for f in vote.FAMILIES:
        monkeypatch.setenv("PANEL_MODEL_" + f.upper(), "model-" + f)
    for url in ["http://example.org/path", "https://example.org", "https://example.org/path?a=b"]:
        monkeypatch.setenv("PANEL_CHAT_URL", url)
        with pytest.raises(ValueError):
            chat_adapter.complete("openai", packet)
    assert not calls
    monkeypatch.setenv("PANEL_CHAT_URL", "https://example.org/v1/chat/completions")
    for f in vote.FAMILIES:
        assert chat_adapter.complete(f, packet) == "example"
        assert calls[-1]["model"] == "model-" + f
        assert len(calls[-1]["messages"]) == 2
