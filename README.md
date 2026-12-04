# Spec2MD

Turn a long hardware or technical spec (PDF, DOCX, HTML, Markdown) into a short, developer-friendly
Markdown guide, plus the hidden information you need to write a test plan. Every fact links back to the spec page it came from.

The guide has: a 5-minute TL;DR, glossary, design intent, an interface block symbol, an architecture
diagram with each block's interface signals, colour-coded state machines, timing diagrams with
transfer cycles marked, register bitfield diagrams, a dependency graph (signals, register fields,
states, errors), an error-handling matrix, priorities, requirements, and **hidden information**: what
the spec leaves unstated, open or contradictory, with why it matters for verification, the question to
ask and the scenarios it points to (also exported as `hidden_info.csv`). Then a learning path, a
multiple-choice quiz on situations from the spec, and a final check that tallies every fact and finding with
the spec text it cites. Optional GIF walkthroughs animate the
golden path through the state machine, the main transaction through the blocks, and the timing
diagram cycle by cycle.

- **Linux, Windows and macOS.** Pure Python; nothing to compile.
- **Any AI model, called directly over the internet.** Gemini, Claude, ChatGPT, Grok, Kimi, DeepSeek,
  open-source models through OpenRouter, Groq, Together, Hugging Face, Cerebras, Mistral or GitHub
  Models, or any OpenAI-compatible API. Free or paid: you bring the API key. **No model is installed
  on your computer**, and no AI SDK is needed.
- **Few tokens.** Tables, signals, registers and the glossary are read by code, never by the model. The
  model only sees the sections that need it, once each, and answers with line numbers instead of quotes.
- **Grounded.** Every model fact must cite lines it was actually given, or it is dropped.

See [`examples/pbc/SPEC_GUIDE.md`](examples/pbc/SPEC_GUIDE.md) for a generated guide.

## Gallery

Real output from this version on two public RISC-V specs. Each image comes from one `spec2md convert ... --animate` run.

### RISC-V Debug spec: Debug Module (chapter 3 and appendix A.3)

**Main transaction through the blocks**, animated step by step:

<img src="docs/images/debug-architecture-flow.gif" alt="Debug Module architecture and data flow, animated" width="100%">

| Hart run control: golden path, animated | Debug Module Interface (DMI) signals |
|---|---|
| <img src="docs/images/debug-hart-walkthrough.gif" alt="Hart running/halted walkthrough" width="420"> | <img src="docs/images/debug-interface.svg" alt="DMI interface diagram" width="420"> |

**What sets and clears what:** register fields, signals and hart states, read left to right as cause → effect:

<img src="docs/images/debug-dependencies.svg" alt="Debug Module dependencies" width="100%">

### RISC-V Hypervisor extension (Privileged spec, chapter 15)

**Operation flow through the privilege modes** (HS → VU → VS → M → U), animated:

<img src="docs/images/hypervisor-operation-flow.gif" alt="Privilege-mode operation flow, animated" width="100%">

A dense state machine is drawn as one small figure per event:

| Traps into HS-mode | SRET from HS-mode |
|---|---|
| <img src="docs/images/hypervisor-fsm-trap-into-hs-mode.svg" alt="Traps into HS-mode" width="420"> | <img src="docs/images/hypervisor-fsm-sret-from-hs-mode.svg" alt="SRET from HS-mode" width="420"> |

**Dependencies around SRET and traps**, with register fields matched from the spec's prose (`hstatus.SPV`, `vsstatus.SIE`, ...):

<img src="docs/images/hypervisor-dependencies-sret.svg" alt="Dependencies around SRET" width="100%">

**Register bit fields**, read from the spec's register figures:

<img src="docs/images/hypervisor-register-hstatus.svg" alt="hstatus bit fields" width="100%">

**Self-check quiz**: 44 multiple-choice questions generated for this chapter (in the guide and in `quiz.csv`).
A few are drawn as cards with the answer and its spec page; a scenario card also shows the path on the state
machine (`--animate-quiz` makes them GIFs: the question first, then the answer).

