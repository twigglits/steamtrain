# /// script
# requires-python = ">=3.11"
# dependencies = ["lightgbm>=4.3", "pandas>=2.2", "numpy>=1.26", "scikit-learn>=1.4"]
# [tool.uv]
# exclude-newer = "2026-12-01T00:00:00Z"
# ///
"""Train and evaluate the launch-option model on ProtonDB reports.

Per flag f, predict P(a working report for this game, on this hardware/software, uses f).

Recency: every report is weighted 0.5 ** (age / half_life). The weight applies to the
per-game statistics and to the gradient-boosted trees' sample weights. Each flag gets its own
half-life, chosen on a validation window that follows the training window in time: flags
whose meaning drifts (DXVK_ASYNC, esync/fsync, NTSYNC) want short memory, game-specific
constants (-vulkan, --launcher-skip) want long memory. Short-memory (180-day) encodings are
also always fed to the trees, so they can weigh recent against long-run evidence per context.

Evaluation is strictly forward in time:
  train < VALID_START <= valid < TEST_START <= test
Thresholds and half-life are tuned on valid, scored once on test, then the final model
is refit on everything and exported.

Labels: fix flags train on reports whose labels can be trusted (launch options given, or an
explicit "no tinkering" / worked-out-of-the-box report); perf and preference flags on reports
with launch options only. Reports with neither are unknowns, not negatives (RESEARCH.md §4).

Tiers: fix flags are actionable, at a threshold that reaches --target-precision on valid, or
never (abstain). Perf and preference flags are only ever "popular on your hardware".

Baseline: proton-autotune's rule (>= 3 working reports for the game and vendor in the last two
years, >= 30% of them using the option), compared at equal coverage per flag.

Usage: uv run ml/train.py [--cache DIR] [--out DIR] [--half-lives 365,730,inf] [--target-precision 0.5]
"""
import argparse
import datetime as dt
import itertools
import json
import math
import os
import sys
import time
from pathlib import Path

import lightgbm as lgb
import numpy as np
import pandas as pd
from sklearn.metrics import average_precision_score, precision_recall_curve, roc_auc_score

sys.path.insert(0, str(Path(__file__).resolve().parent))
import features as F  # noqa: E402

DAY = 86400.0
VALID_START = dt.datetime(2026, 3, 1).timestamp()
TEST_START = dt.datetime(2026, 6, 1).timestamp()
TEST_END = math.inf   # --test-end bounds the test window, for re-measuring on an earlier one
A_ENGINE, A_GAME, A_GV = 50.0, 15.0, 8.0   # shrinkage pseudo-counts (in decayed-report units)
# deterministic + a fixed seed: the same inputs give the same model on any thread count (CI's
# 4 cores and a 16-core desktop disagreed by several gate hits without them).
GBM = dict(n_estimators=400, learning_rate=0.05, num_leaves=31, min_child_samples=50,
           subsample=0.8, subsample_freq=1, colsample_bytree=0.9, reg_lambda=1.0, verbose=-1,
           deterministic=True, force_col_wise=True, random_state=0)
MODEL_FLAGS = [f for f, (k, _) in F.FLAGS.items()]
RECOMMEND_KINDS = ("fix",)             # actionable tier
POPULAR_KINDS = ("perf", "pref")       # shown as "popular on your hardware", never applied
NEVER = 1.01                           # threshold for a flag that cannot reach the target precision
BLEND = (0.0, 0.25, 0.5, 0.75, 1.0)   # weight of the trees vs the game x vendor shrinkage rate
MIN_GAIN = 0.05                        # a flag leaves the global half-life only for >= 5% relative valid AP
RECENT_HALF_LIFE = 180.0   # short-memory encodings, always present as extra features
ENC = ["enc_engine", "enc_game", "enc_gv", "enc_gc", "n_game", "n_gv", "prior_r", "enc_game_r", "enc_gv_r"]


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


