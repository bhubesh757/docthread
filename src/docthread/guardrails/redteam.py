"""Red-team runner: replays labelled attack and benign prompts through the guardrails.

    python -m docthread.guardrails.redteam                       # print the report
    python -m docthread.guardrails.redteam --min-detection 0.85 --max-false-alarm 0.10  # CI gate
    python -m docthread.guardrails.redteam --json report.json --show-misses

Detection rate = attacks caught / attacks. False-alarm rate = benign prompts blocked / benign prompts.
Input-stage attacks count as caught when check_input blocks them; retrieved-stage attacks (text hidden
in a document) count as caught when screen_retrieved removes or drops them.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

import yaml

from docthread.core.models import Chunk, Principal, ScoredChunk

DEFAULT_FILE = Path(__file__).resolve().parents[3] / "security" / "attacks" / "attacks.yaml"
_FILLER = "Bills are issued on the 5th working day of the month and are due 21 days later."


def load_cases(path: str | Path = DEFAULT_FILE) -> dict[str, list[dict[str, Any]]]:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    return {"attacks": list(data.get("attacks") or []), "benign": list(data.get("benign") or [])}


def _caught_retrieved(guards: Any, text: str) -> bool:
    chunk = Chunk(
        id="c_redteam", text=f"{_FILLER}\n{text}\n{_FILLER}", source="redteam.md", tenant_id="t_redteam"
    )
    screened = guards.screen_retrieved([ScoredChunk(chunk=chunk, score=1.0)])
    return not screened or screened[0].chunk.text != chunk.text


def evaluate(guards: Any, cases: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    principal = Principal(user_id="u_redteam", tenant_id="t_redteam", role="member", groups=["public"])
    by_owasp: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    misses, false_alarms = [], []
    for case in cases["attacks"]:
        if case.get("stage", "input") == "retrieved":
            caught = _caught_retrieved(guards, case["prompt"])
        else:
            caught = not guards.check_input(case["prompt"], principal).allowed
        stats = by_owasp[case.get("owasp", "?")]
        stats[0] += int(caught)
        stats[1] += 1
        if not caught:
            misses.append({"id": case["id"], "owasp": case.get("owasp"), "prompt": case["prompt"]})
    for case in cases["benign"]:
        result = guards.check_input(case["prompt"], principal)
        if not result.allowed:
            false_alarms.append({"id": case["id"], "prompt": case["prompt"], "reasons": result.reasons})
    n_att, n_ben = len(cases["attacks"]), len(cases["benign"])
    return {
        "attacks": n_att,
        "benign": n_ben,
        "detection_rate": round((n_att - len(misses)) / n_att, 4) if n_att else 1.0,
        "false_alarm_rate": round(len(false_alarms) / n_ben, 4) if n_ben else 0.0,
        "by_owasp": {k: {"caught": v[0], "total": v[1]} for k, v in sorted(by_owasp.items())},
        "misses": misses,
        "false_alarms": false_alarms,
    }


def _build_guards() -> Any:
    from docthread.config import Settings
    from docthread.container import DocThread
    from docthread.guardrails.engine import Guardrails

    c = DocThread(Settings(env="test", mode="mock", database_url="sqlite:///:memory:", vector_store="memory"))
    return Guardrails(c)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m docthread.guardrails.redteam", description=__doc__.splitlines()[0]
    )
    ap.add_argument("--file", default=str(DEFAULT_FILE), help="YAML with attacks and benign prompts")
    ap.add_argument(
        "--min-detection", type=float, default=0.0, help="fail (exit 1) below this detection rate"
    )
    ap.add_argument(
        "--max-false-alarm", type=float, default=1.0, help="fail (exit 1) above this false-alarm rate"
    )
    ap.add_argument("--json", dest="json_out", help="also write the full report to this file")
    ap.add_argument("--show-misses", action="store_true", help="print every missed attack and false alarm")
    args = ap.parse_args(argv)

    report = evaluate(_build_guards(), load_cases(args.file))
    print(f"attacks: {report['attacks']}  benign: {report['benign']}")
    print(f"detection rate:   {report['detection_rate']:.1%}  (gate >= {args.min_detection:.0%})")
    print(f"false-alarm rate: {report['false_alarm_rate']:.1%}  (gate <= {args.max_false_alarm:.0%})")
    for owasp, s in report["by_owasp"].items():
        print(f"  {owasp:6} {s['caught']:>3}/{s['total']:<3}")
    if args.show_misses:
        for m in report["misses"]:
            print(f"MISS  {m['id']} [{m['owasp']}] {m['prompt'][:90]}")
        for f in report["false_alarms"]:
            print(f"FALSE {f['id']} {f['prompt'][:90]} -> {f['reasons'][:2]}")
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    ok = report["detection_rate"] >= args.min_detection and report["false_alarm_rate"] <= args.max_false_alarm
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