<img src="docs/images/hypervisor-quiz-scenario.png" alt="Quiz card: a two-step privilege-mode scenario, the answer VS-mode and the path on the state machine" width="100%">

| Priority order | Register bits |
|---|---|
| <img src="docs/images/hypervisor-quiz-priority.png" alt="Quiz card: HS-mode interrupt priority order" width="420"> | <img src="docs/images/hypervisor-quiz-register.png" alt="Quiz card: which bits of hstatus hold HUPMM" width="420"> |

How the questions are made: only facts that pass the final check are asked about, and the wrong options are
other facts of the same kind.

```mermaid
flowchart LR
  A[Spec PDF] --> B["Extracted facts<br/>transitions, dependencies, errors,<br/>priorities, register fields"]
  B --> C{"Final check<br/>against the cited spec lines"}
  C -- "wrong or unsupported" --> X["Listed in the final check,<br/>never asked"]
  C -- ok --> D[One question per fact]
  B --> E["Wrong options:<br/>other facts of the same kind"]
  D --> F["Shuffle; drop options<br/>that are also right"]
  E --> F
  F --> G["Guide quiz section,<br/>quiz.csv, quiz card images"]
```

<details><summary>5 sample questions as text (answers checked against the spec)</summary>

1. (Scenario) Start in `VU-mode`. First, a trap is delegated by medeleg/mideleg and further by hedeleg/hideleg.
   Then a trap is not delegated by medeleg/mideleg. Which mode is the hart in now?<br>
   A. `M-mode` · B. `HS-mode` · C. `U-mode` · D. `VS-mode`
   <details><summary>Answer</summary>A. <code>VU-mode</code> → <code>VS-mode</code> → <code>M-mode</code> (p.188, §15.6.2)</details>
2. (State machine) In `VS-mode`, a trap is delegated by medeleg/mideleg and further by hedeleg/hideleg. Which mode is next?<br>
   A. `M-mode` · B. `VS-mode` · C. `U-mode` · D. `VU-mode`
   <details><summary>Answer</summary>B. It stays in <code>VS-mode</code> (p.188, §15.6.2)</details>
3. (Cause and effect) What does `hstatus.VTSR` do when SRET is attempted in VS-mode?<br>
   A. It overrides `satp` · B. It causes a virtual-instruction exception · C. It sets `V` · D. It sets `hip.VSEIP`
   <details><summary>Answer</summary>B. "When VTSR=1, an attempt in VS-mode to execute SRET raises a virtual-instruction exception." (p.159, §15.2.1)</details>
4. (Priority) `LCOFI`, `SEI`, `SGEI`, `SSI`, `STI`, `VSEI`, `VSSI` and `VSTI` are all pending for HS-mode. In what order are they handled (highest first)?<br>
   A. SSI > SEI > STI > SGEI > VSEI > VSSI > VSTI > LCOFI · B. SEI > SSI > STI > SGEI > VSEI > VSSI > VSTI > LCOFI<br>
   C. LCOFI > VSTI > VSSI > VSEI > SGEI > STI > SSI > SEI · D. SEI > SSI > STI > SGEI > VSEI > VSSI > LCOFI > VSTI
   <details><summary>Answer</summary>B (p.164, §15.2.3)</details>
5. (Register) Which bit of `hip` holds `SGEIP`?<br>
   A. 10 · B. 2 · C. 12 · D. 6
   <details><summary>Answer</summary>C. Bit 12 (p.163, §15.2.3)</details>

</details>

### Timing diagrams

Timing diagrams are drawn when the spec describes cycle-level behaviour. The two RISC-V chapters above define no waveforms, so none are drawn for them: spec2md never invents a waveform. The bundled example spec does define one:

| Animated, cycle by cycle | Static |
|---|---|
| <img src="examples/pbc/assets/animations/timing-1.gif" alt="Timing diagram, animated" width="420"> | <img src="examples/pbc/assets/diagrams/timing-1.svg" alt="Timing diagram" width="420"> |

The commands used:

```bash
spec2md convert riscv-debug-specification.pdf --section 3 --section A.3 -p <provider> --animate
spec2md convert riscv-privileged.pdf --section 15 -p <provider> --animate
```

## Install