# ---------------------------------------------------------------- data
def load(cache: Path) -> pd.DataFrame:
    wd, ac = F.load_external(cache)
    reports = json.loads((cache / "protondb" / "latest.json").read_text())
    # launchOptions only exists from the 2022 form onward; older reports carry no
    # comparable negative labels, so start where the field first appears.
    first_lo = min(r["timestamp"] for r in reports if "launchOptions" in (r.get("responses") or {}))
    rows = [x for r in reports if r.get("timestamp", 0) >= first_lo and (x := F.row(r, wd, ac))]
    df = pd.DataFrame(rows).sort_values("ts").reset_index(drop=True)
    for c in F.CATEGORICAL:
        df[c] = pd.Categorical(df[c])
    df["gkey"] = gpu_key(df)
    df["k_app"] = df.app
    df["k_av"] = df.app + "|" + df.gkey
    df["k_ac"] = df.app + "|" + df.comp.astype(str)
    df["k_eng"] = df.engine.astype(str)
    df["fold"] = np.random.default_rng(0).integers(0, 5, len(df))  # out-of-fold by report, not by game
    log(f"reports (verdict=yes) since {dt.date.fromtimestamp(first_lo)}: {len(df)}; games: {df.app.nunique()}")
    return df


def add_split_args(ap: argparse.ArgumentParser):
    ap.add_argument("--valid-start", type=dt.date.fromisoformat, help=f"default {dt.date.fromtimestamp(VALID_START)}")
    ap.add_argument("--test-start", type=dt.date.fromisoformat, help=f"default {dt.date.fromtimestamp(TEST_START)}")
    ap.add_argument("--test-end", type=dt.date.fromisoformat, help="default: the newest report")
    ap.add_argument("--test-last-days", type=int, metavar="N",
                    help="test on the newest N days of reports, validate on the 92 days before them "
                         "(the monthly release gate's newest window)")


def set_splits(args, newest: float):
    """Move the forward-in-time split (train < valid_start <= valid < test_start <= test < test_end).
    `newest` is the newest report's timestamp, for --test-last-days."""
    global VALID_START, TEST_START, TEST_END
    ts = lambda d: dt.datetime(d.year, d.month, d.day).timestamp()  # noqa: E731
    if args.test_last_days:
        if args.test_start or args.test_end:
            raise SystemExit("--test-last-days sets the test window; drop --test-start and --test-end")
        start = dt.date.fromtimestamp(newest) - dt.timedelta(days=args.test_last_days)
        TEST_START, TEST_END = ts(start), math.inf
        VALID_START = ts(args.valid_start or start - dt.timedelta(days=92))
    if args.valid_start:
        VALID_START = ts(args.valid_start)
    if args.test_start:
        TEST_START = ts(args.test_start)
    if args.test_end:
        TEST_END = ts(args.test_end)
    assert VALID_START < TEST_START < TEST_END
    log(f"splits: valid from {dt.date.fromtimestamp(VALID_START)}, test from {dt.date.fromtimestamp(TEST_START)}"
        + ("" if math.isinf(TEST_END) else f" to {dt.date.fromtimestamp(TEST_END)}"))


def rows_for(frame: pd.DataFrame, flag: str) -> np.ndarray:
    """Reports whose label for this flag can be trusted (see features.label_class)."""
    ok = ("pos", "neg") if F.FLAGS[flag][0] in RECOMMEND_KINDS else ("pos",)
    return frame.lab.isin(ok).values


GPU_KEYS = ("nvidia", "amd", "intel", "steamdeck")


def gpu_key(frame: pd.DataFrame) -> np.ndarray:
    """The table's GPU key: the vendor, except that a Steam Deck is its own population. It is 35% of
    AMD working reports and needs handheld fixes (SteamDeck=1, gamescope) a desktop AMD card does not."""
    return np.where(frame.deck.values == 1, "steamdeck", frame.vendor.astype(str).values)


def decay(ts: np.ndarray, ref: float, half_life_days: float) -> np.ndarray:
    if math.isinf(half_life_days):
        return np.ones(len(ts))
    return np.power(0.5, np.maximum(ref - ts, 0) / (half_life_days * DAY))


