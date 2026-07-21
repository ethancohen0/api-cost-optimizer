---
name: api-cost-optimizer
description: >-
  Use when asked to audit, reduce, or find waste in the cost of an app that calls
  LLM APIs (Anthropic/Claude or OpenAI, in Python or JS/TS). Scans a codebase for
  seven cost-waste patterns — oversized prompts, wrong model tier, missing caching,
  ineffective caching, no streaming, redundant calls, uncapped max_tokens — and
  reports estimated monthly savings per fix. Triggers: "AI cost", "LLM cost", "API cost optimizer",
  "why is my OpenAI/Anthropic bill so high", "reduce token spend", "AI FinOps".
---

# AI API Cost Optimizer

Scan a codebase that calls LLM APIs and produce a **cost report with estimated
monthly savings per fix**, presented in the terminal. A bundled Python analyzer
does the deterministic detection and dollar math; you add the judgment.

## When this applies

The target app calls **Anthropic (Claude)** or **OpenAI** from **Python or
JS/TS**. If it uses another provider/framework (LangChain, Gemini, Mistral,
Bedrock, …), say so up front — the analyzer won't detect those call sites, so
coverage will be partial.

## How to run it

1. **Find the target directory.** Default to the current working directory, or
   ask the user which repo/folder to scan if it's ambiguous.

2. **Run the analyzer in JSON mode** from this skill's directory:

   ```bash
   python3 scripts/scan.py <target_dir> --json
   ```

   Optional: `--calls N` sets the assumed monthly call volume per hot call site
   that drives the headline monthly number (default 10,000). If the user knows
   their rough volume, pass it. Otherwise use the default and label it an
   assumption.

3. **Read the JSON.** It has `meta` (files/call-sites scanned, assumptions),
   `totals` (headline monthly savings + risk exposure), and `findings` (each with
   `check`, `severity`, `file`, `line`, `per_call_usd`, `per_1k_usd`,
   `monthly_usd`, `savings_type`, `model`, `model_resolution`, `suggestion`,
   `detail`).

   `model_resolution` says how much to trust a finding's pricing. `literal`
   (quoted in the call) and `constant` (resolved from a same-file assignment,
   e.g. an env-var default) are reliable. `assumed` means the model couldn't be
   determined statically and a vendor default stood in — that dollar figure is a
   placeholder, not a costed number. If `meta.assumed_model_sites` is non-zero,
   **say so in your report** and offer to re-run with `--assume-model <id>` once
   the user says what they actually call. Never present an assumed-model figure
   as a costed saving.

4. **Prune false positives — this is the hybrid step, don't skip it.** The
   analyzer flags candidates mechanically. For the judgment-heavy checks, open
   the flagged `file:line` and read the surrounding code before trusting the
   finding:
   - `wrong_model_tier`: is the task actually simple? A premium model on genuine
     multi-step reasoning, agentic tool use, or hard extraction is *correct* —
     drop the finding. Flag it only when the call looks like classification,
     short extraction, formatting, or a cheap sub-task.
   - `oversized_prompt`: read the prompt. If it's all load-bearing, the trim
     estimate won't hold — downgrade or drop it. The analyzer measures **string
     literals**, including prompts hoisted to a module-level constant and passed
     by name (the `detail` says when it resolved one). Prompts assembled at
     **runtime** — concatenated from variables, loaded from a file or DB, built
     by a template function — still aren't sized, so a clean result here isn't
     proof of no bloat.
   - `redundant_calls`: confirm the loop really issues N independent calls (not,
     say, a retry wrapper) before recommending batching.
   - `no_streaming`: this is UX/latency, not a direct token saving — present it
     honestly as such.
   - `ineffective_caching`: a `cache_control` below the model's minimum cacheable
     length is silently ignored by the API. Check what really sits before the
     breakpoint — tool definitions and few-shot examples render ahead of the
     system prompt and count toward the prefix, so the real prefix can be larger
     than the analyzer could measure. Report it as a **config defect, not a
     saving**: there are no recoverable dollars, and it is excluded from every
     total. The decisive test is runtime — `usage.cache_read_input_tokens`
     staying 0 across repeated calls confirms it.

5. **Present the report in the terminal/chat** (nothing is written to disk):
   - A one-line headline: total estimated monthly savings (savings + estimate),
     clearly tagged as resting on the assumed call volume.
   - The surviving findings ranked by impact, each as: `file:line`, the issue,
     estimated **per-call / per-1K / monthly** savings, and the concrete fix.
   - Keep risk-exposure items (uncapped max_tokens, redundant calls) in a
     separate group from realizable savings — don't add worst-case exposure into
     the headline savings number.
   - Close with the caveats: numbers are estimates, monthly totals depend on the
     volume assumption, and the pricing table has a date (see below).

   You can lightly reformat the analyzer's own text report (run without `--json`)
   if that's clearer, but lead with your pruned, judgment-added version.

## For detailed per-check explanations and fix snippets

Read `references/checks.md` when you need the deeper rationale or copy-pasteable
fix examples for any of the checks. Pull it in on demand — you don't need it
loaded to run a basic scan.

## Honesty rules

- The dollar figures are **estimates built on assumptions** (call volume, token
  sizes, cache hit rates, trimmable fractions). Never present them as measured
  spend. The per-call and per-1K figures are exact from the pricing table; the
  monthly figures are not.
- Pricing drifts. `scripts/pricing.json` carries a `last_updated` date and
  Anthropic prices verified against Anthropic's own reference; OpenAI prices are
  approximate. Mention the date if the user is making a real budget decision, and
  point them to the vendor pricing pages to confirm.
- If the analyzer found zero call sites, say the codebase may not use a detected
  provider/language (or calls are wrapped) rather than implying it's cost-clean.
