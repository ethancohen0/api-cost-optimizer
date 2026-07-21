# The checks — rationale and fixes

Deep reference for each waste pattern the analyzer flags. Pull this in when you
need the "why" or a copy-pasteable fix. All prices are per 1,000,000 tokens; see
`scripts/pricing.json` for the table and its date.

---

## 1. `oversized_prompt` — large static prompt/context

**What it flags:** a string literal in the call above ~1,500 tokens (~6,000
chars). Big system prompts and inlined context get resent on every call and are
billed as input tokens each time.

**Why it wastes money:** input tokens are charged per call. A 4,000-token system
prompt on Claude Opus ($5/MTok in) costs $0.02/call *just for the prompt* —
$200/mo at 10K calls, before the actual request.

**How to judge it:** open the prompt. Is every line load-bearing? Boilerplate,
repeated examples, stale instructions, and verbose formatting rules are the
usual fat. The analyzer only sees **literals** — prompts assembled from variables
won't be measured, so absence of this finding isn't proof of a lean prompt.

**Fixes:**
- Trim ruthlessly. Move rarely-triggered instructions into a tool description or
  a conditional branch instead of the always-on system prompt.
- Split into a stable cacheable prefix + a small variable suffix, then cache the
  prefix (see check 3).
- For few-shot examples, test whether fewer examples hold quality.

---

## 2. `wrong_model_tier` — premium model for a simple task

**What it flags:** a call using a premium- or mid-tier model that has a cheaper
same-vendor alternative. Savings shown = current per-call cost minus the cheaper
model's, at estimated token sizes.

**Why it wastes money:** tier price gaps are large. Claude Opus is $5/$25;
Sonnet $3/$15; Haiku $1/$5. GPT-4o is $2.50/$10; GPT-4o-mini $0.15/$0.60 — a
~16× input gap. Classification, extraction, routing, short rewrites, and cheap
sub-tasks rarely need the top tier.

**How to judge it — this is the highest-judgment check:** a premium model is the
*right* call for genuine multi-step reasoning, agentic tool loops, hard code
generation, or nuanced long-form work. Only recommend a downgrade when the call
truly looks simple. Read the prompt and the surrounding logic before trusting
the flag; drop it otherwise. The best move is often "A/B this specific call on
the cheaper tier against your eval set," not a blanket switch.

**Fixes:**
- Route by task: cheap tier for classification/extraction/formatting, premium
  only where reasoning quality is proven to matter.
- Anthropic: `claude-opus-4-8` → `claude-sonnet-5` → `claude-haiku-4-5`.
- OpenAI: `gpt-4`/`gpt-4-turbo` → `gpt-4o` → `gpt-4o-mini`; `o1` → `o1-mini`.

---

## 3. `missing_caching` — large repeated Anthropic prompt, no `cache_control`

**What it flags (Anthropic only):** a static prompt with no `cache_control` in
the call, where the prompt is long enough that the model would actually cache it
(see the minimums in check 3b). OpenAI prompt caching is automatic, so this check
is Anthropic-specific.

**Why it wastes money:** cache reads cost ~10% of the input price. A stable
50KB system prompt reused across calls, cached, is ~90% cheaper on the cached
span after the first write (writes cost ~1.25×). Breakeven is ~2 calls.

**How to judge it:** caching only pays off when the prefix actually *repeats*
across requests within the cache TTL (5 min default, 1 h optional). A prompt
that's unique per call can't be cached. Confirm the big block is stable and
reused. Also: caching is a prefix match — anything volatile (timestamps, user
IDs) placed before the cached block breaks it.

**Fix:**
```python
system=[{
    "type": "text",
    "text": LARGE_STABLE_PROMPT,
    "cache_control": {"type": "ephemeral"},   # ~90% off this span on cache reads
}]
```
Keep volatile content *after* the cached block. Verify with
`response.usage.cache_read_input_tokens` > 0.

---

## 3b. `ineffective_caching` — `cache_control` below the model's minimum

**What it flags (Anthropic only):** `cache_control` is present, but the cached
prefix is shorter than the model's **minimum cacheable length**. Anthropic
silently ignores the marker below that threshold — no error, no cache write, no
cache read. Every call pays full input price while the code reads as though
caching is live. This is the inverse of check 3, and in practice the more
dangerous one: a missing optimisation looks like a gap, but a broken one looks
*solved*.