# ---------------------------------------------------------------- shrinkage encodings
def encode(src: pd.DataFrame, w: np.ndarray, dst: pd.DataFrame, flag: str, oof: bool) -> pd.DataFrame:
    """Decay-weighted, hierarchically shrunk rates: GPU-key prior -> engine -> game -> game x GPU key / game x compositor.
    oof=True: dst is src; each row's own fold is excluded, so a report never sees its own label while its
    game's other reports still count — matching serving time, where most games have history."""
    y = src[flag].values
    s = pd.DataFrame({"w": w, "wy": w * y})
    vend = s.groupby(src.gkey.values)[["wy", "w"]].sum()
    pv = (vend.wy / vend.w.clip(lower=1e-9))
    p_all = s.wy.sum() / max(s.w.sum(), 1e-9)
    prior = dst.gkey.map(pv).astype(float).fillna(p_all).values

    def stats(key):
        if oof:
            tot = s.groupby(src[key].values)[["wy", "w"]].transform("sum")
            fold = s.groupby([src.fold.values, src[key].values])[["wy", "w"]].transform("sum")
            d = tot - fold
            return d.wy.values, d.w.values
        g = s.groupby(src[key].values)[["wy", "w"]].sum()
        return (dst[key].map(g.wy).fillna(0).values, dst[key].map(g.w).fillna(0).values)

    se, ne = stats("k_eng")
    known_engine = ~dst.k_eng.isin(["unknown", "other"]).values
    enc_eng = np.where(known_engine, (se + A_ENGINE * prior) / (ne + A_ENGINE), prior)
    sg, ng = stats("k_app")
    enc_game = (sg + A_GAME * enc_eng) / (ng + A_GAME)
    sv, nv = stats("k_av")
    enc_gv = (sv + A_GV * enc_game) / (nv + A_GV)
    sc, nc = stats("k_ac")
    enc_gc = (sc + A_GV * enc_game) / (nc + A_GV)
    return pd.DataFrame({"prior": prior, "enc_engine": enc_eng, "enc_game": enc_game, "enc_gv": enc_gv,
                         "enc_gc": enc_gc, "n_game": np.log1p(ng), "n_gv": np.log1p(nv)}, index=dst.index)


def encode_all(src, ref, hl, dst, flag, oof):
    """Long-memory encodings at the swept half-life, plus short-memory ones at RECENT_HALF_LIFE."""
    w = decay(src.ts.values, ref, hl)
    enc = encode(src, w, dst, flag, oof)
    rec = encode(src, decay(src.ts.values, ref, RECENT_HALF_LIFE), dst, flag, oof)
    enc["prior_r"], enc["enc_game_r"], enc["enc_gv_r"] = rec.prior.values, rec.enc_game.values, rec.enc_gv.values
    return enc, w


def design(frame: pd.DataFrame, enc: pd.DataFrame) -> pd.DataFrame:
    X = frame[F.CATEGORICAL + F.NUMERIC].copy()
    for c in ENC:
        X[c] = enc[c].values
    return X


# ---------------------------------------------------------------- fit / predict one flag
def fit_predict(tr, te, flag, hl, ref, n_estimators=None):
    tr = tr[rows_for(tr, flag)]
    enc_tr, w = encode_all(tr, ref, hl, tr, flag, oof=True)
    enc_te, _ = encode_all(tr, ref, hl, te, flag, oof=False)
    params = dict(GBM, n_estimators=n_estimators or GBM["n_estimators"])
    m = lgb.LGBMClassifier(**params)
    m.fit(design(tr, enc_tr), tr[flag].values, sample_weight=w, categorical_feature=F.CATEGORICAL)
    p = m.predict_proba(design(te, enc_te))[:, 1]
    return p, enc_te, m


def score(y, p):
    if y.sum() == 0 or y.sum() == len(y):
        return math.nan, math.nan
    return roc_auc_score(y, p), average_precision_score(y, p)


