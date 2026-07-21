#!/usr/bin/env python3
"""AI API Cost Optimizer — scan a codebase that calls LLM APIs and flag cost waste.

Detects Anthropic + OpenAI (Python and JS/TS) call sites and reports six waste
patterns with per-call, per-1K-call, and assumed-monthly dollar estimates:

  1. oversized_prompt    large static prompt/system literals
  2. wrong_model_tier    premium/mid model where a cheaper tier may suffice
  3. missing_caching     large repeated Anthropic system prompt, no cache_control
  4. no_streaming        long-output call without streaming
  5. redundant_calls     LLM call inside a loop (batch/cache candidate)
  6. uncapped_max_tokens max_tokens unset -> runaway output-cost exposure

The mechanical detection + arithmetic here is deterministic. It is meant to be
paired with a human/LLM judgment pass (see SKILL.md) that reads the flagged code
and prunes false positives — especially for checks 1 and 2.

Usage:
  python scan.py <target_dir> [--calls N] [--json]

  --calls N   assumed monthly calls per hot call site for the headline number
              (default 10000). Per-call / per-1K figures are exact regardless.
  --json      emit machine-readable JSON (what the skill consumes). Default is
              a human-readable terminal report.

Stdlib only. No third-party dependencies.
"""
import argparse
import bisect
import json
import os
import re
import sys
from pathlib import Path

# --- tunable constants -------------------------------------------------------
DEFAULT_MONTHLY_CALLS = 10_000
CHARS_PER_TOKEN = 4                    # rough industry approximation
OVERSIZED_PROMPT_CHARS = 6_000         # ~1,500 tokens: flag as oversized candidate
OVERSIZED_REDUCIBLE_FRAC = 0.40        # assume ~40% of an oversized prompt is trimmable
CACHE_MIN_PROMPT_CHARS = 4_000         # ~1,000 tokens: worth caching if repeated (Anthropic)
CACHE_DISCOUNT = 0.90                  # cache reads cost ~0.1x -> ~90% saving on cached tokens
CACHE_HIT_RATE = 0.80                  # assumed fraction of calls that hit a warm cache
ASSUMED_INPUT_TOKENS = 1_500           # fallback when prompt size can't be measured
ASSUMED_OUTPUT_TOKENS = 500            # fallback output length for cost math
LOOP_LOOKBACK_LINES = 20               # how far above a call to look for an enclosing loop

# Fallback when a call site's model can't be resolved at all. Production code
# usually reads the ID from config, so refusing to price those calls silently
# drops the most valuable check (wrong_model_tier). We assume a common default
# per vendor instead, and label every finding derived from it as assumed.
DEFAULT_ASSUMED_MODEL = {
    "anthropic": "claude-opus-4-8",
    "openai": "gpt-4o",
}

SKIP_DIRS = {
    "node_modules", ".venv", "venv", "env", ".git", "dist", "build", ".next",
    "__pycache__", ".mypy_cache", ".pytest_cache", ".tox", "coverage",
    ".turbo", "out", "vendor", ".idea", ".vscode",
}
SCAN_EXTS = {".py", ".js", ".ts", ".jsx", ".tsx", ".mjs", ".cjs"}

# Call-site signatures. Each maps a regex (locating the method name up to its
# opening paren) to the vendor it belongs to. The capture is only used to find
# the '(' — argument parsing happens on the balanced block after it.
CALL_SIGNATURES = [
    (re.compile(r"\.messages\.create\s*\("), "anthropic"),
    (re.compile(r"\.messages\.stream\s*\("), "anthropic"),
    (re.compile(r"\.chat\.completions\.create\s*\("), "openai"),
    (re.compile(r"\.responses\.create\s*\("), "openai"),
    (re.compile(r"\bChatCompletion\.create\s*\("), "openai"),      # legacy openai<1.0
    (re.compile(r"\bcompletions\.create\s*\("), "openai"),
]
# Whether the matched signature is itself a streaming call (check #4 then N/A).
STREAM_SIGNATURES = (".messages.stream",)

LOOP_PY = re.compile(r"^\s*(for|while)\b")
LOOP_JS = re.compile(r"\b(for|while)\s*\(|\.(map|forEach|flatMap)\s*\(")