Needs Python 3.11 or newer.

**Windows (PowerShell)**
```powershell
py -m pip install -e .
spec2md --version
```

**Linux / macOS**
```bash
python3 -m pip install -e .
spec2md --version
```

If `spec2md` is not found, use `python -m spec2md ...` (Windows: `py -m spec2md ...`).

Optional extras:
- `pip install -e ".[docling]"`: IBM Docling for better table/layout parsing of hard PDFs (large download).

Diagrams are drawn by Spec2MD itself (SVG for the guide, GIF for animations): no browser, Node.js or
Mermaid CLI needed. Editable Mermaid and WaveDrom sources are included under each diagram.

## Choose a model

```text
spec2md providers          # list providers and which API keys are set
spec2md models -p gemini   # live model list; * marks the one picked automatically
```

| Provider (`-p`) | Also accepts | API key variable | Model if `-m` is omitted |
|---|---|---|---|
| `gemini` | `google` | `GEMINI_API_KEY` | newest Gemini Flash from the live list |
| `anthropic` | `claude` | `ANTHROPIC_API_KEY` | newest Claude Haiku from the live list |
| `openai` | `chatgpt`, `gpt` | `OPENAI_API_KEY` | newest GPT mini from the live list |
| `xai` | `grok` | `XAI_API_KEY` | newest Grok fast model from the live list |
| `kimi` | `moonshot` | `MOONSHOT_API_KEY` | newest Kimi K model from the live list |
| `deepseek` | | `DEEPSEEK_API_KEY` | DeepSeek Flash from the live list |
| `openrouter` | | `OPENROUTER_API_KEY` | choose with `-m` (hundreds of models) |
| `groq` | | `GROQ_API_KEY` | Llama 70B versatile from the live list |
| `mistral` | | `MISTRAL_API_KEY` | `mistral-small-latest` |
| `together` | | `TOGETHER_API_KEY` | choose with `-m` |
| `huggingface` | `hf` | `HF_TOKEN` | choose with `-m` |
| `cerebras` | | `CEREBRAS_API_KEY` | from the live list |
| `github` | | `GITHUB_TOKEN` | `openai/gpt-4.1-mini` |
| `custom` | | `--api-key-env NAME` | any OpenAI-compatible API: give `--base-url` and `-m` |
| `command` | | | any CLI that reads a prompt on stdin, e.g. `--command "llm -m ..."` |
| `none` | | | no model; 0 tokens |

Several providers offer free tiers or free models (for example OpenRouter models priced at $0:
`spec2md models -p openrouter --free`). Limits and terms change, so check the provider's site.

### Free tiers and rate limits (for example Gemini)

Free tiers limit requests per minute, tokens per minute and requests per day. Spec2MD handles each:

| What the API says | What Spec2MD does |
|---|---|
| per-minute limit (429 with "retry in Ns") | waits exactly that long, learns your real limit and paces later requests |
| daily limit (429, quota id ...PerDay...) | switches to the next model of the same family (Gemini: e.g. Flash-Lite, which has its own quota); never retries a daily limit |
| server overloaded (503, or 429 without quota details) | backs off, and after 3 failures switches model |
| no credit (OpenAI `insufficient_quota`) | stops and says so |
| every allowed model is out of quota | writes the guide with what it has, marks it **Incomplete**, and tells you to re-run later: finished parts are cached, only the rest is sent |

It also sends fewer, larger requests to big-context models (12,000 tokens per call for Gemini,
8,000 for Claude, GPT, Grok, Kimi and DeepSeek), which is the most effective fix for free tiers.

Useful options: `--fallback-models a,b` (your own fallback order), `--rpm 5` (start slow),
`--max-wait 120` (longest single wait), `--dry-run` (see how many requests a spec needs first).

Model names change often, so Spec2MD asks the provider for its current model list and picks a fast,
low-cost model when you don't give `-m`. You can always pass `-m <model-id>`.

### Set your API key

Put it in a `.env` file in the folder where you run spec2md (or in `~/.spec2md.env`):

```text
GEMINI_API_KEY=your-key
```

or set it in the shell:

```powershell
# Windows PowerShell (this window only)
$env:GEMINI_API_KEY = "your-key"
# Windows, permanently for your user (open a new window afterwards)
setx GEMINI_API_KEY "your-key"
```
```bash
# Linux / macOS
export GEMINI_API_KEY=your-key
```

Keys are never accepted on the command line, so they don't end up in shell history.

## Run

```text
spec2md convert my_spec.pdf                         # 0 tokens: tables, signals, registers, glossary
spec2md convert my_spec.pdf -p gemini --dry-run     # show what would be sent and the token estimate
spec2md convert my_spec.pdf -p gemini --animate     # full guide with GIF walkthroughs
spec2md convert my_spec.pdf -p gemini --section 3 --section A.3   # one chapter (and an appendix section) only
spec2md convert my_spec.pdf -p claude
spec2md convert my_spec.pdf -p chatgpt -m gpt-4.1-mini
spec2md convert my_spec.pdf -p grok
spec2md convert my_spec.pdf -p kimi
spec2md convert my_spec.pdf -p deepseek
spec2md convert my_spec.pdf -p openrouter -m <model-id>   # e.g. an open-source model, or a :free one
spec2md convert my_spec.pdf -p custom --base-url https://my-gateway/v1 --api-key-env MY_KEY -m <model>
```

Output goes to `<spec>_guide/` (change with `-o`):

```text
SPEC_GUIDE.md          the guide
hidden_info.csv        hidden information: finding, why it matters, question, scenarios, spec page, Answer/Status
scenarios.csv          verification scenarios the spec implies but never lists, linked to the open questions
quiz.csv               multiple-choice questions (A-D, answer, explanation, spec page) for a quiz tool
facts.json             all extracted facts with citations (the contract for other tools)
assets/diagrams/       SVG: interface, architecture, state machines, timing, registers, dependencies; PNG quiz cards
assets/animations/     GIF: FSM golden path, transaction flow, timing cursor (--animate); quiz cards (--animate-quiz)
.spec2md/              parsed document, model-answer cache, run log with token counts
```

## Hidden information: from reading the spec to writing the test plan

Most verification misses come from things the spec never says. Spec2MD looks for them in two ways.

**By code (0 tokens), on every run:**
- Requirements: every MUST / SHOULD / MAY and behaviour sentence, numbered, with the signals,
  registers and states it touches.
- Dependencies: which signal, register field or state affects which, with the cycle count if stated.
- Errors: for each error, how it is detected, reported, cleared and recovered, and which of these is missing.
- About 20 gap checks, for example:
  - several exits from one FSM state with no stated priority;
  - two errors that can happen together with no stated priority;
  - valid/ready or req/ack rules that are missing (may valid drop before ready? is ack a pulse?);
  - interrupts with no clear mechanism or level/pulse definition;
  - W1C fields used as commands, or set and cleared in the same cycle;
  - register reset values that disagree with their fields, overlapping or unassigned bits, reserved-bit behaviour;
  - counters too narrow for the capacity the text states (a 4-bit count for up to 16 packets);
  - widths that differ between the table and the text, or that use a parameter whose value is never given;
  - signals or fields that appear only in a table and are never described;
  - outputs without reset values, reset type, reset in the middle of an operation;
  - more than one clock with no clock-domain crossing described;
  - text where the spec itself says something is not decided;
  - an event with a rule in some states but none found in others (for example a trap or return
    instruction). A missing rule can also mean the extraction missed it, so these are medium
    severity and ask you to check the cited section before asking the spec owner.

**By the model (optional):** while reading each section it also returns dependencies, priorities and
error handling, checked against the cited lines like everything else. Then one small cross-check call
(input: a summary of the extracted facts, not the spec) looks for problems that only appear when
facts from different sections are combined, such as a register write during a busy state.

Everything lands in the guide's **Hidden Information & Open Questions** section, grouped by category.
It starts with **Read these first**: the ten findings most likely to change the test plan, ranked by
severity and then by kind (undecided behaviour, contradictions, priorities, events with no rule in some
states, errors, reset). Findings about the tool's own reading of the spec (a table that looks truncated)
are kept apart as "extraction", so they don't crowd out real spec gaps; near-identical findings are merged.
Each finding has a severity, why it matters for verification, the question to ask the spec owner,
the scenarios it points to (for example: make two competing conditions true in the same cycle) and
the spec page. `hidden_info.csv` has the same rows plus empty Answer and Status columns, so you can
track the answers and use them when you write your test plan and verification scenarios.