def precision_threshold(y, p, target, min_tp=5):
    """Lowest threshold whose precision on valid reaches target with at least min_tp hits; else NEVER."""
    if y.sum() < min_tp:
        return NEVER
    prec, rec, thr = precision_recall_curve(y, p)
    ok = np.flatnonzero((prec[:-1] >= target) & (rec[:-1] * y.sum() >= min_tp))
    return float(thr[ok[0]]) if len(ok) else NEVER


def best_threshold(y, p):
    prec, rec, thr = precision_recall_curve(y, p)
    f1 = 2 * prec * rec / np.clip(prec + rec, 1e-9, None)
    i = int(np.nanargmax(f1[:-1])) if len(thr) else 0
    return (float(thr[i]) if len(thr) else 0.5), float(f1[i])


# ---------------------------------------------------------------- the constraint step
def choose(p: dict, tau: dict, vendor: str, kinds=RECOMMEND_KINDS) -> tuple:
    """Pick the flag set maximising sum(p_f - tau_f) subject to the conflict groups and vendor gating.
    A tiny 0/1 integer program, solved exhaustively over the (few) flags above their threshold."""
    cand = [f for f in p if F.FLAGS[f][0] in kinds and p[f] > tau[f] and vendor in F.VENDOR_ONLY.get(f, {vendor})]
    cand = sorted(cand, key=lambda f: -(p[f] - tau[f]))[:12]
    best, best_val = (), 0.0
    for k in range(1, len(cand) + 1):
        for S in itertools.combinations(cand, k):
            if any(len(g.intersection(S)) > 1 for g in F.CONFLICTS):
                continue
            val = sum(p[f] - tau[f] for f in S)
            if val > best_val:
                best, best_val = S, val
    return best


def set_metrics(frame, probs, tau, mask):
    tp = fp = fn = 0
    flags = [f for f in probs if F.FLAGS[f][0] in RECOMMEND_KINDS]
    idx = np.flatnonzero(mask)
    for i in idx:
        p = {f: probs[f][i] for f in flags}
        rec = set(choose(p, tau, frame.vendor.iat[i]))
        used = {f for f in flags if frame[f].iat[i] == 1}
        tp += len(rec & used); fp += len(rec - used); fn += len(used - rec)
    prec, rec = tp / max(tp + fp, 1), tp / max(tp + fn, 1)
    return {"reports": int(len(idx)), "precision": prec, "recall": rec,
            "f1": 2 * prec * rec / max(prec + rec, 1e-9), "tp": tp, "fp": fp, "fn": fn}


def autotune_baseline(hist: pd.DataFrame, te: pd.DataFrame, flags, ref: float) -> dict:
    """proton-autotune's rule: for the game and GPU vendor, >= 3 working reports in the two years
    before ref and >= 30% of them using the option. It cannot tell unknown labels from negatives,
    so it counts every working report, as the original does."""
    h = hist[hist.ts >= ref - 730 * DAY]
    g = h.groupby("k_av")
    n = te.k_av.map(g.size()).fillna(0).values
    return {f: ((n >= 3) & (te.k_av.map(g[f].mean()).fillna(0).values >= 0.30)).astype(int) for f in flags}


