# LLMPanelist protocol v3

LLMPanelist runs a panel with three families named `anthropic`, `openai` and `google`. The host routes the work and reports the evidence. The scripts choose the outcome using the frozen rubric and the ballots.

## Quick start

Use Python 3.10+ on macOS or Linux. From the repository root, run the following commands with a new session directory. The scripted example requires no credentials or network access.

```sh
python3 scripts/panel.py demo sessions/demo
python3 scripts/panel.py verify sessions/demo
cat sessions/demo/results/summary.md
```

For a real panel, prepare a UTF-8 Markdown question with one bullet per requirement under `## Hard constraints`. Give each family the same evidence. File names are replaced with IDs such as `evidence/E1.txt`. The card and evidence still contain their original subject matter. Check them before sending.

```sh
python3 scripts/panel.py init sessions/work --question examples/question.md --language English
python3 scripts/panel.py status sessions/work
python3 scripts/panel.py packet sessions/work author-1 > sessions/packet.json
# Send just this packet to the indicated family in a fresh context.
# Save its verbatim response to sessions/answer.txt.
python3 scripts/panel.py submit sessions/work author-1 sessions/answer.txt
```

Repeat for the pending slots. Use a fresh file for each answer. Reissuing a pending packet preserves its view ID. Use `--evidence FILE` repeatedly at initialization. The optional `--kind` selects a [task type](panel-kinds.md). Use `--keep-term WORD` for a model name that is part of the subject. The default answer language and report headings are Chinese. `--language` changes the requested prose language. Fixed labels and report headings stay in Chinese.

## Decisions

1. Three authors independently write proposals. Each indexes its key actions and quotes their precise locations. The host freezes the texts and their hashes.
2. Each family sees all three proposals in a fresh order with its own private aliases. It scores each plan and returns a strict best-to-worst ranking. Higher rubric totals come first. Each judge orders any equal totals and explains the choice. The five default maxima are 35 for fit, 25 for facts and reasoning, 20 for execution and tests, 15 for innovation and adaptability, and 5 for cost and complexity. An optional `--rubric FILE` takes a JSON array of five objects like `{"criterion":"Fit","max":35}` with positive integer maxima totaling 100.
3. Each judge awards 3 points for first place, 2 for second and 1 for third. Each proposal receives 3 to 9 points and the combined sum is 18. Highest total wins. Equal leaders stay tied, regardless of first-place counts or rubric averages. A tie produces a report and the proposals. Sessions started before this change retain the first-choice rule.
4. The winning family merges the proposals. Actions with two supporters need adoption or a concrete explanation. A single endorsement or trial nomination calls for a test. The ledger tracks what the original and the merge each contain.
5. Each other family compares X and Y without seeing the change ledger. Its comparison is sealed before a second packet reveals the edits and asks for item-level checks. A material defect can trigger one repair followed by two new checks. The selection can retain the original, accept the merge, report branches or leave the decision unresolved.

The [role templates](packets/panel-v3.md) define the response formats. Keep the text delimiters, JSON keys and fixed values as shown. The controller checks the view ID, score totals, quote locations, item coverage and seals. A format correction belongs to the same family. Accepted work is retained.

## Automated dispatch

The optional `scripts/chat_adapter.py` sends one request per packet to a trusted chat-completions gateway. Configure the following environment variables outside the repository. Only use a provider authorized for the complete contents of your panel. The gateway can associate requests with your account and may charge for them.

| Variable | Value |
| --- | --- |
| `PANEL_CHAT_URL` | Full HTTPS chat-completions endpoint, including the path |
| `PANEL_CHAT_KEY` | Bearer credential provided by your secret manager |
| `PANEL_MODEL_ANTHROPIC` | Gateway identifier for the Anthropic model |
| `PANEL_MODEL_OPENAI` | Gateway identifier for the OpenAI model |
| `PANEL_MODEL_GOOGLE` | Gateway identifier for the Google model |

```sh
python3 scripts/panel.py run sessions/work --adapter scripts/chat_adapter.py --max-calls 11
python3 scripts/panel.py verify sessions/work
```

The adapter sends a system message with the role instructions and a user message with the files. It expects plain text in `choices[0].message.content`. Check the model context and output limits. The adapter supplies no tools or earlier conversation. It cannot verify which model the gateway used.

Alternatively, supply a trusted Python file via `--adapter`. The host invokes it as `python3 ADAPTER FAMILY STAGE`, with a fresh temporary working directory and inherited environment. It receives one UTF-8 JSON object on stdin with `instructions` and `files` (a mapping of file ID to text). Write only the raw response to stdout. Stages are `draft`, `ballot`, `merge`, `compare`, `items`, `patch` and `resubmit`. Exit nonzero on failure. An adapter runs with the host account's privileges. Inspect it before use and keep credentials out of its output.

A full, unrepaired course uses 11 calls across nine roles because each checker answers twice. The call budget is per invocation. An early tie ends after six answers. Exit 0 indicates a completed command, 1 a spent call budget with work remaining, and 2 a refusal or error. Inspect `status` before resuming `run`. A provider timeout can leave an unanswered request that has already incurred a charge.

## Results and limits

Keep the session private. Its `host/` directory contains the unmasked routing, submissions and history. Only distribute the current packet to a model, never the directory. Start a fresh session for changed inputs. The portable host depends on its operator for family identity, independent contexts and access control. It checks the internal consistency of the records and does not authenticate the model or independently verify the truth of its statements.

Read `results/summary.md` and `record.json` first. A single cleared plan is in `final-plan.md`. Look for named alternatives when the decision branches. Keep `unaccepted-*.md` distinct from deliverable plans. A tie yields only the summary, the record and the drafts. Run `verify` after completion to check the event chain and recompute the delivered files against the saved panel.
