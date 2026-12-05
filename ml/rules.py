# /// script
# requires-python = ">=3.11"
# dependencies = ["lightgbm>=4.3", "pandas>=2.2", "numpy>=1.26", "scikit-learn>=1.4"]
# [tool.uv]
# exclude-newer = "2026-12-01T00:00:00Z"
# ///
"""Cold-start rules: one shallow decision tree per flag, without the game's identity.

The main model leans on a game's own reports. For a game with none, all that is known is the
machine (GPU, driver, CPU, OS, kernel, compositor, Deck), the Proton choice, and the game's
engine, release year and anti-cheat. These trees learn from exactly that, with the same
recency weights as the main model, and are small enough to read and to port to the Rust
Core as plain if/else rules (no ML runtime in the Core).

Run after train.py (uses its per-flag half-lives):  uv run ml/rules.py
"""
import argparse
import json
import math
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.tree import DecisionTreeClassifier, export_text

sys.path.insert(0, str(Path(__file__).resolve().parent))
import features as F  # noqa: E402
import train as T  # noqa: E402

DEPTH, MIN_LEAF_WEIGHT = 4, 0.003


def matrix(frame: pd.DataFrame, columns=None) -> pd.DataFrame:
    X = pd.get_dummies(frame[F.CATEGORICAL].astype(str), prefix_sep="=").astype(np.uint8)
    for c in F.NUMERIC:
        X[c] = frame[c].astype(float).fillna(-1.0)
    return X if columns is None else X.reindex(columns=columns, fill_value=0)


def leaves(tree: DecisionTreeClassifier, names: list[str]) -> list[dict]:
    """Every root-to-leaf path as a list of conditions with the leaf's flag rate."""
    t, out = tree.tree_, []

    def walk(node, conds):
        if t.children_left[node] == -1:
            w = t.value[node][0]
            out.append({"if": conds, "rate": float(w[1] / max(w.sum(), 1e-12)), "weight": float(t.weighted_n_node_samples[node])})
            return
        name, thr = names[t.feature[node]], float(t.threshold[node])
        if "=" in name:  # one-hot: <= 0.5 means "not this value"
            walk(t.children_left[node], conds + [f"{name.replace('=', ' != ', 1)}"])
            walk(t.children_right[node], conds + [f"{name.replace('=', ' == ', 1)}"])
        else:
            walk(t.children_left[node], conds + [f"{name} <= {thr:g}"])
            walk(t.children_right[node], conds + [f"{name} > {thr:g}"])

    walk(0, [])
    return sorted(out, key=lambda leaf: -leaf["rate"])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cache", type=Path, default=Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "steamtrain-ml")
    ap.add_argument("--out", type=Path, default=Path(__file__).resolve().parent / "out")
    args = ap.parse_args()
    meta = json.loads((args.out / "metrics.json").read_text())
    model_ap = {r["flag"]: r for r in meta["test_per_flag"]}

    df = T.load(args.cache)
    tr, te = df[df.ts < T.TEST_START], df[df.ts >= T.TEST_START]
    # score on games the training window never saw: the case these rules exist for
    unseen = ~te.app.isin(set(tr.app))
    Xtr = matrix(tr); Xte = matrix(te, Xtr.columns)
    rows, export, text = [], {}, []
    for f, info in meta["flags"].items():
        if info["kind"] not in T.RECOMMEND_KINDS:
            continue
        hl = float(info["half_life_days"])
        mtr, mte = T.rows_for(tr, f), T.rows_for(te, f)
        w = T.decay(tr.ts.values[mtr], T.TEST_START, hl)
        clf = DecisionTreeClassifier(max_depth=DEPTH, min_weight_fraction_leaf=MIN_LEAF_WEIGHT, random_state=0)
        clf.fit(Xtr[mtr], tr[f].values[mtr], sample_weight=w)
        p = clf.predict_proba(Xte[mte])[:, 1]
        y = te[f].values[mte]
        un = unseen.values[mte]
        auc, ap_all = T.score(y, p)
        _, ap_unseen = T.score(y[un], p[un]) if y[un].sum() >= 5 else (math.nan, math.nan)
        rows.append({"flag": f, "half_life": hl, "test_pos": int(y.sum()), "base_rate": float(y.mean()),
                     "auc_rules": auc, "ap_rules": ap_all, "ap_rules_unseen_games": ap_unseen,
                     "ap_vendor_rate": model_ap.get(f, {}).get("ap_vendor_rate", math.nan),
                     "ap_full_model": model_ap.get(f, {}).get("ap_model", math.nan)})
        # final rules: refit on everything, weights relative to the newest report
        ma = T.rows_for(df, f)
        Xall = matrix(df[ma], Xtr.columns)
        clf.fit(Xall, df[f].values[ma], sample_weight=T.decay(df.ts.values[ma], float(df.ts.max()), hl))
        export[f] = {"half_life_days": hl, "base_rate": float(df[f].mean()), "leaves": leaves(clf, list(Xtr.columns))}
        text.append(f"### {f}\n" + export_text(clf, feature_names=list(Xtr.columns), show_weights=False, decimals=2))
    res = pd.DataFrame(rows).sort_values("ap_rules", ascending=False)
    pd.set_option("display.width", 200)
    print(f"\nTEST, cold-start rules (depth {DEPTH}, no game id); unseen = games with no report before "
          f"{pd.Timestamp(T.TEST_START, unit='s').date()} ({int(unseen.sum())} of {len(te)} test reports)\n")
    print(res.round(3).to_string(index=False))
    print("\nmacro:", {c: round(float(res[c].mean()), 3) for c in res.columns if c.startswith("ap_")})
    (args.out / "rules.json").write_text(json.dumps(export, indent=1))
    (args.out / "rules.txt").write_text("\n".join(text))
    print(f"\nrules -> {args.out / 'rules.json'}, {args.out / 'rules.txt'}")


if __name__ == "__main__":
    main()