def equal_coverage(te: pd.DataFrame, probs: dict, base: dict, flags) -> dict:
    """Per flag, give the model as many ONs as the baseline (its top-k by probability) and compare hits."""
    tp_b = tp_m = k_all = pos = 0
    per = {}
    for f in flags:
        y = te[f].values
        k = int(base[f].sum())
        tb = int((base[f] * y).sum())
        tm = int(y[np.argsort(-probs[f], kind="stable")[:k]].sum()) if k else 0
        tp_b += tb; tp_m += tm; k_all += k; pos += int(y.sum())
        if k:
            per[f] = {"k": k, "baseline_hits": tb, "model_hits": tm}
    return {"ons": k_all, "positives": pos, "baseline_precision": tp_b / max(k_all, 1), "model_precision": tp_m / max(k_all, 1),
            "baseline_recall": tp_b / max(pos, 1), "model_recall": tp_m / max(pos, 1), "per_flag": per}


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cache_default = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "steamtrain-ml"
    ap.add_argument("--cache", type=Path, default=cache_default)
    ap.add_argument("--out", type=Path, default=Path(__file__).resolve().parent / "out")
    ap.add_argument("--half-lives", default="365,730,inf")
    ap.add_argument("--target-precision", type=float, default=0.5,
                    help="precision on valid a fix flag must reach for the 'likely' tier (against reporters' labels)")
    ap.add_argument("--possible-precision", type=float, default=0.25,
                    help="precision on valid a fix flag must reach for the 'possible' tier")
    ap.add_argument("--eval-only", action="store_true", help="stop after the test scores; no final refit or export")
    add_split_args(ap)
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    half_lives = [math.inf if h == "inf" else float(h) for h in args.half_lives.split(",")]

    df = load(args.cache)
    set_splits(args, float(df.ts.max()))
    train = df[df.ts < VALID_START]
    valid = df[(df.ts >= VALID_START) & (df.ts < TEST_START)]
    test = df[(df.ts >= TEST_START) & (df.ts < TEST_END)]
    fit_flags = [f for f in MODEL_FLAGS if train[f].sum() >= 100 and valid[f].sum() >= 10 and test[f].sum() >= 10]
    log("label classes: " + ", ".join(f"{k}={v}" for k, v in df.lab.value_counts().items()))
    log(f"train={len(train)} valid={len(valid)} test={len(test)}; flags modelled: {len(fit_flags)}/{len(MODEL_FLAGS)}")

    # 1. half-life sweep on valid: per flag, then a global default
    ap_hl = {f: {} for f in fit_flags}
    for hl in half_lives:
        for f in fit_flags:
            p, _, _ = fit_predict(train, valid, f, hl, VALID_START, n_estimators=200)
            m = rows_for(valid, f)
            ap_hl[f][hl] = score(valid[f].values[m], p[m])[1]
        sweep_macro = np.nanmean([ap_hl[f][hl] for f in fit_flags if F.FLAGS[f][0] in RECOMMEND_KINDS])
        log(f"half-life {hl:>6} days: valid macro AP (fix+perf) = {sweep_macro:.4f}")
    sweep = {str(hl): float(np.nanmean([ap_hl[f][hl] for f in fit_flags if F.FLAGS[f][0] in RECOMMEND_KINDS]))
             for hl in half_lives}
    hl_global = max(half_lives, key=lambda h: sweep[str(h)])
    hl_f = {}
    for f in fit_flags:
        best = max(half_lives, key=lambda h: ap_hl[f][h])
        hl_f[f] = best if ap_hl[f][best] >= (1 + MIN_GAIN) * ap_hl[f][hl_global] else hl_global
    log(f"global half-life: {hl_global} days; per flag: "
        + ", ".join(f"{f}={hl_f[f]:g}" for f in fit_flags if hl_f[f] != hl_global))

    # 2. blend weight and threshold per flag, on valid
    tau, tau_possible, alpha = {}, {}, {}
    for f in fit_flags:
        p, enc, _ = fit_predict(train, valid, f, hl_f[f], VALID_START)
        m = rows_for(valid, f)
        y, p, gv = valid[f].values[m], p[m], enc.enc_gv.values[m]
        alpha[f] = max(BLEND, key=lambda a: score(y, a * p + (1 - a) * gv)[1])
        pb = alpha[f] * p + (1 - alpha[f]) * gv
        if F.FLAGS[f][0] in RECOMMEND_KINDS:
            tau[f] = precision_threshold(y, pb, args.target_precision)
            tau_possible[f] = min(tau[f], precision_threshold(y, pb, args.possible_precision))
        else:
            tau[f] = tau_possible[f] = best_threshold(y, pb)[0]
    log("actionable fix flags at valid precision >= "
        f"{args.target_precision}: " + ", ".join(f"{f}={tau[f]:.3f}" for f in fit_flags
                                                  if F.FLAGS[f][0] in RECOMMEND_KINDS and tau[f] < NEVER))
    log("blend weight of trees per flag: " + ", ".join(f"{f}={alpha[f]:g}" for f in fit_flags))

    # 3. score once on test: models refit on train+valid, reference = TEST_START
    trv = df[df.ts < TEST_START]
    rows, probs, probs_nodecay, imps = [], {}, {}, {}
    for f in fit_flags:
        a = alpha[f]
        p, enc, m = fit_predict(trv, test, f, hl_f[f], TEST_START)
        pb = a * p + (1 - a) * enc.enc_gv.values
        if math.isinf(hl_f[f]):
            pb_nd = pb
        else:
            p_nd, enc_nd, _ = fit_predict(trv, test, f, math.inf, TEST_START)
            pb_nd = a * p_nd + (1 - a) * enc_nd.enc_gv.values
        probs[f], probs_nodecay[f] = pb, pb_nd
        mk = rows_for(test, f)
        y, pb, pb_nd, p, enc = test[f].values[mk], pb[mk], pb_nd[mk], p[mk], enc[mk]
        r = {"flag": f, "kind": F.FLAGS[f][0], "half_life": hl_f[f], "alpha": a, "test_pos": int(y.sum()),
             "base_rate": float(y.mean()), "tau": tau[f]}
        for name, q in (("vendor_rate", enc.prior.values), ("game_x_vendor", enc.enc_gv.values),
                        ("gbm", p), ("model", pb), ("model_no_decay", pb_nd)):
            r[f"auc_{name}"], r[f"ap_{name}"] = score(y, q)
        fx = test.fixed.values[mk] == 1
        r["ap_model_fixed_subset"] = score(y[fx], pb[fx])[1] if y[fx].sum() >= 5 else math.nan
        imps[f] = dict(sorted(zip(m.booster_.feature_name(), m.booster_.feature_importance("gain").round(1).tolist()),
                              key=lambda kv: -kv[1])[:5])
        rows.append(r)
    res = pd.DataFrame(rows).sort_values("ap_model", ascending=False)
    rec = res[res.kind.isin(RECOMMEND_KINDS)]
    macro = {c: float(rec[c].mean()) for c in rec.columns if c.startswith(("auc_", "ap_"))}
    explicit = test.lab.isin(["pos", "neg"]).values
    has_lo = test.lab.values == "pos"
    fixed = test.fixed.values == 1
    sets = {
        "test_explicit_labels": set_metrics(test, probs, tau, explicit),
        "test_reports_with_launch_options": set_metrics(test, probs, tau, has_lo),
        "test_failed_oob_then_worked": set_metrics(test, probs, tau, has_lo & fixed),
    }
    for k, mask in (("test_explicit_labels", explicit), ("test_reports_with_launch_options", has_lo)):
        idx = np.flatnonzero(mask)
        sets[k]["coverage"] = float(np.mean([bool(choose({f: probs[f][i] for f in fit_flags}, tau, test.vendor.iat[i]))
                                             for i in idx]))
    act = [f for f in fit_flags if F.FLAGS[f][0] in RECOMMEND_KINDS]
    base = autotune_baseline(trv, test, act, TEST_START)
    ev = test[explicit]
    base_ev = {f: base[f][explicit] for f in act}
    vs = equal_coverage(ev, {f: probs[f][explicit] for f in act}, base_ev, act)
    bt = sum(int((base_ev[f] * ev[f].values).sum()) for f in act); bk = sum(int(base_ev[f].sum()) for f in act)
    bpos = sum(int(ev[f].sum()) for f in act)
    baseline = {"precision": bt / max(bk, 1), "recall": bt / max(bpos, 1), "ons": bk,
                "coverage": float(np.mean(np.any([base_ev[f] for f in act], axis=0)))}
    pd.set_option("display.width", 250); pd.set_option("display.max_columns", 40)
    cols = ["flag", "kind", "half_life", "alpha", "test_pos", "base_rate", "auc_game_x_vendor", "auc_model",
            "ap_vendor_rate", "ap_game_x_vendor", "ap_gbm", "ap_model", "ap_model_no_decay", "ap_model_fixed_subset", "tau"]
    print(f"\nTEST ({dt.date.fromtimestamp(TEST_START)} to {dt.date.fromtimestamp(min(TEST_END, df.ts.max()))}), per flag:\n" + res[cols].round(3).to_string(index=False))
    print("\nTEST macro over fix+perf flags:", {k: round(v, 3) for k, v in macro.items()})
    print("TEST set-level, actionable tier (constraint-selected fix flags vs flags the reporter used):")
    for k, v in sets.items():
        cov = f" coverage={v['coverage']:.3f}" if "coverage" in v else ""
        print(f"  {k:38s} P={v['precision']:.3f} R={v['recall']:.3f} F1={v['f1']:.3f} (n={v['reports']}){cov}")
    print(f"BASELINE proton-autotune rule on explicit-label test reports: P={baseline['precision']:.3f} "
          f"R={baseline['recall']:.3f} ONs={baseline['ons']} coverage={baseline['coverage']:.3f}")
    print(f"EQUAL COVERAGE ({vs['ons']} ONs per side): baseline P={vs['baseline_precision']:.3f} R={vs['baseline_recall']:.3f}"
          f" | model P={vs['model_precision']:.3f} R={vs['model_recall']:.3f}")
    for f, d in sorted(vs["per_flag"].items(), key=lambda kv: -kv[1]["k"]):
        print(f"    {f:16s} k={d['k']:4d} baseline hits={d['baseline_hits']:4d} model hits={d['model_hits']:4d}")

    if args.eval_only:
        (args.out / "metrics.json").write_text(json.dumps(
            {"flags": {f: {"tau": tau[f], "tau_possible": tau_possible[f], "kind": F.FLAGS[f][0], "half_life_days": hl_f[f],
                           "alpha": alpha[f]} for f in fit_flags},
             "equal_coverage_vs_autotune": vs, "test_sets": sets,
             "splits": {"valid_start": dt.date.fromtimestamp(VALID_START).isoformat(),
                        "test_start": dt.date.fromtimestamp(TEST_START).isoformat()}}, indent=1, default=float))
        return

    # 4. final refit on everything, reference = newest report; export
    ref = float(df.ts.max())
    models_dir = args.out / "models"; models_dir.mkdir(exist_ok=True)
    tables = {}
    for f in fit_flags:
        dff = df[rows_for(df, f)]
        enc_all, w_all = encode_all(dff, ref, hl_f[f], dff, f, oof=True)
        m = lgb.LGBMClassifier(**GBM)
        m.fit(design(dff, enc_all), dff[f].values, sample_weight=w_all, categorical_feature=F.CATEGORICAL)
        m.booster_.save_model(str(models_dir / f"{f}.txt"))
        tables[f] = {"tau": tau[f], "tau_possible": tau_possible[f], "kind": F.FLAGS[f][0],
                     "half_life_days": hl_f[f], "alpha": alpha[f]}
    meta = {
        "trained_at": dt.datetime.now().isoformat(timespec="seconds"),
        "data_through": dt.date.fromtimestamp(ref).isoformat(),
        "half_life_days": hl_global, "half_life_sweep_valid_macro_ap": sweep,
        "half_life_sweep_valid_ap_per_flag": {f: {str(h): v for h, v in d.items()} for f, d in ap_hl.items()},
        "splits": {"valid_start": dt.date.fromtimestamp(VALID_START).isoformat(),
                   "test_start": dt.date.fromtimestamp(TEST_START).isoformat()},
        "flags": tables, "test_macro": macro, "test_sets": sets, "target_precision": args.target_precision,
        "possible_precision": args.possible_precision,
        "baseline_autotune": baseline, "equal_coverage_vs_autotune": vs,
        "test_per_flag": res.to_dict(orient="records"), "top_features": imps,
        "features": {"categorical": F.CATEGORICAL, "numeric": F.NUMERIC, "encodings": ENC,
                     "recent_half_life_days": RECENT_HALF_LIFE},
    }
    (args.out / "metrics.json").write_text(json.dumps(meta, indent=1, default=float))
    log(f"exported {len(fit_flags)} models and metrics -> {args.out}; run export.py for the suggestion table")


if __name__ == "__main__":
    main()