# --- pricing -----------------------------------------------------------------
def load_pricing(script_dir):
    with open(script_dir / "pricing.json", encoding="utf-8") as fh:
        return json.load(fh)


def lookup_model(model_str, pricing):
    """Longest-substring match of a model string against the pricing table."""
    if not model_str:
        return None, None
    norm = model_str.lower().strip()
    best_key, best_len = None, -1
    for key in pricing["models"]:
        if key in norm and len(key) > best_len:
            best_key, best_len = key, len(key)
    if best_key is None:
        return None, None
    return best_key, pricing["models"][best_key]


# --- lightweight source parsing ----------------------------------------------
def extract_balanced(text, i):
    """Return text[i:j+1] where text[i] == '(' and j is its matching ')'.

    String-aware so parens inside quotes are ignored. Handles ' " ` and triple
    quotes. Returns to end-of-string if unbalanced (truncated file)."""
    n = len(text)
    depth = 0
    j = i
    quote = None
    triple = False
    while j < n:
        c = text[j]
        if quote is not None:
            if c == "\\":
                j += 2
                continue
            if triple:
                if text[j:j + 3] == quote * 3:
                    quote = None
                    triple = False
                    j += 3
                    continue
            elif c == quote:
                quote = None
            j += 1
            continue
        if c in "\"'`":
            if text[j:j + 3] == c * 3:
                quote, triple = c, True
                j += 3
            else:
                quote = c
                j += 1
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return text[i:j + 1]
        j += 1
    return text[i:]


def string_literals(block):
    """Extract the contents of string literals within a call-argument block."""
    out = []
    n = len(block)
    j = 0
    while j < n:
        c = block[j]
        if c in "\"'`":
            if block[j:j + 3] == c * 3:
                q = c * 3
                k = block.find(q, j + 3)
                if k == -1:
                    break
                out.append(block[j + 3:k])
                j = k + 3
                continue
            k = j + 1
            buf = []
            while k < n:
                if block[k] == "\\":
                    k += 2
                    continue
                if block[k] == c:
                    break
                buf.append(block[k])
                k += 1
            out.append("".join(buf))
            j = k + 1
            continue
        j += 1
    return out


# An assignment immediately preceding a string literal: `NAME =`, with an
# optional TS type annotation (`const NAME: string = "..."`).
ASSIGN_TAIL_RE = re.compile(r"""([A-Za-z_$][\w$]*)\s*(?::\s*[\w\[\]<>.,| ]+)?\s*=\s*$""")
IDENT_REF_RE = re.compile(r"""\b([A-Za-z_$][\w$]*)\b""")

MODEL_RE = re.compile(r"""\bmodel\b\s*[:=]\s*['"]([^'"]+)['"]""")
# `model: MODEL` / `model=self.model` — the model passed as an identifier.
MODEL_IDENT_RE = re.compile(r"""\bmodel\b\s*[:=]\s*([A-Za-z_$][\w$.]*)""")
STR_LIT_RE = re.compile(r"""['"]([^'"]+)['"]""")
MAXTOK_PRESENT_RE = re.compile(r"\b(?:max_tokens|max_completion_tokens|maxTokens)\b")
MAXTOK_VAL_RE = re.compile(r"\b(?:max_tokens|max_completion_tokens|maxTokens)\b\s*[:=]\s*(\d+)")
STREAM_TRUE_RE = re.compile(r"\bstream\b\s*[:=]\s*(?:True|true)\b")


def collect_string_constants(text):
    """Map identifier -> string literals assigned to it anywhere in the file.

    Prompts are usually hoisted to a module-level constant and passed to the
    call by name, so sizing only the literals inside the call parentheses
    measures them as zero. Scanning file-wide lets the size-driven checks see
    the real prompt. Quote-aware (handles ' " ` and triple quotes)."""
    consts = {}
    n = len(text)
    j = 0
    while j < n:
        c = text[j]
        if c in "\"'`":
            if text[j:j + 3] == c * 3:
                q = c * 3
                k = text.find(q, j + 3)
                if k == -1:
                    break
                content, end = text[j + 3:k], k + 3
            else:
                k = j + 1
                buf = []
                while k < n:
                    ch = text[k]
                    if ch == "\\":
                        k += 2
                        continue
                    if ch == c:
                        break
                    if ch == "\n" and c != "`":   # unterminated single-line string
                        break
                    buf.append(ch)
                    k += 1
                content, end = "".join(buf), k + 1
            m = ASSIGN_TAIL_RE.search(text[max(0, j - 160):j])
            if m:
                consts.setdefault(m.group(1), []).append(content)
            j = end
            continue
        j += 1
    return consts


