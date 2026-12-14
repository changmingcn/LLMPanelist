---
name: llmpanelist
description: Run a three-family LLM panel (会商) for a decision, plan or draft. Use when the user requests independent proposals, anonymous scoring, a measure-by-measure merge and two independent checks.
---

# LLMPanelist

Act as the host. The three model families propose, vote, merge and check. The controller awards 3, 2 and 1 points per ranking and adds all three ballots. Preserve tied leaders and dissent. Keep your own recommendations separate from the panel record.

## Start

1. Write a UTF-8 Markdown question card with the requested deliverable, evidence standard and scope. Put one testable bullet per constraint under `## Hard constraints` or `## 硬约束`.
2. Choose a fresh private directory outside the repository. From the skill directory, run `python3 scripts/panel.py init DIR --question CARD`. Add `--evidence FILE` once per approved text file. Choose `--kind` from [the task types](references/panel-kinds.md). Check the printed H numbers against the card. Start a new directory if the inputs change.
3. Confirm that the supplied material can be shared with all three model families. Keep credentials, personal records and unrelated workspace data out of the card and files. Use only an authorized model route and budget. For an offline demonstration run `python3 scripts/panel.py demo NEW_DIR` and identify the answers as scripted.

## Dispatch

Run `python3 scripts/panel.py status DIR` for the pending slots and required families. Each packet belongs in a fresh conversation with the indicated family. Give the model only the packet. Never expose the host directory, routing table, previous conversations or other packets. The host cannot verify the provider's identity or isolate a model that has workspace tools.

- For manual dispatch, run `python3 scripts/panel.py packet DIR SLOT > packet.json`. Send the contents unchanged. Save the raw answer as UTF-8 and run `python3 scripts/panel.py submit DIR SLOT answer.txt`. Repeat from status. A checker first returns a blind comparison. The next packet for that slot contains the item ledger.
- For a trusted configured adapter, run `python3 scripts/panel.py run DIR --adapter PATH --max-calls 11`. Read [the adapter contract](references/panel-v3.md) for setup and cost boundaries. Stop on a rejected answer, check status and request only the indicated correction from that family. Keep accepted work.
- If a family is unavailable, report the open slot and preserve the session. Never fill its place with another family's reply or a simulated vote.

## Report

Run `python3 scripts/panel.py verify DIR`. Read `DIR/results/summary.md`, the decision in `record.json` and the corresponding plan files. State the vote outcome, what survived from each proposal, the two checks, any unresolved issues and which version was cleared. On a tie, report the tied options. Keep unaccepted candidates clearly marked. Treat usage, cost and model identity as unknown unless measured independently.
