# AI API Cost Optimizer

A [Claude Code](https://claude.com/claude-code) skill that scans a codebase
calling LLM APIs and flags cost waste — with **estimated monthly savings per
fix**. Think "AI FinOps for solo devs": the class of tooling that barely exists.

It detects seven patterns across **Anthropic (Claude)** and **OpenAI** call sites
in **Python** and **JavaScript/TypeScript**:

| Check | What it catches |
|-------|-----------------|
| `oversized_prompt` | large static prompts/context resent on every call |
| `wrong_model_tier` | a premium model on a task a cheaper tier could handle |
| `missing_caching` | large repeated Anthropic prompt with no `cache_control` |
| `ineffective_caching` | `cache_control` set below the model's minimum — silently a no-op |
| `no_streaming` | long-output call without streaming (UX/latency lever) |
| `redundant_calls` | an LLM call inside a loop — batch/cache candidate |
| `uncapped_max_tokens` | no output cap → runaway-cost exposure |

Output is a ranked cost report, printed to the terminal — nothing is written to
your repo.

## How it works

A bundled Python analyzer (`scripts/scan.py`, **standard library only** — no
`pip install`) does the deterministic detection and dollar math against a dated
pricing table (`scripts/pricing.json`). In Claude Code, Claude then reads the
analyzer's structured output *plus your flagged code*, prunes false positives
(e.g. a premium model that genuinely needs the reasoning), and presents the
report with concrete fixes.

## Install for Claude Code (recommended)

Clone into your global skills directory:

```bash
git clone https://github.com/ethancohen0/api-cost-optimizer.git \
  ~/.claude/skills/api-cost-optimizer
```

That's it. Next time you start Claude Code, ask something like:

> *"Audit my AI API costs in `./my-app`"*
> *"Why is my Anthropic bill so high?"*
> *"Find LLM cost waste in this repo"*

…and the skill triggers automatically. (Skills live in `~/.claude/skills/` and
are picked up on the next session — see the
[Claude Code skills docs](https://code.claude.com/docs).)

To update later: `cd ~/.claude/skills/api-cost-optimizer && git pull`.

## Use it standalone (any agent, or just the CLI)

The analyzer is a plain Python script, so you don't need Claude Code to run it.
Clone anywhere and run:

```bash
git clone https://github.com/ethancohen0/api-cost-optimizer.git
cd api-cost-optimizer

python3 scripts/scan.py /path/to/your/app                 # human-readable report
python3 scripts/scan.py /path/to/your/app --json          # machine-readable
python3 scripts/scan.py /path/to/your/app --calls 50000   # set assumed monthly volume
python3 scripts/scan.py /path/to/your/app --assume-model claude-sonnet-5
```

Run the test suite with `for t in tests/test_*.py; do python3 "$t"; done`.

**Using ChatGPT / another assistant?** Run the `--json` command yourself and
paste the output into your chat with a prompt like: *"Here's a JSON cost report
from my LLM app. For each finding, open the file:line I show you, confirm whether
it's a real issue, and give me the fix."* The JSON carries `file`, `line`,
`per_call_usd`, `per_1k_usd`, `monthly_usd`, `suggestion`, and `detail` for every
finding — everything an assistant needs to help you act on it.

- `--calls N` sets the assumed monthly calls per hot call site that drives the
  **headline monthly** number (default 10,000). The **per-call** and **per-1K**
  figures are exact regardless — only the monthly total depends on this
  assumption.

## Example output

```
  AI API Cost Optimizer
  ------------------------------------------------
  Target:        /path/to/your/app
  Files scanned: 47   LLM call sites: 6
  Assumed volume: 10,000 calls/mo per site (override with --calls)

  Estimated monthly savings:  $489.00  (savings $324.00 + estimated $165.00)
  Uncapped risk exposure:     $1,536.00 (worst-case)

  [H] Wrong model tier  app/api/summarize.py:42
        save: $0.008000/call  $8.00/1K  $160.00/mo
        fix: If the task is simple (classification, extraction, short answers),
             try claude-sonnet-5. Keep claude-opus-4-8 only where reasoning is needed.
  ...
```

## Caveats (read these before quoting a number)

- Dollar figures are **estimates** built on assumptions (call volume, token
  sizes, cache hit rates, trimmable fractions). Per-call and per-1K are exact
  from the pricing table; monthly totals depend on the `--calls` assumption.
  Never present them as measured spend.
- `scripts/pricing.json` has a `last_updated` date. Anthropic prices are verified
  against Anthropic's own reference; **OpenAI prices are approximate** — confirm
  at the vendor's pricing page before a real budget decision.
- Coverage is **Anthropic + OpenAI, Python + JS/TS**. Other providers/frameworks
  (LangChain, Gemini, Bedrock, …) aren't detected yet.
- The analyzer measures **string literals**, including prompts hoisted to a
  module-level constant and passed by name (`system: SYSTEM_PROMPT`) — those are
  resolved across the file, and findings say so in their `detail`. What still
  isn't sized: prompts **assembled at runtime** (concatenated from variables,
  loaded from a file or database, or built by a template function). So a clean
  `oversized_prompt` / `missing_caching` result isn't proof of a lean prompt —
  it may just mean the prompt never exists as a literal in the source.
- **Model resolution.** Every finding carries a `model_resolution` field:
  `literal` (quoted in the call), `constant` (read from a same-file assignment
  — this covers `const MODEL = process.env.ANTHROPIC_MODEL || "claude-opus-4-7"`
  and `os.environ.get("ANTHROPIC_MODEL", "claude-...")`), or `assumed`. When a
  model genuinely can't be resolved statically — say it arrives on a config
  object or from a database — the scanner prices the call with a common
  per-vendor default, **labels the finding `assumed`, demotes it from savings to
  an estimate, and drops its severity**. `meta.assumed_model_sites` counts how
  many call sites this applied to. Override the stand-in with
  `--assume-model <id>`. Treat assumed findings as "worth a look", not as
  costed savings.

## Repo layout

```
api-cost-optimizer/
├── SKILL.md              # instructions Claude follows when the skill is invoked
├── scripts/
│   ├── scan.py           # the analyzer (Python stdlib only)
│   └── pricing.json      # model pricing table, dated
├── references/
│   └── checks.md         # per-check rationale + copy-paste fix snippets
├── tests/                # regression tests (stdlib only, no runner needed)
│   ├── fixtures/         # small repos exercising each detection path
│   └── test_*.py
└── README.md
```

## Contributing

Adding a model or updating prices is a one-line edit in `scripts/pricing.json`
(the `last_updated` date lives there too). New providers/languages mean extending
the `CALL_SIGNATURES` list and detection in `scripts/scan.py`. PRs welcome.

## License

MIT — see [LICENSE](LICENSE).
