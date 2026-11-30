# Spec2MD

Turn a long hardware or technical spec (PDF, DOCX, HTML, Markdown) into a short, developer-friendly
Markdown guide: a 5-minute TL;DR, glossary, design intent, block diagram, state machines, timing
diagrams, signal and register tables, unhappy paths, open questions, a learning path and self-check
questions. Every fact links back to the spec page it came from.

- **Linux, Windows and macOS.** Pure Python; nothing to compile.
- **Any AI model, called directly over the internet.** Gemini, Claude, ChatGPT, Grok, Kimi, DeepSeek,
  open-source models through OpenRouter, Groq, Together, Hugging Face, Cerebras, Mistral or GitHub
  Models, or any OpenAI-compatible API. Free or paid: you bring the API key. **No model is installed
  on your computer**, and no AI SDK is needed.
- **Few tokens.** Tables, signals, registers and the glossary are read by code, never by the model. The
  model only sees the sections that need it, once each, and answers with line numbers instead of quotes.
- **Grounded.** Every model fact must cite lines it was actually given, or it is dropped.

- **Pictures, not just tables.** Interface, block and state diagrams (colour-coded), timing diagrams,
  animated walkthroughs, and the spec's own figures cropped from the PDF. Much of this works with no
  model at all.

## What you get

| Interface: who drives what | State machine (reset green, error red) | Spec figure, cropped from the PDF |
|---|---|---|
| ![interface](examples/pbc/assets/diagrams/interface.png) | ![fsm](examples/pbc/assets/diagrams/fsm-Ingress_FSM.png) | ![figure](examples/riscv-debug/assets/figures/figure-2.png) |

Examples:
- [`examples/riscv-debug/SPEC_GUIDE.md`](examples/riscv-debug/SPEC_GUIDE.md): the 119-page RISC-V Debug
  Specification, with **no model** (0 tokens): signal directions, 102 registers with bit fields, the
  interface diagram, a handshake timing diagram and both spec figures.
- [`examples/pbc/SPEC_GUIDE.md`](examples/pbc/SPEC_GUIDE.md): a small synthetic spec with model answers
  (from the test fixture): design intent, block diagram, FSM, timing and open questions.

Open a guide in any Markdown viewer: on GitHub, or in VS Code with the preview (`Ctrl+Shift+V`).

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
- [Mermaid CLI](https://github.com/mermaid-js/mermaid-cli): renders every diagram to a PNG, so it shows
  in any Markdown viewer (VS Code's built-in preview does not draw Mermaid code). If Chrome or Chromium
  is already installed, skip the browser download:
  ```bash
  PUPPETEER_SKIP_DOWNLOAD=1 npm i -g @mermaid-js/mermaid-cli      # Windows: set PUPPETEER_SKIP_DOWNLOAD=1 first
  ```
  Spec2MD finds the installed browser itself. Without the Mermaid CLI, diagrams are written as Mermaid
  code, which GitHub renders.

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
| `ollama`, `lmstudio`, `vllm`, `llamacpp` | | | a self-hosted model on your machine or network: choose with `-m` |
| `none` | | | no model; 0 tokens |

Several providers offer free tiers or free models (for example OpenRouter models priced at $0:
`spec2md models -p openrouter --free`). Limits and terms change, so check the provider's site.
On a free tier, add `--rpm 10` (or the provider's limit) to stay under the requests-per-minute cap;
rate-limit replies are also retried automatically.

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
spec2md convert my_spec.pdf -p claude
spec2md convert my_spec.pdf -p chatgpt -m gpt-4.1-mini
spec2md convert my_spec.pdf -p grok
spec2md convert my_spec.pdf -p kimi
spec2md convert my_spec.pdf -p deepseek
spec2md convert my_spec.pdf -p openrouter -m <model-id>   # e.g. an open-source model, or a :free one
spec2md convert my_spec.pdf -p custom --base-url https://my-gateway/v1 --api-key-env MY_KEY -m <model>
spec2md convert my_spec.pdf -p ollama -m <local-model>    # nothing leaves your machine
```

Big spec? Look at its outline, then convert one chapter at a time:

```text
spec2md outline my_spec.pdf                                   # chapters, pages and token counts
spec2md convert my_spec.pdf -p gemini --section 3 --section A.3 -o chapter3_guide
spec2md convert my_spec.pdf --pages 17-52
```

Sharing a guide without the PDF? Point its citations at the published copy:

```text
spec2md convert my_spec.pdf --spec-url https://example.com/my_spec.pdf
```

Output goes to `<spec>_guide/` (change with `-o`):

```text
SPEC_GUIDE.md          the guide
facts.json             all extracted facts with citations (the contract for other tools)
assets/diagrams/       interface, block, FSM and timing diagrams as PNG
assets/figures/        figures cropped from the PDF (block diagrams and FSMs that exist only as pictures)
assets/animations/     FSM golden-path and timing-cursor GIFs (--animate)
.spec2md/              parsed document, model-answer cache, run log with token counts
```

Put defaults in `spec2md.toml` (see `spec2md.example.toml`). Useful flags:

| Flag | Default | Meaning |
|---|---|---|
| `--budget` | 60000 | Max input tokens per run; the most relevant chunks are sent first |
| `--chunk-tokens` | 3000 | Max input tokens per call |
| `--rpm` | off | Max requests per minute (free tiers) |
| `--parser` | auto | `docling` if installed, else `basic` |
| `--vlm` | off | Docling's VLM pipeline for scanned or messy PDFs |
| `--animate` | off | Write GIF walkthroughs |
| `--section` | all | Convert only this chapter/section and its subsections (repeatable) |
| `--pages` | all | Convert only these pages, e.g. `17-52,106` |
| `--spec-url` | local file | Link citations to this URL instead of the local spec file |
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
- Items with missing or invalid citations are dropped and counted (section 15 of the guide).
- Signal widths from text must appear in the cited lines, otherwise they become `?` plus an open question.
- States, blocks and signals must appear in the excerpt; transitions must connect known states.
- Table values beat text values; disagreements are listed as contradictions to ask about.
- Timing diagrams are drawn from the text and labelled as such; compare them with the spec figure.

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

Working: PDF/DOCX/HTML/MD parsing, deterministic extraction (signal directions, register bit fields
from register diagrams, register descriptions, figures), all providers, routing, budget, cache,
grounding checks, diagrams as PNG and Mermaid, timing PNG/GIF, chapter and page scoping.

Known limits:
- Figures are copied as pictures; their states and transitions are not turned into tables yet.
- Register layouts whose widths depend on a parameter (e.g. `XLEN - 5`) get no bit positions.
- Without a model, the timing diagram shows the order of a valid/ready transfer, not cycle counts.
- The Docling adapter is not verified (it falls back to the basic parser on any error).

Next:
- Figure understanding with a vision model (states, transitions and blocks from pictures)
- Sequence diagrams for the main flows of a spec
- RTL cross-check (`--rtl`): spec ports vs SystemVerilog ports
- `spec2md diff old.pdf new.pdf`: what changed between spec versions
- VS Code extension (right-click a spec, run in the background, open the preview)

## License

Apache-2.0, see [LICENSE](LICENSE).

The example in `examples/riscv-debug/` is derived from
[*The RISC-V Debug Specification*, version 1.0](https://github.com/riscv/riscv-debug-spec/releases/tag/1.0)
by Tim Newsome and Paul Donahue, RISC-V International, released under
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Its figures are reproduced from that document
unchanged; the text is excerpted and summarised.