def referenced_constants(block, constants):
    """String literals reachable from identifiers named inside this call block."""
    out = []
    for ident in set(IDENT_REF_RE.findall(block)):
        out.extend(constants.get(ident, ()))
    return out


def assignment_literals(text, ident):
    """String literals from module-level assignments to `ident` in this file.

    Only the last dotted segment is matched, so `self.model` resolves via a
    `model = "..."` assignment. Returns every literal on the right-hand side,
    in source order — the caller decides which one is actually a model ID."""
    name = re.escape(ident.split(".")[-1])
    out = []
    for m in re.finditer(rf"\b{name}\b\s*[:=]\s*([^\n;]+)", text):
        out.extend(STR_LIT_RE.findall(m.group(1)))
    return out


def resolve_model(block, text, vendor, pricing, assume_override=None):
    """Resolve a call site's model to a pricing entry.

    Returns (model_key, price, resolution) where resolution is one of:
      literal   quoted model string in the call itself
      constant  call passes an identifier, resolved via a same-file assignment
                (covers `MODEL = process.env.X || "claude-opus-4-7"` and
                 `MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-...")`)
      assumed   unresolvable — a vendor default stands in, and every finding
                built from it is labelled so the report can disclose it

    Candidate literals are matched against the pricing table rather than taken
    by position, so an env-var *name* is never mistaken for a model ID.
    """
    m = MODEL_RE.search(block)
    if m:
        key, price = lookup_model(m.group(1), pricing)
        if price:
            return key, price, "literal"
        # Quoted but unrecognised (e.g. a fine-tune or a model newer than the
        # pricing table). Don't silently substitute a different model's prices.
    else:
        ident_m = MODEL_IDENT_RE.search(block)
        if ident_m:
            for lit in assignment_literals(text, ident_m.group(1)):
                key, price = lookup_model(lit, pricing)
                if price:
                    return key, price, "constant"

    fallback = assume_override or DEFAULT_ASSUMED_MODEL.get(vendor)
    key, price = lookup_model(fallback, pricing)
    return key, price, "assumed"


def line_index(text):
    """Offsets where each line starts, for offset -> line-number lookup."""
    starts = [0]
    for m in re.finditer(r"\n", text):
        starts.append(m.end())
    return starts


def line_of(starts, offset):
    return bisect.bisect_right(starts, offset)  # 1-based line number


def indent_of(line):
    return len(line) - len(line.lstrip(" \t"))


def in_loop(lines, call_line_no):
    """Heuristic: is there an enclosing loop above this call at lower indent?"""
    idx = call_line_no - 1  # 0-based index of the call's line
    if idx < 0 or idx >= len(lines):
        return False
    call_indent = indent_of(lines[idx])
    lo = max(0, idx - LOOP_LOOKBACK_LINES)
    for k in range(idx - 1, lo - 1, -1):
        line = lines[k]
        if not line.strip():
            continue
        ind = indent_of(line)
        if ind < call_indent and (LOOP_PY.match(line) or LOOP_JS.search(line)):
            return True
    return False


# --- finding construction ----------------------------------------------------
def price_per_token(price_entry, kind):
    return price_entry[kind] / 1_000_000.0


def make_finding(check, severity, savings_type, rel, line, model_key,
                 per_call, suggestion, detail, assumed_calls,
                 model_resolution="literal"):
    per_call = round(max(per_call, 0.0), 8)
    monthly = (0.0 if savings_type in ("ux", "correctness")
               else round(per_call * assumed_calls, 4))
    return {
        "check": check,
        "severity": severity,
        # savings | estimate | risk | ux | correctness
        # correctness = a config defect with no recoverable dollars; excluded
        # from every total so it can never inflate the headline.
        "savings_type": savings_type,
        "file": rel,
        "line": line,
        "model": model_key,
        "model_resolution": model_resolution,  # literal | constant | assumed
        "per_call_usd": per_call,
        "per_1k_usd": round(per_call * 1_000, 4),
        "monthly_usd": monthly,
        "suggestion": suggestion,
        "detail": detail,
    }


