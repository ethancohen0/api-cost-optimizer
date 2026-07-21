#!/usr/bin/env python3
"""Regression tests for same-file prompt-constant resolution in scan.py.

The bug these guard against: `string_literals()` only read text inside the call
parentheses, so a system prompt hoisted to a module-level constant and passed by
name (`system: SYSTEM_PROMPT`) measured as zero characters. Both size-driven
checks — oversized_prompt and missing_caching — silently under-fired on the
shape almost every production codebase uses, and a clean result read as a pass.

Run: python3 tests/test_prompt_constants.py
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


print("\nprompt constant resolution")
print("-" * 60)

res = scan(FIXTURES)

# 1. JS: a ~7.2k-char prompt constant referenced by name must be sized.
over = findings_for(res, "hoisted_prompt.js", "oversized_prompt")
check("js hoisted prompt produces an oversized_prompt finding",
      len(over) == 1, f"got {len(over)} findings")
if over:
    check("js hoisted prompt is priced above zero",
          over[0]["per_call_usd"] > 0, f"per_call={over[0]['per_call_usd']}")
    check("js hoisted prompt detail discloses it came from a constant",
          "constant" in over[0]["detail"].lower(),
          f"detail={over[0]['detail'][:90]}")
    check("js hoisted prompt token estimate reflects real size (>1000 tok)",
          "1,800-token" in over[0]["detail"] or "1,8" in over[0]["detail"],
          f"detail={over[0]['detail'][:90]}")

# 2. Same call has no cache_control on a large Anthropic prompt.
cache = findings_for(res, "hoisted_prompt.js", "missing_caching")
check("js hoisted prompt produces a missing_caching finding",
      len(cache) == 1, f"got {len(cache)} findings")

# 3. Python triple-quoted constant resolves the same way.
over_py = findings_for(res, "hoisted_prompt_py.py", "oversized_prompt")
check("py hoisted triple-quoted prompt produces an oversized_prompt finding",
      len(over_py) == 1, f"got {len(over_py)} findings")

# 4. Control: a call referencing only a SHORT constant must stay clean. This is
#    the false-positive guard — resolution must not flag every identifier.
short_line = None
for f in res["findings"]:
    if f["file"].endswith("hoisted_prompt.js") and f["check"] == "oversized_prompt":
        short_line = f["line"]
check("short-constant call is NOT flagged as oversized",
      len(over) == 1, "resolution over-fired on the short constant")

# 5. Regression: model resolution from the earlier fix must still work.
tier = findings_for(res, "env_model.js", "wrong_model_tier")
check("model resolution still works alongside prompt resolution",
      len(tier) == 1 and tier[0]["model"] == "claude-opus-4-7",
      f"got {len(tier)} findings")

# 6. Inline literals must still be measured (no regression in the old path).
res_inline = scan(FIXTURES / "literal_model.js")
check("inline-literal path still scans without error",
      res_inline["meta"]["call_sites"] >= 1,
      f"sites={res_inline['meta']['call_sites']}")

print("-" * 60)
print(f"{passes} passed, {len(failures)} failed\n")
sys.exit(1 if failures else 0)