| Model | Minimum cacheable prefix |
|---|---:|
| Opus 4.8 / 4.7 / 4.6 / 4.5, Haiku 4.5 | 4,096 tokens |
| Fable 5, Sonnet 4.6, Haiku 3.5, Haiku 3 | 2,048 tokens |
| Sonnet 4.5 / 4 / 3.7 | 1,024 tokens |

The same prompt can cache on one model and silently not on another — a 3,000
token prefix caches on Sonnet 4.5 and does nothing on Opus 4.8. Migrating a
working cache from Sonnet to Opus breaks it with no signal.

**Why there's no dollar figure:** nothing is recoverable. You aren't being
overcharged relative to the un-cached path — the write premium is never charged
either. The cost is the false belief, plus whatever decisions rest on it. The
check is reported as a config defect and excluded from every savings total.

**How to judge it:** confirm what actually sits before the breakpoint. The
analyzer sizes string literals (including same-file constants), so a prefix
assembled at runtime may be larger than it can measure — if tool definitions or
few-shot examples render ahead of the marker, the real prefix may clear the
minimum. The authoritative check is at runtime.

**Fix — verify first:**
```python
print(response.usage.cache_creation_input_tokens)  # 0 on every call?
print(response.usage.cache_read_input_tokens)      # never rises above 0?
```
If both stay 0 across repeated identical-prefix calls, the marker is dead. Then
either **remove it** (it is doing nothing, and implies an optimisation you don't
have), or **grow the cached prefix past the minimum** by moving stable content —
tool definitions, few-shot examples, reference material — above the breakpoint.
Padding a prompt purely to reach the threshold is usually a losing trade: you pay
for the padding tokens on every cache read.

---

## 4. `no_streaming` — long-output call without streaming

**What it flags:** a non-streaming call with a high or unset `max_tokens`.

**Why it's here (be honest):** streaming does **not** reduce token cost. It's on
the list because it improves perceived latency and lets you cancel a runaway
generation early — an *indirect* cost lever, not a direct saving. Present it as
UX/latency, and the analyzer reports `$0` direct savings for it.

**Fix:** use `stream=True` / `client.messages.stream(...)` for user-facing,
long-output calls; use `.get_final_message()` / `.finalMessage()` to still get
the whole response. Large `max_tokens` also *requires* streaming to avoid SDK
HTTP timeouts.

---

## 5. `redundant_calls` — LLM call inside a loop

**What it flags:** a call site with an enclosing `for`/`while` (Python) or
`for`/`while`/`.map`/`.forEach` (JS/TS) at lower indentation.

**Why it wastes money:** cost scales linearly with iterations, and loops often
resend the same large prefix every time, or make calls that could be combined.

**How to judge it:** confirm the loop issues N genuinely independent calls, not a
retry/backoff wrapper around one logical call. Then look at whether the calls
share a big prefix (→ cache it) or could be one request.

**Fixes:**
- Batch: combine multiple items into one prompt where the task allows.
- Cache the shared prefix (check 3) so each iteration reads it cheaply.
- For non-latency-sensitive bulk work, use the **Batch API** — 50% off (Anthropic
  `messages.batches`; OpenAI batch endpoint).
- Dedupe identical prompts with a memo/cache layer.

---

## 6. `uncapped_max_tokens` — no output cap

**What it flags:** a call with no `max_tokens` / `max_completion_tokens`. The
number shown is **worst-case exposure** (a runaway to the assumed ceiling vs a
sane cap × output price), not expected spend.

**Why it matters:** output tokens are the expensive side (e.g. $25/MTok on Opus,
5× the input rate). An unbounded generation — or a prompt-injection that coaxes a
long output — can spike a bill. A cap is cheap insurance.

**How to judge it:** this is a risk flag, not a guaranteed saving — keep it out of
the headline savings total. Recommend a cap sized to the real output the feature
needs.

**Fix:** set an explicit `max_tokens` (Anthropic) / `max_tokens` or
`max_completion_tokens` (OpenAI) to the smallest value that comfortably fits the
expected response.

---

## The volume assumption

Monthly figures = per-call estimate × assumed calls/site (default 10,000, set
with `--calls N`). Per-call and per-1K figures are exact from the pricing table.
Always label the monthly headline as resting on the volume assumption; if the
user knows their real per-endpoint volume, rerun with `--calls` for a grounded
number.
