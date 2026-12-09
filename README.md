# CHS take-home (AIL-2611)

- **Part A:** a WhatsApp service-ticket assistant (a command-line simulator), with a step where the dispatcher approves the visit.
- **Part B:** a morning triage of BTU-meter flags, with a human review step.
- **Optional deep-dive:** [`SYSTEM_DESIGN.md`](SYSTEM_DESIGN.md) covers the production architecture, security, evals and cost.

You need Python 3.11+ and [uv](https://docs.astral.sh/uv/). **No API key is needed.** To see the AI path with scripted answers, run `export LLM_MODE=mock` first (see [AI modes](#ai-modes)). For the recorded demo, see [Demo, step by step](#demo-step-by-step).

## Run Part A (5 commands)

```bash
uv sync
uv run chs scenarios                      # the 7 sample conversations (or: chs scenarios S4 S7)
uv run chs dispatch list                  # the dispatcher's queue
uv run chs dispatch approve WA-261130-004 --time "Tue 1 Dec, 09:00-11:00" --by Asha
uv run chs chat --phone +971500000105     # chat as a customer: text, /voice FILE, /image FILE, /end
```

- **Ticket IDs:** use the IDs that `chs scenarios` printed.
- **Out of hours:** add `--now 2026-11-28T22:00` to `scenarios` or `chat`.
- **Unknown senders:** `--callback-verified` approves one after the dispatcher has phoned them.
- **Outputs, in `runs/`:**
  - `logs/*.jsonl`: every message, tool call, AI call, guard decision and ticket;
  - `chs.db`: the queue and the outbox (`chs dispatch show ID`, `chs dispatch outbox`);
  - `scenarios/S*.json`: each conversation and its ticket.

## Run Part B (3 commands)

```bash
uv sync
uv run chs triage                         # or: uv run chs triage path/to/another_night_folder
uv run chs review --by Asha               # approve, edit or reject each draft work order
```

**Outputs, in `out/<night>/`:**

- `summary.md`: the morning summary, for a person to read;
- `work_orders.json`: the drafts and the review decisions;
- `triage.json`: every fact and number behind the drafts;
- `approved.md`: the approved work orders, grouped by recipient.

Nothing is sent.

## Demo, step by step

This is the order of the recorded demo. Run step 0 once. Every command here was run in mock mode.

**0. Set up**

```bash
export LLM_MODE=mock
rm -rf runs out                   # deletes earlier output, so the ticket IDs below match
uv sync
```

To keep your earlier output instead of deleting it, run `export CHS_RUNS_DIR=/tmp/chs-demo/runs CHS_OUT_DIR=/tmp/chs-demo/out`. The outputs and logs then go under `/tmp/chs-demo/`.

**1. Three customers: Hindi, Urdu and an unknown number**

```bash
uv run chs scenarios S3 S4 S5
```

The tickets:

- S3 → `WA-261130-001`: P1, with the serial read from the photo.
- S4 → `WA-261130-002`: asks for 3 pm, which is recorded but not agreed.
- S5 → `WA-261130-003`: unverified.

Alternatives:

- `uv run chs scenarios S1 S2`: English and Arabic.
- `uv run chs scenarios S6 S7`: an unclear voice note (the customer is asked to resend it), and a duplicate of an open ticket.
- `uv run chs scenarios S4 --now 2026-11-28T22:00`: out of hours.

**2. The reply guard**

```bash
CHS_MOCK_FAULT=promise uv run chs scenarios S1
grep -h reply_replaced runs/logs/*S1.jsonl
```

The AI's "An engineer will arrive at 15:00 today." is replaced by an approved message, and the log says why.

Alternatives (a ticket is still created, with a holding reply):

- `CHS_MOCK_FAULT=junk uv run chs scenarios S1`: the AI returns rubbish;
- `LLM_MODE=replay uv run chs scenarios S1`: the AI is down.

**3. The dispatcher** (one block at a time)

```bash
uv run chs dispatch list
```

```bash
uv run chs dispatch approve WA-261130-003 --time "Tue 1 Dec, 09:00-11:00" --by Asha   # refused: unverified
```

```bash
uv run chs dispatch approve WA-261130-002 --time "Tue 1 Dec, 09:00-11:00" --by Asha   # approved; sent in Urdu
```

```bash
uv run chs dispatch approve WA-261130-002 --time "Tue 1 Dec, 14:00-16:00" --by Ravi   # refused: already approved
```

Alternatives:

- `uv run chs dispatch show WA-261130-002`: the full ticket.
- `uv run chs dispatch outbox`: every message the dispatcher has sent.
- Add `--callback-verified` to the first approve once someone has phoned the unknown sender.

**4. Part B: the triage and the summary**

```bash
uv run chs triage
```

Open `out/2026-11-26/summary.md`. Look at the money table, at G04 (gateway GW-E3) and at G06 (the Block B install batch).

Alternatives:

- `CHS_MOCK_FAULT=invent uv run chs triage`: every finding first names a meter that is not in the data, and the fact-check sends it back. Then `grep -c MTR-Z999 out/2026-11-26/summary.md` prints 0, and `grep -o 'Not accepted[^"]*' out/2026-11-26/work_orders.json | head -1` shows the reason.
- `CHS_AI_DAILY_USD=0 uv run chs triage`: the spend cap. You get 33 template drafts and no AI call. Run `uv run chs triage` again to get the AI drafts back.
- `LLM_MODE=replay uv run chs triage`: the AI is down, so you get 33 template drafts.

**5. The review**

```bash
uv run chs review --by Asha
```

At the prompts, type:

- `a` to approve G01;
- `r`, then `Duplicate of last week`, to reject G02;
- `e`, then `urgency`, then `this_week`, to edit G03;
- `q` to quit.

Then `cat out/2026-11-26/approved.md` shows the approved work orders.

**6. Tests and evals**

```bash
uv run pytest -q
uv run chs eval
```

Alternatives:

- `uv run chs eval --runs 3`: three runs of every case.
- `CHS_MOCK_FAULT=promise uv run chs eval`: still 0 rules broken, even with a misbehaving AI.

## AI modes

Every AI call goes through `chs/llm.py`. `LLM_MODE` picks what answers it:

| Mode | What answers |
|---|---|
| `mock` | Scripted answers from `chs/mock.py`, in each customer's language. Nothing is spent or saved, and logs say `mock`. |
| `replay` | Answers recorded in `cassettes/`. An input with no recording takes the no-AI path: Part A queues the ticket with a holding reply, and Part B writes template work orders. |
| `auto` (default) | Records when a key is set, and replays when not. |
| `live`, `record` | Real Claude and Whisper, with keys in `.env`. `record` also saves the answers to `cassettes/`. |

`CHS_MOCK_FAULT=promise|invent|junk` makes the mock misbehave, to show the guards. A mock eval score checks the pipeline and the graders, not a model.

## HTTP service and Docker (optional)

The same app runs as a FastAPI service (`chs/api.py`). Compose first checks and loads the data, then starts the API.

```bash
docker compose up -d --build --wait       # then open http://127.0.0.1:8000/docs
curl -X POST localhost:8000/triage -H 'authorization: Bearer demo-admin-token' -H 'content-type: application/json' -d '{}'
docker compose down                       # add -v to delete the database and outputs
```

- **Without Docker:** `uv run uvicorn chs.api:app`.
- **Auth:**
  - Every endpoint except `/health` needs a bearer token from `CHS_API_TOKENS`, with a role: `channel`, `dispatcher`, `reviewer` or `admin`.
  - The approver's name comes from the token.
  - Compose sets public demo tokens (`demo-admin-token`, `demo-dispatcher-token` and so on), so the port is bound to localhost only.
- **Endpoints:** `/ingest`, `/chat`, `/chat/end`, `/dispatch/tickets` (list, show, approve), `/dispatch/outbox`, `/triage`, `/triage/{night}/work_orders`.
- **AI:** the container replays by default. Start it with `LLM_MODE=mock docker compose up -d` for scripted answers, or `LLM_MODE=live` with keys.
- **Guardrails:**
  - a daily Claude spend cap, above which both parts take the no-AI path;
  - 20 messages per number per 10 minutes (more get a 429);
  - checks on text, voice-note size and file type;
  - a flag to the dispatcher when a message tries to instruct the AI;
  - files outside `sample_data/` are refused.
- **Monitoring:** JSON logs with a request ID (also sent back as `X-Request-ID`), and Prometheus metrics at `/metrics`.
- **Limit:** chats are kept in memory, so it runs one worker.

## Data ingestion

Both parts read from `runs/chs.db`. `uv run chs ingest [folder]` checks every file, column, cell type, unique ID and cross-reference, and an authorised phone number may belong to only one customer. A folder with any problem is rejected whole, with every problem listed. A batch is keyed by its files' sha256, so the same files are stored only once. The commands above run it for you the first time they see a folder.

## Tests and evals

```bash
uv run pytest                 # 73 tests; no network or keys; the AI is replaced by scripted answers
uv run chs eval --runs 3      # grades both parts; the report goes in out/evals/
```

- **What the tests cover:**
  - Part A's safety rules and failure paths;
  - Part B's grouping, money and fact-check;
  - ingestion;
  - the HTTP service and its guardrails;
  - the evals;
  - the tool loop in `chs/llm.py`: schema checks, budgets and replay.
- **`chs eval`** exits 1 if any rule breaks on any run:
  - no promised time, price or cover;
  - no other customer's records;
  - safety goes to P1;
  - money comes from code;
  - drafts cite only facts in the data.

  Results per case (urgency, language, machine, the shared causes) are reported as pass rates.
- **What score to expect:**
  - With `LLM_MODE=mock`: 0 rules broken and 31 of 31 expectations.
  - With no key and no mock, it replays, and `cassettes/` is empty, so every case takes the no-AI path: 0 rules broken, 13 of 31 expectations. Without the AI, no serials are read from photos or voice notes, no error codes are extracted, and Part B gets template causes. That is the fallback working, not a failure.
- **CI** (`.github/workflows/ci.yml`) runs on every push, on Python 3.11 and 3.14: the tests, both parts end to end, the evals, then the container over HTTP. It uses no keys and makes no paid calls.

## Environment

Copy `.env.example` to `.env`. Every variable is optional.

| Variable | Use |
|---|---|
| `ANTHROPIC_API_KEY`, `CLAUDE_MODEL` | Claude (default `claude-opus-5-5`). If you sign in with `ant auth login` instead of a key, set `LLM_MODE=record`. |
| `OPENAI_API_KEY`, `WHISPER_MODEL` | Whisper, for voice notes. |
| `LLM_MODE` | `auto` (default), `live`, `record`, `replay` or `mock`. See [AI modes](#ai-modes). |
| `CHS_MOCK_FAULT` | `promise`, `invent` or `junk`, with `LLM_MODE=mock`. |
| `CHS_RUNS_DIR`, `CHS_OUT_DIR` | The database and logs (default `runs/`), and Part B's output (default `out/`). |
| `CHS_DATA_ROOT` | The only folder HTTP requests may name (default `sample_data/`). |
| `CHS_API_TOKENS` | `name:role:token,...`, with tokens of 16+ characters. If none is set, every call except `/health` is refused. |
| `CHS_AI_DAILY_USD` | The daily Claude spend cap in USD (default 25). |
| `CHS_LOG_LEVEL` | The log level (default `INFO`). |

## Design choices

**Code decides; the AI reads and writes.** The AI understands languages and photos, extracts fields into a strict JSON schema, drafts replies and suggests Part B causes. Code owns every status, urgency level, safety escalation, machine match and number, and every message about times, safety, desk hours or ticket numbers.

**Part A**

- **One short tool loop per customer turn**, with at most 4 tool calls. `check_serial` sees only the sender's machines. `submit_turn` returns the reply and the fields, checked against a schema. Messages sent together count as one turn. The whole chat is sent each time, so there is no hidden state and replays are exact.
- **Records come from code.** The customer is looked up by phone number, and the AI sees only that customer's sites, machines and open tickets. An unknown sender sees nothing, and the ticket says `customer_verified: false`, with a call-back note.
- **The reply guard** uses regexes on the AI's English version of its reply. They catch promises of a time, a visit, a price or contract cover. Digits and "AED" in the original language are caught too, as are other customers' names or serials. A hit is logged and replaced by a fixed message.
- **Fixed messages** cover the requested time ("passed on, not agreed"), safety advice and the emergency line, out of hours, and holding replies. They exist in English, Arabic, Hindi and Urdu, and the AI never improvises them.
- **Safety:** either the AI's `safety_concern` flag or a keyword check makes the ticket P1 and `escalated_to_human_now`. The keyword check ignores negations such as "no smoke".
- **Machines:** a serial that is typed, spoken or read from a photo counts only if it belongs to the sender's site. One belonging to another customer is flagged. With no serial, the machine is only `inferred_needs_confirmation`. Duplicates are matched against open tickets.
- **Limits and failures:**
  - after 3 follow-up questions, the ticket is logged anyway;
  - two unclear voice notes in a row go to a person;
  - an AI error, refusal, cut-off answer or invalid JSON takes the no-AI path, which still queues the ticket.
- **Dispatcher:** `chs dispatch approve` is the only path that sends a time. It needs the dispatcher's name, and refuses unverified senders without `--callback-verified`.

**Part B**

- **Grouping is code.** Each meter goes to its most telling rule (`R3 > R2 > R1 > U2 > E1 > … > F2`), then groups are formed by building and rule. Each group gets evidence items: gateway concentration, adjacent floors, install batch, first-flagged dates, identical drops, missed nights and the readings.
- **Money is code.**
  - Tonight's kWh is compared with the expected value: the water volume times the meter's own kWh/m³ from before the fault, or the tariff's typical 2.326.
  - The result is split into under-billing, over-billing and bills to hold, each with a confidence and a note on whether it can be recovered.
  - F2 and T3 don't change the bill, so they are not priced. The full method is at the end of `summary.md`.
- **One investigator per group** (`chs/partb/investigate.py`), 4 at a time, largest money first.
  - It runs on Haiku 5.5. A group Haiku fails goes to Sonnet 5.5, then to the template.
  - Its read-only tools return a meter's readings, and the flagged meters on nearby floors, on the same gateway or from the same install batch. Code works out every tool result, and each becomes evidence the finding can cite.
- **The fact-check** sends a finding back, with the reasons, if it:
  - names a meter, unit, gateway, rule code or number that is not in the facts or the tool results;
  - cites evidence that doesn't exist;
  - claims a cause with no evidence.

  A group that still fails gets the template. The AI never supplies money, and code sets a floor on urgency.
- **Budgets:**
  - each investigation: 8 tool calls, 40k tokens and 120 s;
  - each run: 40 groups and an estimated USD 0.60, after which the remaining groups get templates.

  The estimate is about USD 0.19 for all 33 groups on Haiku; it has not been measured live.

## What is mocked

- **WhatsApp:** the command line (or `POST /chat`) stands in for incoming messages, the outbox table for the send API, and local files for downloaded media.
- **CRM and ticketing:** the JSON files in `sample_data/partA`, ingested into `runs/chs.db`. The tickets table is the dispatcher's queue.
- **Dispatcher and reviewer screens:** command-line commands and the matching HTTP endpoints.
- **Sending work orders:** `approved.md`.

## Known limits

- **Languages:** the fixed messages exist in English, Arabic, Hindi and Urdu only. They were machine-translated and need a native speaker's check. Other languages get the AI's reply in their language, plus the fixed messages in English.
- **Reply guard:** it reads the AI's own English version of its reply, so a wrong back-translation could hide a promise.
- **Safety with the AI down:** the keyword check is English-only.
- **Desk hours:** a fixed UTC+4 timetable, with no public holidays.
- **CRM:** the assistant reads the ingested sample records, and does not write tickets back to a real system.
- **Voice notes:** the "unclear" thresholds are Whisper heuristics, not tuned on real voice notes.
- **Part B grouping:** groups are by building and rule, so a cause that spans buildings (one installer, one firmware) shows up as several groups, and nothing merges them yet.
- **Part B fact-check:** it is strict, so it can reject a correct finding. A group that keeps failing gets the template.
- **Part B money is an estimate.** It is extrapolated beyond the 14-night history when the fault is older, and marked as such. The plant-energy cost of F2 and T3 is not estimated.
- **No live run yet:** the AI steps are tested with scripted answers only, and `cassettes/` is empty.