def analyze_call(vendor, sig_text, block, rel, line, looped, pricing,
                 assumed_calls, text="", assume_override=None, constants=None):
    findings = []
    is_stream_call = any(s in sig_text for s in STREAM_SIGNATURES)

    model_key, price, resolution = resolve_model(
        block, text, vendor, pricing, assume_override)
    assumed = resolution == "assumed"
    # An assumed model can't support a hard savings claim — demote those
    # findings to the softer "estimate" bucket so the headline stays honest.
    def bucket(kind):
        return "estimate" if assumed and kind == "savings" else kind

    inline = string_literals(block)
    # Prompts hoisted to a module-level constant and passed by name are part of
    # this call's payload even though they aren't inside the parentheses.
    resolved = referenced_constants(block, constants or {})
    literals = inline + resolved
    max_literal_chars = max((len(s) for s in literals), default=0)
    total_literal_chars = sum(len(s) for s in literals)
    # True when the largest prompt came from a constant rather than the call.
    from_constant = bool(resolved) and max(
        (len(s) for s in resolved), default=0) > max(
        (len(s) for s in inline), default=0)
    origin_note = " (resolved from a same-file constant)" if from_constant else ""

    has_maxtok = bool(MAXTOK_PRESENT_RE.search(block))
    maxtok_m = MAXTOK_VAL_RE.search(block)
    maxtok_val = int(maxtok_m.group(1)) if maxtok_m else None
    has_stream = is_stream_call or bool(STREAM_TRUE_RE.search(block))
    has_cache = "cache_control" in block

    # Token estimates for cost math.
    est_input = max(total_literal_chars // CHARS_PER_TOKEN, ASSUMED_INPUT_TOKENS)
    if maxtok_val is not None:
        est_output = min(maxtok_val, ASSUMED_OUTPUT_TOKENS) if maxtok_val < ASSUMED_OUTPUT_TOKENS else ASSUMED_OUTPUT_TOKENS
    else:
        est_output = ASSUMED_OUTPUT_TOKENS

    # 1. Oversized prompt --------------------------------------------------
    if max_literal_chars >= OVERSIZED_PROMPT_CHARS:
        tok = max_literal_chars // CHARS_PER_TOKEN
        reducible = tok * OVERSIZED_REDUCIBLE_FRAC
        per_call = reducible * price_per_token(price, "input")
        findings.append(make_finding(
            "oversized_prompt", "medium", "estimate", rel, line, model_key, per_call,
            "Trim the static prompt/context, move rarely-needed instructions out, "
            "or split into a cacheable prefix + small variable suffix.",
            f"~{tok:,}-token static prompt{origin_note}. Estimate assumes ~"
            f"{int(OVERSIZED_REDUCIBLE_FRAC*100)}% is trimmable — verify by reading the prompt."
            + (f" Priced at assumed model {model_key} (actual model not resolvable)."
               if assumed else ""),
            assumed_calls, resolution))

    # 2. Wrong model tier --------------------------------------------------
    if price.get("suggest"):
        alt_key, alt = lookup_model(price["suggest"], pricing)
        if alt:
            cur = est_input * price_per_token(price, "input") + est_output * price_per_token(price, "output")
            new = est_input * price_per_token(alt, "input") + est_output * price_per_token(alt, "output")
            per_call = cur - new
            if per_call > 0:
                # An assumed model is a weaker signal — don't rank it "high".
                sev = "medium" if assumed else ("high" if price["tier"] == "premium" else "low")
                findings.append(make_finding(
                    "wrong_model_tier", sev, bucket("savings"), rel, line, model_key, per_call,
                    f"If the task is simple (classification, extraction, short answers), "
                    f"try {alt_key}. Keep {model_key} only where its reasoning is needed.",
                    (f"Model not resolvable at this call site — priced as {model_key} "
                     f"({price['tier']} tier) by assumption. Re-run with "
                     f"--assume-model <id> if that's wrong. "
                     if assumed else
                     f"{model_key} ({price['tier']} tier"
                     + (", read from a same-file constant" if resolution == "constant" else "")
                     + ") ")
                    + f"at ~{est_input:,} in / ~{est_output} out tokens/call. Savings shown vs "
                    f"{alt_key}. Judgment call — confirm the task genuinely needs the premium "
                    f"tier before switching.",
                    assumed_calls, resolution))

    # 3. Missing caching (Anthropic) --------------------------------------
    # Anthropic ignores cache_control below a per-model prefix length, so the
    # model's own minimum gates this check: recommending a cache that cannot
    # take effect is unactionable advice. Fall back to the generic heuristic
    # for models with no published figure.
    prefix_tok = max_literal_chars // CHARS_PER_TOKEN
    min_cache_tok = price.get("min_cacheable_tokens")
    cache_floor = min_cache_tok or (CACHE_MIN_PROMPT_CHARS // CHARS_PER_TOKEN)

    if vendor == "anthropic" and not has_cache and prefix_tok >= cache_floor:
        tok = max_literal_chars // CHARS_PER_TOKEN
        per_call = tok * price_per_token(price, "input") * CACHE_DISCOUNT * CACHE_HIT_RATE
        findings.append(make_finding(
            "missing_caching", "medium", bucket("savings"), rel, line, model_key, per_call,
            "Add cache_control:{type:'ephemeral'} to the large stable system/prompt "
            "block so repeated calls read it at ~10% cost.",
            f"~{tok:,}-token static prompt{origin_note} with no cache_control. Savings assume a warm "
            f"cache ~{int(CACHE_HIT_RATE*100)}% of calls; only pays off when this prefix "
            f"repeats across requests within the cache TTL."
            + (f" Priced at assumed model {model_key}." if assumed else ""),
            assumed_calls, resolution))

    # 3b. Ineffective caching (Anthropic) ----------------------------------
    # cache_control is present but the prefix is too short for the model to
    # honour it. The API doesn't error — it just never caches, so the code
    # reads as if this optimisation is live when it isn't. Nothing is
    # recoverable here, so it carries no dollar figure; the cost is the false
    # belief. Requires a confidently-resolved model — an assumed one can't
    # support a definitive "this is broken" claim.
    if (vendor == "anthropic" and has_cache and min_cache_tok
            and not assumed and 0 < prefix_tok < min_cache_tok):
        findings.append(make_finding(
            "ineffective_caching", "medium", "correctness", rel, line, model_key, 0.0,
            f"Either drop the cache_control (it does nothing here), or grow the cached "
            f"prefix past {min_cache_tok:,} tokens — e.g. move tool definitions and "
            f"few-shot examples above the breakpoint — so the cache actually fills.",
            f"cache_control is set on a ~{prefix_tok:,}-token prefix{origin_note}, but "
            f"{model_key} silently ignores caching below {min_cache_tok:,} tokens. No "
            f"error is raised and cache_creation_input_tokens stays 0, so this reads as "
            f"a working optimisation while every call pays full input price. Verify with "
            f"usage.cache_read_input_tokens — if it never rises above 0, this is why.",
            assumed_calls, resolution))

    # 4. No streaming ------------------------------------------------------
    if not has_stream and (maxtok_val is None or maxtok_val >= 1000):
        findings.append(make_finding(
            "no_streaming", "low", "ux", rel, line, model_key, 0.0,
            "Stream long-output calls (stream=True / .messages.stream) for better perceived "
            "latency and the ability to cancel early.",
            "Long-output call without streaming. No direct token savings, but streaming "
            "improves UX and lets you abort runaway generations — an indirect cost lever.",
            assumed_calls, resolution))

    # 5. Redundant calls (in a loop) --------------------------------------
    if looped:
        findings.append(make_finding(
            "redundant_calls", "medium", "risk", rel, line, model_key, 0.0,
            "Batch these calls, dedupe identical prompts, or hoist repeated context out "
            "of the loop (and cache it). Consider the Batch API for non-latency-sensitive work.",
            "LLM call inside a loop — cost scales with iteration count. If each call repeats a "
            "large shared prefix, caching or batching cuts it sharply.",
            assumed_calls, resolution))

    # 6. Uncapped max_tokens ----------------------------------------------
    if not has_maxtok and vendor in ("anthropic", "openai"):
        cap = pricing.get("suggested_output_cap_tokens", 1024)
        ceiling = pricing.get("assumed_uncapped_output_tokens", 4096)
        per_call = max(ceiling - cap, 0) * price_per_token(price, "output")
        findings.append(make_finding(
            "uncapped_max_tokens", "medium", "risk", rel, line, model_key, per_call,
            f"Set an explicit max_tokens (e.g. ~{cap}) sized to the real output you need.",
            f"No max_tokens set — exposure shown is worst-case output ({ceiling:,} vs a "
            f"~{cap}-token cap). Not guaranteed spend, but an uncapped runaway risk."
            + (f" Priced at assumed model {model_key}." if assumed else ""),
            assumed_calls, resolution))

    return findings


# --- scanning ----------------------------------------------------------------
def scan_file(path, root, pricing, assumed_calls, assume_override=None):
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except (OSError, UnicodeError):
        return [], 0
    # Cheap pre-filter: skip files with no plausible call site.
    if ".create(" not in text and ".stream(" not in text:
        return [], 0

    starts = line_index(text)
    lines = text.splitlines()
    rel = str(path.relative_to(root))
    findings = []
    constants = collect_string_constants(text)

    # Collect call sites keyed by their opening-paren offset so overlapping
    # signatures (e.g. `.chat.completions.create(` and the legacy
    # `completions.create(`) don't double-count the same call. Keep the
    # earliest-starting (most specific) signature per site.
    sites = {}  # open_idx -> (match_start, vendor)
    for regex, vendor in CALL_SIGNATURES:
        for m in regex.finditer(text):
            open_idx = text.index("(", m.start())
            existing = sites.get(open_idx)
            if existing is None or m.start() < existing[0]:
                sites[open_idx] = (m.start(), vendor)

    for open_idx, (match_start, vendor) in sorted(sites.items()):
        block = extract_balanced(text, open_idx)
        line = line_of(starts, match_start)
        looped = in_loop(lines, line)
        findings.extend(analyze_call(
            vendor, text[match_start:open_idx], block, rel, line, looped,
            pricing, assumed_calls, text, assume_override, constants))
    return findings, len(sites)


def walk(root):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
        for name in filenames:
            if Path(name).suffix in SCAN_EXTS:
                yield Path(dirpath) / name


def run(root, assumed_calls, pricing, assume_override=None):
    all_findings = []
    files_scanned = 0
    total_calls = 0
    for path in walk(root):
        files_scanned += 1
        f, c = scan_file(path, root, pricing, assumed_calls, assume_override)
        all_findings.extend(f)
        total_calls += c

    # Distinct call sites whose model had to be assumed — disclosed in the
    # report so an all-assumed run is never mistaken for a precise one.
    assumed_sites = len({
        (f["file"], f["line"]) for f in all_findings
        if f.get("model_resolution") == "assumed"
    })

    order = {"high": 0, "medium": 1, "low": 2}
    all_findings.sort(key=lambda x: (order.get(x["severity"], 3), -x["monthly_usd"]))

    savings = sum(f["monthly_usd"] for f in all_findings if f["savings_type"] == "savings")
    estimate = sum(f["monthly_usd"] for f in all_findings if f["savings_type"] == "estimate")
    risk = sum(f["monthly_usd"] for f in all_findings if f["savings_type"] == "risk")

    return {
        "meta": {
            "target": str(root),
            "files_scanned": files_scanned,
            "call_sites": total_calls,
            "assumed_monthly_calls": assumed_calls,
            "assumed_model_sites": assumed_sites,
            "pricing_last_updated": pricing.get("last_updated"),
            "note": "Monthly figures apply the assumed-calls volume to per-call estimates; "
                    "per_call_usd and per_1k_usd are exact from the pricing table. "
                    "Have Claude read flagged code to prune false positives (esp. "
                    "oversized_prompt and wrong_model_tier). Findings carry "
                    "model_resolution: literal (model quoted in the call), constant "
                    "(read from a same-file assignment, e.g. an env-var default), or "
                    "assumed (unresolvable — a vendor default was substituted and the "
                    "finding demoted to an estimate; override with --assume-model).",
        },
        "totals": {
            "monthly_savings_usd": round(savings, 2),
            "monthly_savings_estimate_usd": round(estimate, 2),
            "monthly_risk_exposure_usd": round(risk, 2),
            "headline_monthly_savings_usd": round(savings + estimate, 2),
        },
        "findings": all_findings,
    }


# --- text report -------------------------------------------------------------
LABELS = {
    "oversized_prompt": "Oversized prompt",
    "wrong_model_tier": "Wrong model tier",
    "missing_caching": "Missing caching",
    "ineffective_caching": "Ineffective caching (below model minimum)",
    "no_streaming": "No streaming",
    "redundant_calls": "Redundant calls (in loop)",
    "uncapped_max_tokens": "Uncapped max_tokens",
}


def print_text(result):
    m = result["meta"]
    t = result["totals"]
    print("\n  AI API Cost Optimizer")
    print("  " + "-" * 48)
    print(f"  Target:        {m['target']}")
    print(f"  Files scanned: {m['files_scanned']}   LLM call sites: {m['call_sites']}")
    print(f"  Assumed volume: {m['assumed_monthly_calls']:,} calls/mo per site "
          f"(override with --calls)")
    print(f"  Pricing table:  {m['pricing_last_updated']}")
    if m.get("assumed_model_sites"):
        print(f"  Assumed model:  {m['assumed_model_sites']} call site(s) had no resolvable "
              f"model ID —\n                  priced with a vendor default "
              f"(override with --assume-model).")
    print()
    if not result["findings"]:
        print("  No waste patterns detected. ✓\n")
        return
    print(f"  Estimated monthly savings:  ${t['headline_monthly_savings_usd']:,.2f}"
          f"  (savings ${t['monthly_savings_usd']:,.2f} + estimated ${t['monthly_savings_estimate_usd']:,.2f})")
    print(f"  Uncapped risk exposure:     ${t['monthly_risk_exposure_usd']:,.2f} (worst-case)")
    print()
    for f in result["findings"]:
        label = LABELS.get(f["check"], f["check"])
        tag = {"savings": "save", "estimate": "~save", "risk": "risk",
               "ux": "ux", "correctness": "bug"}[f["savings_type"]]
        mark = "  (model assumed)" if f.get("model_resolution") == "assumed" else ""
        head = f"  [{f['severity'][:1].upper()}] {label}  {f['file']}:{f['line']}{mark}"
        print(head)
        if f["savings_type"] == "ux":
            print(f"        {tag}: latency/UX only")
        elif f["savings_type"] == "correctness":
            print(f"        {tag}: config defect — no recoverable spend, but not "
                  f"doing what it looks like")
        else:
            print(f"        {tag}: ${f['per_call_usd']:.6f}/call  "
                  f"${f['per_1k_usd']:.2f}/1K  ${f['monthly_usd']:,.2f}/mo")
        print(f"        fix: {f['suggestion']}")
        print()
    print("  Numbers are estimates. Review flagged code before acting; volume assumptions")
    print("  drive the monthly totals. Pricing may drift — see scripts/pricing.json.\n")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Scan a codebase for LLM API cost waste.")
    ap.add_argument("target", help="directory to scan")
    ap.add_argument("--calls", type=int, default=DEFAULT_MONTHLY_CALLS,
                    help="assumed monthly calls per hot call site (default 10000)")
    ap.add_argument("--json", action="store_true", help="emit JSON instead of a text report")
    ap.add_argument("--assume-model", default=None, metavar="ID",
                    help="model ID to price call sites whose model can't be resolved "
                         "(default: a per-vendor common model). Such findings are "
                         "labelled 'assumed' and reported as estimates.")
    args = ap.parse_args(argv)

    root = Path(args.target).expanduser().resolve()
    if not root.exists():
        ap.error(f"target not found: {root}")
    if root.is_file():
        root = root.parent

    script_dir = Path(__file__).resolve().parent
    pricing = load_pricing(script_dir)
    if args.assume_model and not lookup_model(args.assume_model, pricing)[1]:
        ap.error(f"--assume-model: unknown model '{args.assume_model}'. "
                 f"Known: {', '.join(sorted(pricing['models']))}")
    result = run(root, args.calls, pricing, args.assume_model)

    if args.json:
        json.dump(result, sys.stdout, indent=2)
        sys.stdout.write("\n")
    else:
        print_text(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
