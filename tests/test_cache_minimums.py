#!/usr/bin/env python3
"""Tests for model-aware prompt-cache minimums.

Anthropic silently ignores `cache_control` when the cached prefix is shorter
than the model's minimum cacheable length (4,096 tokens on Opus 4.x, 2,048 on
Sonnet 4.6 / Fable 5, 1,024 on older Sonnets). No error, no cache write, no
cache read — the code just reads as though caching works.

Two behaviours are covered:
  1. ineffective_caching — a marker below the minimum is flagged as a no-op.
  2. missing_caching must respect the same minimum, so the scanner never
     recommends adding a cache_control that could not possibly take effect.

Run: python3 tests/test_cache_minimums.py
"""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCAN = ROOT / "scripts" / "scan.py"
FIXTURES = Path(__file__).resolve().parent / "fixtures"

failures = []
passes = 0


def check(name, cond, detail=""):
    global passes
    if cond:
        passes += 1
        print(f"  PASS  {name}")
    else:
        failures.append(f"{name}: {detail}")
        print(f"  FAIL  {name}  {detail}")


def scan(target, *extra):
    out = subprocess.run(
        [sys.executable, str(SCAN), str(target), "--json", *extra],
        capture_output=True, text=True, check=True,
    )
    return json.loads(out.stdout)


def findings_for(result, filename, check_name):
    return [f for f in result["findings"]
            if Path(f["file"]).name == filename and f["check"] == check_name]


print("\ncache minimums")
print("-" * 60)

res = scan(FIXTURES)

# 1. A ~500-token prefix marked with cache_control on Opus 4.8 (min 4,096).
inef = findings_for(res, "ineffective_cache.js", "ineffective_caching")
check("below-minimum cache_control is flagged as ineffective",
      len(inef) == 1, f"got {len(inef)} findings")
if inef:
    f = inef[0]
    check("ineffective_caching contributes no phantom savings",
          f["per_call_usd"] == 0 and f["monthly_usd"] == 0,
          f"per_call={f['per_call_usd']} monthly={f['monthly_usd']}")
    check("ineffective_caching is bucketed as correctness, not savings",
          f["savings_type"] == "correctness", f"type={f['savings_type']}")
    check("detail names the model's actual minimum",
          "4,096" in f["detail"] or "4096" in f["detail"],
          f"detail={f['detail'][:100]}")

# A call that is already correctly cached must not be flagged either way.
check("below-minimum case is not also reported as missing_caching",
      len(findings_for(res, "ineffective_cache.js", "missing_caching")) == 0,
      "double-reported")

# 2. Control: a ~5,000-token cached prefix is above the minimum — no finding.
check("above-minimum cache_control is not flagged",
      len(findings_for(res, "effective_cache.js", "ineffective_caching")) == 0,
      "false positive on a correctly cached prompt")

# 3. missing_caching must respect the same minimum. A ~1,125-token uncached
#    prompt clears the old generic heuristic but cannot cache on Opus 4.8, so
#    recommending cache_control would be unactionable advice.
check("missing_caching is not raised below the model minimum",
      len(findings_for(res, "uncacheable_small.js", "missing_caching")) == 0,
      "recommended caching that could not take effect")

# 4. missing_caching must still fire when the prefix DOES clear the minimum.
big_uncached = findings_for(res, "hoisted_prompt.js", "missing_caching")
check("missing_caching still fires above the minimum",
      len(big_uncached) == 1, f"got {len(big_uncached)} findings")

# 5. Regression guards for the two earlier fixes.
check("model resolution still intact",
      len(findings_for(res, "env_model.js", "wrong_model_tier")) == 1,
      "model resolution regressed")
check("prompt constant resolution still intact",
      len(findings_for(res, "hoisted_prompt.js", "oversized_prompt")) == 1,
      "prompt resolution regressed")

print("-" * 60)
print(f"{passes} passed, {len(failures)} failed\n")
sys.exit(1 if failures else 0)