Spec2MD does not write the test plan or assertions for you: it gives you the information that is
easy to miss between reading the spec and writing them.

## Dependencies, the main operation, and the scenarios hidden in the spec

All of this is worked out by code from the extracted facts (0 tokens):

- **Complete dependencies.** One graph joins stated relations, state-machine transitions (signals and
  register fields in a transition condition trigger the next state), errors and how they are reported.
  For every register field and input the guide lists everything it eventually affects, with the chain
  (`CTRL.EN —enables→ in_ready`); for every output and status field, everything that can change it.
  Chains stop at state-to-state transitions, because each later transition has its own trigger.
- **Operation walkthrough.** The main operation step by step: state, what moves it on, the signals
  involved, the register fields that matter at that step, what it drives, the other exits, and links
  to the open questions that touch that step.
- **Verification scenarios hidden in the spec** (`scenarios.csv`), each with why it is hidden and the
  open questions that decide its expected result:
  - **transition coverage:** one directed test per transition, with the fields its event writes even
    when those are described in other sections ("trap into HS-mode sets hstatus.SPV");
  - **events in undescribed states**, and unexpected inputs in a state;
  - **error conditions:** make each error happen, then make each part of its condition false in turn
    (positive and negative tests);
  - **priorities:** pairwise rules that form an order (A > B, B > C, …) become one "all at once,
    expect this order" test;
  - **implementation choices:** whatever the spec leaves to the implementation becomes a
    configuration to test;
  - **register access:** reset values, read-back, read-only, reserved and WARL fields;
  - configuration change in the middle of an operation, competing events, hardware/software races on
    status fields, boundaries (capacities, counters, wide inputs), reset in every state, handshake
    stress, aborting the main flow at each step.

  Wording follows the kind of spec: hardware IP with ports or waveforms is tested cycle by cycle;
  architectural specs (instruction sets, CSRs, privilege modes) instruction by instruction.
- **More checks:** when a register write takes effect, whether counters wrap or saturate, and
  interrupts with no mask or enable.

### Final check and quiz

Before the guide is written, every fact and finding is tallied with the spec text it cites (section 20 of
the guide):

- **Without a model (always):** the names in each fact must appear in its cited lines; cycle counts must
  be in the cited text; a priority pair must keep the order of a "decreasing priority" list; register
  fields must not overlap; text a finding quotes must be in the spec word for word; and a "no rule for
  SRET in VS-mode was found" finding is downgraded when a spec sentence names both (an extraction miss,
  not a spec gap).
- **With a model:** each dependency, transition, priority and error is sent with the lines it cites and
  judged ok, wrong or unclear (a few batched calls; `--no-final-check` skips them). On the Hypervisor
  chapter it found, for example, that the spec makes `hstatus.HU` raise illegal-instruction only when HU=0,
  and that `hip.VSSIP` is an alias of `hvip.VSSIP`, not an override.

Facts found wrong are listed with what the spec says and are never used in the quiz. The quiz (section 18,
`quiz.csv`) asks what happens next in a state machine, where a two-step scenario ends up, what an event or
field does, what can raise an error and how it is reported, priority orders, and register bit positions.
The wrong options are other facts of the same kind, so they look plausible; every answer cites its page.

### Closing the loop with the spec owner

Send `hidden_info.csv` to the spec owner (or answer it in a review). Type the replies into the
**Answer** column and set **Status** (for example `resolved`, `wontfix`), then run the same command
again. Answers in the output folder's `hidden_info.csv` are kept automatically (matched by the
**Key** column, so they survive re-numbering); `--answers other.csv` reads them from another file.
Answered findings show their answer in the guide and move to the end of their category; the TL;DR
counts only open questions. A re-run on an unchanged spec costs 0 tokens.

