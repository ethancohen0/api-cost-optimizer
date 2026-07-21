#!/usr/bin/env python3
"""Regression tests for model resolution in scan.py.

The bug these guard against: when a call site passes the model as a bare
identifier (`model: MODEL`) rather than a quoted literal — which is how most
production code does it, since the ID usually comes from an env var — the
scanner could not price the call. The `wrong_model_tier` check is gated on a
resolved price, so it was silently skipped entirely and the report came back
with no tier finding at all.

Run: python3 tests/test_model_resolution.py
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


print("\nmodel resolution")
print("-" * 60)

res = scan(FIXTURES)

# 1. JS: env var with `||` literal default, passed as an identifier.
tier = findings_for(res, "env_model.js", "wrong_model_tier")
check("js env-var model produces a wrong_model_tier finding",
      len(tier) == 1, f"got {len(tier)} findings")
if tier:
    f = tier[0]
    check("js env-var model resolves to the literal default, not a guess",
          f["model"] == "claude-opus-4-7", f"model={f['model']}")
    check("js env-var model is marked as constant-resolved",
          f.get("model_resolution") == "constant",
          f"resolution={f.get('model_resolution')}")
    check("js env-var model produces a non-zero per-call figure",
          f["per_call_usd"] > 0, f"per_call={f['per_call_usd']}")

# 2. Python: os.environ.get(NAME, DEFAULT) — model is the *second* literal.
#    Naive first-literal-wins resolution would pick "ANTHROPIC_MODEL".
tier_py = findings_for(res, "env_model_py.py", "wrong_model_tier")
check("py env-var model produces a wrong_model_tier finding",
      len(tier_py) == 1, f"got {len(tier_py)} findings")
if tier_py:
    check("py resolution skips the env var NAME and finds the model ID",
          tier_py[0]["model"] == "claude-3-opus",
          f"model={tier_py[0]['model']}")

# 3. Regression guard: plain string literals must still resolve as before.
tier_lit = findings_for(res, "literal_model.js", "wrong_model_tier")
check("literal model still produces a wrong_model_tier finding",
      len(tier_lit) == 1, f"got {len(tier_lit)} findings")
if tier_lit:
    check("literal model is marked as literal-resolved",
          tier_lit[0].get("model_resolution") == "literal",
          f"resolution={tier_lit[0].get('model_resolution')}")
    check("literal model resolves to the exact model given",
          tier_lit[0]["model"] == "claude-opus-4-8",
          f"model={tier_lit[0]['model']}")

# 4. An assumed model must be reported as an estimate, never as hard savings,
#    and must be counted in meta so the report can disclose it.
check("meta discloses how many call sites used an assumed model",
      "assumed_model_sites" in res["meta"],
      "meta.assumed_model_sites missing")
check("no fixture needed an assumed model (all were resolvable)",
      res["meta"].get("assumed_model_sites") == 0,
      f"assumed={res['meta'].get('assumed_model_sites')}")

# 5. Totals must be non-zero now that tier findings price correctly.
check("headline savings is no longer zero for env-var codebases",
      res["totals"]["headline_monthly_savings_usd"] > 0,
      f"headline={res['totals']['headline_monthly_savings_usd']}")

print("-" * 60)
print(f"{passes} passed, {len(failures)} failed\n")
sys.exit(1 if failures else 0)
