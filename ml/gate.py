# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""The monthly data release's quality gate (DESIGN.md §7).

Each window is an `export.py --evaluate` result (`table_eval.json`): the table as it would have
shipped at the window's start, scored on the reports after it, against proton-autotune's rule at
equal coverage. Two windows are compared:

  reference  a fixed, older window. The data in it does not change from month to month, so a loss
             here means the pipeline's code got worse.
  newest     the newest month of reports. A loss here means the newest data, or how players use
             Proton, has moved.

The release fails only when the table loses on every window that can be compared. A loss on one is
a warning, because a single window is noisy (the margin has flipped between windows before). A
window with too few suggestions to compare is inconclusive and left out of the decision; with no
comparable window at all, nothing shows the table works, and the release fails.

  python3 ml/gate.py reference=out/reference/table_eval.json newest=out/newest/table_eval.json \\
      [--min-ons 100] [--notes notes.md]

Exit 0 to release (possibly with warnings), 1 to stop. Warnings are printed as GitHub `::warning::`
lines so they show on the run.
"""
import argparse
import json
import sys
from pathlib import Path


def outcome(result: dict, min_ons: int) -> tuple[str, dict]:
    """`win`, `tie`, `loss` or `inconclusive`, and the numbers behind it."""
    vs = result["equal_coverage_vs_autotune"]
    ons = int(vs["ons"])
    table_hits = round(vs["model_precision"] * ons)
    rule_hits = round(vs["baseline_precision"] * ons)
    numbers = {"ons": ons, "table_hits": table_hits, "rule_hits": rule_hits,
               "table_precision": vs["model_precision"], "rule_precision": vs["baseline_precision"]}
    if ons < min_ons:
        return "inconclusive", numbers
    if table_hits > rule_hits:
        return "win", numbers
    return ("tie" if table_hits == rule_hits else "loss"), numbers


def decide(outcomes: dict[str, str]) -> bool:
    """Release unless the table loses on every comparable window (and fail with none)."""
    comparable = [o for o in outcomes.values() if o != "inconclusive"]
    return bool(comparable) and not all(o == "loss" for o in comparable)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("windows", nargs="+", metavar="NAME=TABLE_EVAL_JSON")
    ap.add_argument("--min-ons", type=int, default=100,
                    help="fewest suggestions (per side) for a window to count (default 100)")
    ap.add_argument("--notes", type=Path, help="write a Markdown summary here, for the release notes")
    args = ap.parse_args()

    outcomes, rows = {}, []
    for spec in args.windows:
        name, sep, path = spec.partition("=")
        if not sep or not name or not path:
            ap.error(f"expected NAME=PATH, got {spec!r}")
        result = json.loads(Path(path).read_text())
        verdict, n = outcome(result, args.min_ons)
        outcomes[name] = verdict
        rows.append(f"| {name} | {verdict} | {n['ons']} | {n['table_hits']} ({n['table_precision']:.3f}) "
                    f"| {n['rule_hits']} ({n['rule_precision']:.3f}) |")

    release = decide(outcomes)
    notes = ["### Quality gate", "",
             "The table as it would have shipped at each window's start, scored on the reports after it, "
             "against proton-autotune's rule (at least 3 working reports and a 30% share) with the same "
             "number of suggestions each.", "",
             "| Window | Result | Suggestions each | Table correct | Rule correct |",
             "|---|---|---|---|---|", *rows, ""]
    for name, verdict in outcomes.items():
        if verdict == "loss" and release:
            print(f"::warning::the table lost to proton-autotune on the {name} window; released because it "
                  "did not lose on every comparable window")
        elif verdict == "inconclusive":
            print(f"::warning::the {name} window had too few suggestions to compare (under {args.min_ons})")
    print("\n".join(notes))
    if args.notes:
        args.notes.write_text("\n".join(notes) + "\n")
    if not release:
        why = ("lost to proton-autotune on every comparable window"
               if any(o != "inconclusive" for o in outcomes.values()) else "could not be compared on any window")
        print(f"::error::the table {why}; not releasing")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