Put defaults in `spec2md.toml` (see `spec2md.example.toml`). Useful flags:

| Flag | Default | Meaning |
|---|---|---|
| `--section` | whole spec | Only this chapter/section and its subsections; repeatable (`--section 3 --section A.3`) |
| `--budget` | 60000 | Max input tokens per run; the most relevant chunks are sent first |
| `--chunk-tokens` | per provider | Max input tokens per call (12000 Gemini, 8000 big-context clouds, 3000 others) |
| `--rpm` | adaptive | Requests per minute to start with |
| `--fallback-models` | same family | Models to switch to on daily-quota or overload errors |
| `--max-wait` | 300 | Longest single wait for a rate limit, seconds |
| `--no-crosscheck` | | Skip the final cross-check call |
| `--parser` | auto | `docling` if installed, else `basic` |
| `--vlm` | off | Docling's VLM pipeline for scanned or messy PDFs |
| `--animate` | off | Write GIF walkthroughs |
| `--animate-quiz` | off | Write the quiz cards as GIFs (question, then the answer) instead of static images |
| `--dry-run` | | Show the plan and token estimate only |
| `--no-cache` | | Ignore cached answers |

`spec2md ingest my_spec.pdf` writes `raw.md` with every line ID and page, useful to check parsing.

## How tokens are saved

1. Tables that code understands (signals, registers, fields, glossary) are never sent.
2. Sections are routed by keyword score. Revision history, legal text and sections with nothing to
   extract are never sent; the guide lists them so you can read them yourself.
3. Each chunk is sent once, with only the schemas it needs, instead of once per topic.
4. The model cites `"s":[12,13]` line IDs instead of quoting text.
5. Short JSON keys, minified answers, temperature 0, and low reasoning effort where supported.
6. A hard budget per run, and a cache: re-running on an unchanged spec costs 0 tokens.

Real numbers for every run are in `.spec2md/run.json` and at the top of the guide.

## Works with picky APIs

Providers differ in small ways. Spec2MD adapts automatically: it retries on rate limits and server
errors (respecting `Retry-After`), switches `max_tokens` to `max_completion_tokens` when asked, drops
parameters a model rejects (JSON mode, temperature, reasoning effort), gives reasoning models more
room if they run out of output, and stops at once with a clear message on a bad key or model name.

## How it stays grounded

- The model only sees numbered lines; every item must cite line IDs from the excerpt it was given.
- Items with missing or invalid citations are dropped and counted (Coverage & Traceability section of the guide).
- Signal widths from text must appear in the cited lines, otherwise they become `?` plus an open question.
- States, blocks and signals must appear in the excerpt; transitions must connect known states.
- Table values beat text values; disagreements are listed as contradictions to ask about.
- Timing diagrams are drawn from the text and labelled as such; compare them with the spec figure.
- A final check tallies every fact and finding with the cited spec text before the guide is written (see above).

## Privacy

With a cloud provider, the parts of the spec that are sent go to that provider. Use `--dry-run` to
see exactly which sections would be sent, `-p none` to send nothing, or a self-hosted model
(`ollama`, `lmstudio`, `vllm`, `llamacpp` presets) if the spec must not leave your network.

## Tests

```text
pip install -e ".[dev]"
python -X warn_default_encoding -m pytest
```

The tests build a synthetic spec PDF and run the pipeline with no model, a mock model, a command-line
model, and fake HTTP servers that behave like picky cloud APIs. CI runs them on Linux, Windows and
macOS (`.github/workflows/ci.yml`).

## Status and roadmap

Working: PDF/DOCX/HTML/MD parsing, deterministic extraction, all providers, routing, budget, cache,
grounding checks, Mermaid/WaveDrom/PNG/GIF output, the full guide.

Not yet verified: the Docling adapter (falls back to the basic parser on any error), and runs against
each real cloud model and large real specs.

Next:
- VS Code extension (right-click a spec, run in the background, open the preview)
- RTL cross-check (`--rtl`): spec ports vs SystemVerilog ports
- `spec2md diff old.pdf new.pdf`: what changed between spec versions
- Figure understanding with a vision model (block diagrams and waveforms that exist only as images)
