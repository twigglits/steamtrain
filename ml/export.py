# /// script
# requires-python = ">=3.11"
# dependencies = ["lightgbm>=4.3", "pandas>=2.2", "numpy>=1.26", "scikit-learn>=1.4"]
# [tool.uv]
# exclude-newer = "2026-12-01T00:00:00Z"
# ///
"""Build the suggestion table that steamtrain-data ships (suggestions.json, format 1), and score it.

The table is what the Core reads (DESIGN.md §2). Each entry covers one game and GPU key (nvidia, amd,
intel, steamdeck): the flags in their tier (likely / possible / popular), the probability, the
evidence counts and the exact token, which must pass the token grammar (DESIGN.md §6). Each GPU key
uses its modal context, because the Core has no model to score a user's own context with.

--evaluate builds the table as of TEST_START from the reports before it, then scores the table
itself on the reports after it. It simulates what the Core would do: local gates from each test
report's own context, then the conflict selection. The +7% in RESEARCH.md §6b was measured with
each report's own context; this measures what ships.

Run after train.py (it reuses its per-flag half-lives, blend weights and thresholds), and after
rules.py for the cold-start section:

  uv run ml/export.py --evaluate     # score the as-of-TEST_START table against proton-autotune
  uv run ml/export.py                # build ml/out/suggestions.json from all data
"""
import argparse
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path

import lightgbm as lgb
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import features as F  # noqa: E402
import train as T  # noqa: E402

FORMAT = 1
MIN_APP_REPORTS = 1            # a game needs this many working reports to get a table row (fix entries)
POPULAR_MIN_APP_REPORTS = 3    # ...and this many for popular entries, which below it are only the vendor's habits
EVIDENCE_DAYS = 730            # evidence counts cover this window before the reference date
POSSIBLE_MIN_USED, POSSIBLE_MIN_SHARE = 5, 0.25   # evidence route into 'possible' (tightened 2026-12-04)
# DLLs that WINEDLLOVERRIDES=<dll>=n,b loads as a *proxy* to hook a mod into the game, rather than to fix it.
# An override made only of these is labelled a mod and never goes above 'possible' (never pre-ticked).
# ddraw / d3d8 wrappers (cnc-ddraw, d8vk) for old games are fixes and are not on this list.
MOD_DLLS = {"dinput8": "ASI loader / script hook", "winmm": "ASI loader / Cyber Engine Tweaks",
            "version": "mod loader (version.dll proxy)", "winhttp": "BepInEx / mod loader",
            "dsound": "ASI loader", "xinput1_3": "mod loader proxy", "xinput1_4": "mod loader proxy",
            "d3d9": "ReShade / D3D9 proxy", "d3d11": "ReShade / D3D11 proxy", "dxgi": "ReShade / upscaler mods",
            "opengl32": "ReShade / OpenGL proxy", "dbghelp": "mod loader proxy"}
TIER_RANK = {"likely": 0, "possible": 1, "popular": 2}
PROTON_BUCKET_MIN_SHARE = 0.05  # a Proton bucket gets its own rows when this share of recent reports use it
BUCKET_HABIT_SHARE = 0.05       # a flag a bucket would add to more rows than this is that Proton's habit
ATTRIBUTION = ("Derived from ProtonDB reports (https://www.protondb.com, dump at "
               "https://github.com/bdefore/protondb-data), Open Database License 1.0 with contents under the "
               "Database Contents License 1.0. Engine and release year from Wikidata (CC0); anti-cheat from "
               "AreWeAntiCheatYet (MIT). This table is a derivative database and is offered under the ODbL 1.0.")


def log(*a):
    T.log(*a)


# ---------------------------------------------------------------- the grid: one row per (game, GPU key)
CONTEXT_DAYS = 180   # the per-GPU-key context is today's typical system, not the all-time mode


def report_buckets(frame: pd.DataFrame) -> pd.Series:
    return pd.Series([F.proton_bucket(v, m) for v, m in zip(frame.variant.astype(str), frame.proton_major)],
                     index=frame.index, dtype=object)


def proton_buckets(src: pd.DataFrame) -> dict:
    """{bucket: {column: value}} for the Proton buckets common enough to score on their own: the
    Proton version is the context that matters most (RESEARCH.md §6f), and the Core knows each game's."""
    recent = src[src.ts >= src.ts.max() - CONTEXT_DAYS * T.DAY]
    b = report_buckets(recent)
    share = b.value_counts(normalize=True, dropna=True) * b.notna().mean()
    out = {}
    for name in sorted(share[share >= PROTON_BUCKET_MIN_SHARE].index):
        rows = recent[(b == name).values]
        major = rows.proton_major.mode(dropna=True)
        out[name] = {"variant": str(rows.variant.astype(str).mode().iloc[0]),
                     "proton_major": float(major.iloc[0]) if len(major) else np.nan}
    return out


def make_grid(src: pd.DataFrame, override: dict | None = None) -> pd.DataFrame:
    """One row per (game, GPU key), in the modal context of that key's recent reports, with `override`
    laid over it (a Proton bucket). The trees use kernel and Proton version as clocks, so an all-time
    mode would score every game as of years ago."""
    mode = lambda s: s.mode(dropna=True).iloc[0] if s.notna().any() else np.nan  # noqa: E731
    recent = src[src.ts >= src.ts.max() - CONTEXT_DAYS * T.DAY]
    contexts = recent.groupby("gkey")[F.CATEGORICAL + F.NUMERIC].agg(mode)
    for c, v in (override or {}).items():
        contexts[c] = v
    per_game = ["engine", "year", "has_ac", "ac_status"]
    apps = src.groupby("app")[["title"] + per_game].last().assign(n=src.groupby("app").size())
    apps = apps[apps.n >= MIN_APP_REPORTS]
    parts = []
    for gk in T.GPU_KEYS:
        if gk not in contexts.index:
            continue
        g = pd.DataFrame({"app": apps.index.values, "gkey": gk, "title": apps.title.values, "n": apps.n.values})
        for c in F.CATEGORICAL + F.NUMERIC:
            if c not in per_game:
                g[c] = contexts.loc[gk, c]
            else:  # categoricals are re-coded below; numerics must stay numeric for LightGBM
                g[c] = apps[c].astype(object).values if c in F.CATEGORICAL else apps[c].astype(float).values
        parts.append(g)
    grid = pd.concat(parts, ignore_index=True)
    for c in F.CATEGORICAL:
        grid[c] = pd.Categorical(grid[c].astype(str), categories=src[c].cat.categories)
    grid["k_app"] = grid.app
    grid["k_av"] = grid.app + "|" + grid.gkey
    grid["k_ac"] = grid.app + "|" + grid.comp.astype(str)
    grid["k_eng"] = grid.engine.astype(str)
    return grid


def score_grids(src: pd.DataFrame, ref: float, meta: dict, grids: dict) -> dict:
    """Per flag: refit on src (trusted rows) once, score each grid with the blend train.py chose.
    {grid name: {flag: probabilities}}."""
    probs = {name: {} for name in grids}
    for f, info in meta["flags"].items():
        dff = src[T.rows_for(src, f)]
        hl = float(info["half_life_days"])
        enc, w = T.encode_all(dff, ref, hl, dff, f, oof=True)
        m = lgb.LGBMClassifier(**T.GBM)
        m.fit(T.design(dff, enc), dff[f].values, sample_weight=w, categorical_feature=F.CATEGORICAL)
        a = info["alpha"]
        for name, grid in grids.items():
            enc_g, _ = T.encode_all(dff, ref, hl, grid, f, oof=False)
            probs[name][f] = a * m.predict_proba(T.design(grid, enc_g))[:, 1] + (1 - a) * enc_g.enc_gv.values
    return probs


def evidence(src: pd.DataFrame, ref: float, flags) -> dict:
    """Raw counts among trusted reports for each (game, GPU key) in the evidence window:
    {flag: (used Series, reports Series)} plus the earliest report month."""
    recent = src[src.ts >= ref - EVIDENCE_DAYS * T.DAY]
    out = {}
    for f in flags:
        r = recent[T.rows_for(recent, f)]
        g = r.groupby("k_av")[f]
        out[f] = (g.sum(), g.size())
    since = recent.groupby("k_av").ts.min().map(lambda t: dt.date.fromtimestamp(t).strftime("%Y-%m"))
    return out, since


def learned_tokens(src: pd.DataFrame, flags) -> dict:
    """{(app, flag): token} for game-specific flags, from that game's reports with launch options."""
    out = {}
    pos = src[src.lab == "pos"]
    for f in flags:
        if f not in F.LEARN:
            continue
        for app, texts in pos[pos[f] == 1].groupby("app").lo_text:
            tok = F.learn_token(f, texts)
            if tok:
                out[(app, f)] = tok
    return out


def mod_hint(f: str, token: str) -> str | None:
    """'for mods' label for a DLL override made only of known proxy-hook DLLs, else None."""
    if f != "dll_overrides":
        return None
    value = token.split("=", 1)[1].strip('"')
    dlls = {d.strip().lower().removesuffix(".dll") for part in value.split(";") for d in part.split("=")[0].split(",")}
    dlls.discard("")
    if dlls and dlls <= set(MOD_DLLS):
        return ", ".join(sorted({MOD_DLLS[d] for d in dlls}))
    return None


def tier_of(f: str, p: float, info: dict, used: int, reports: int) -> str | None:
    if F.FLAGS[f][0] in T.RECOMMEND_KINDS:
        if p >= info["tau"]:
            return "likely"
        if p >= info["tau_possible"] or (used >= POSSIBLE_MIN_USED and reports and used / reports >= POSSIBLE_MIN_SHARE):
            return "possible"
        return None
    return "popular" if p > info["tau"] else None


def vendor_ok(f: str, gkey: str) -> bool:
    allowed = F.VENDOR_ONLY.get(f)
    return allowed is None or ("amd" if gkey == "steamdeck" else gkey) in allowed


def build(src: pd.DataFrame, ref: float, meta: dict):
    """The table: default rows (official Proton, the modal context) per (game, GPU key), and per Proton
    bucket only the rows whose fix entries differ from the default ones. A bucket row holds fix entries
    only: popular (perf, pref) entries are habits, the gate does not score them, and per bucket they
    would triple the file. The Core takes them from the default row."""
    flags = list(meta["flags"])
    buckets = proton_buckets(src)
    grids = {None: make_grid(src)} | {b: make_grid(src, ctx) for b, ctx in buckets.items()}
    grid = grids[None]
    for b, g in grids.items():
        assert (g.k_av.values == grid.k_av.values).all(), b  # same rows, same order
    log(f"grid: {grid.app.nunique()} games x {grid.gkey.nunique()} GPU keys = {len(grid)} rows; "
        f"Proton buckets {buckets}")
    probs_all = score_grids(src, ref, meta, grids)
    ev, since = evidence(src, ref, flags)
    toks = learned_tokens(src, flags)
    dropped, counts = {"no_token": 0, "unsafe_token": 0}, {t: 0 for t in TIER_RANK}
    games = table_rows(grid, probs_all[None], flags, meta, ev, since, toks, dropped, counts)
    by_proton, extra, habits = {}, {"rows": 0, "entries": 0}, {}
    fix = lambda es: [e for e in es if F.FLAGS[e["flag"]][0] in T.RECOMMEND_KINDS]  # noqa: E731
    for b in buckets:
        rows = table_rows(grid, probs_all[b], flags, meta, ev, since, toks, {"no_token": 0, "unsafe_token": 0},
                          {t: 0 for t in TIER_RANK}, keep_empty=True)
        pairs = [(app, gk, fix(es), fix(games.get(app, {}).get(gk, [])))
                 for app, keys in rows.items() for gk, es in keys.items() if gk != "title"]
        # A flag the bucket would add to a large share of all rows is what that Proton's users set
        # everywhere (Wayland on GE, WineD3D on Experimental), not a fix for the game: those rows keep
        # the default row's entry for it, and the bucket says nothing about it.
        added = {}
        for _, _, mine, default in pairs:
            had = {e["flag"] for e in default}
            for e in mine:
                if e["flag"] not in had:
                    added[e["flag"]] = added.get(e["flag"], 0) + 1
        habits[b] = {f for f, n in added.items() if n > BUCKET_HABIT_SHARE * len(grid)}
        for app, gk, mine, default in pairs:
            mine = [e for e in mine if e["flag"] not in habits[b]] + [e for e in default if e["flag"] in habits[b]]
            mine.sort(key=lambda e: (TIER_RANK[e["tier"]], -e["p"]))
            if [(e["flag"], e["tier"]) for e in mine] != [(e["flag"], e["tier"]) for e in default]:
                by_proton.setdefault(app, {}).setdefault(gk, {})[b] = mine
                extra["rows"] += 1; extra["entries"] += len(mine)
    log(f"Proton buckets: {extra['rows']} rows differ from the default, {extra['entries']} entries; "
        f"habits left to the default rows: { {b: sorted(h) for b, h in habits.items()} }")
    return games, by_proton, grid, probs_all, dropped, counts, habits


def table_rows(grid, probs, flags, meta, ev, since, toks, dropped, counts, keep_empty=False) -> dict:
    """{app: {"title": ..., gkey: [entries]}} for one grid's probabilities. keep_empty keeps a
    (game, key) with no entries, which a Proton bucket needs to say "nothing here" over the default."""
    games = {}
    for i in range(len(grid)):
        app, gk, key = grid.app.iat[i], grid.gkey.iat[i], grid.k_av.iat[i]
        entries = []
        for f in flags:
            if not vendor_ok(f, gk):
                continue
            used = int(ev[f][0].get(key, 0)); reports = int(ev[f][1].get(key, 0))
            t = tier_of(f, float(probs[f][i]), meta["flags"][f], used, reports)
            if not t or (t == "popular" and grid.n.iat[i] < POPULAR_MIN_APP_REPORTS):
                continue
            pos, default = F.RENDER[f]
            token = toks.get((app, f)) or default
            if token is None:
                dropped["no_token"] += 1
                continue
            if not F.safe_token(pos, token):
                dropped["unsafe_token"] += 1
                continue
            entry = {"flag": f, "tier": t, "p": round(float(probs[f][i]), 3), "used": used,
                     "reports": reports, "since": since.get(key), "token": token}
            hint = mod_hint(f, token)
            if hint:
                entry["mod"] = hint
                if t == "likely":
                    entry["tier"] = t = "possible"
                counts["mod"] = counts.get("mod", 0) + 1
            entries.append(entry)
            counts[t] += 1
        if entries or keep_empty:
            entries.sort(key=lambda e: (TIER_RANK[e["tier"]], -e["p"]))
            games.setdefault(app, {"title": grid.title.iat[i]})[gk] = entries
    return games


def vocabulary(meta: dict) -> dict:
    groups = {}
    for grp in F.CONFLICTS:
        for f in grp:
            groups.setdefault(f, set()).update(grp - {f})
    return {f: {"kind": F.FLAGS[f][0], "position": F.RENDER[f][0], "token": F.RENDER[f][1],
                "conflicts": sorted(groups.get(f, ())), "gate": F.gate_spec(f),
                "proton_options": F.PROTON_OPTIONS.get(f, [])} for f in meta["flags"]}


COND = re.compile(r"^(\w+) (==|!=|<=|>) (.+)$")


def cold_start(out_dir: Path, meta: dict) -> dict:
    """rules.py's trees as data: per flag, the leaves whose rate reaches the 'possible' bar, each a
    list of structured conditions. Cold-start output never goes above 'possible'."""
    path = out_dir / "rules.json"
    if not path.exists():
        log("no rules.json; cold_start left empty (run rules.py first)")
        return {}
    out = {}
    for f, r in json.loads(path.read_text()).items():
        info = meta["flags"].get(f)
        if not info or info["kind"] not in T.RECOMMEND_KINDS:
            continue
        leaves = []
        for leaf in r["leaves"]:
            if leaf["rate"] < info["tau_possible"]:
                continue
            conds = []
            for c in leaf["if"]:
                name, op, val = COND.match(c).groups()
                conds.append({"feature": name, "op": op, "value": float(val) if op in ("<=", ">") else val})
            leaves.append({"if": conds, "p": round(leaf["rate"], 3)})
        if leaves and F.RENDER[f][1] and F.safe_token(F.RENDER[f][0], F.RENDER[f][1]):
            out[f] = {"tier": "possible", "leaves": leaves}
    return out


# ---------------------------------------------------------------- evaluation of the table itself
def core_select(entries: list[dict], ctx: dict, tiers: set) -> list[str]:
    """What the Core does with a table entry: local gates, then conflicts (better tier, then higher p, wins)."""
    chosen = []
    for e in entries:  # already sorted by tier, then p
        f = e["flag"]
        if e["tier"] not in tiers or F.FLAGS[f][0] not in T.RECOMMEND_KINDS or F.gate(f, ctx):
            continue
        if any(len(g & set(chosen + [f])) > 1 for g in F.CONFLICTS):
            continue
        chosen.append(f)
    return chosen


def evaluate(df: pd.DataFrame, meta: dict):
    trv, test = df[df.ts < T.TEST_START], df[(df.ts >= T.TEST_START) & (df.ts < T.TEST_END)]
    log(f"building the table as of {dt.date.fromtimestamp(T.TEST_START)} from {len(trv)} earlier reports")
    games, by_proton, grid, probs_all, dropped, counts, habits = build(trv, T.TEST_START, meta)
    log(f"table: {len(games)} games; entries by tier {counts}; dropped {dropped}")
    act = [f for f in meta["flags"] if F.FLAGS[f][0] in T.RECOMMEND_KINDS]
    ev = test[test.lab.isin(["pos", "neg"]).values].reset_index(drop=True)
    in_table = ev.app.isin(set(games)).values
    log(f"test reports with explicit labels: {len(ev)}; whose game has a table row: {int(in_table.sum())}")
    # each report gets its Proton bucket's rows when the table has that bucket, as the Core does
    bucket = report_buckets(ev).where(lambda b: b.isin([k for k in probs_all if k is not None]), None)
    log("test reports by Proton bucket: " + ", ".join(f"{k} {v}" for k, v in
                                                       bucket.fillna("default").value_counts().items()))

    # set level: likely only, and likely + possible, as the Core would select them
    res = {}
    for name, tiers in (("likely", {"likely"}), ("likely+possible", {"likely", "possible"})):
        for subset, mask in (("explicit", np.ones(len(ev), bool)), ("with_launch_options", ev.lab.values == "pos"),
                             ("failed_oob_then_worked", (ev.lab.values == "pos") & (ev.fixed.values == 1))):
            tp = fp = fn = covered = 0
            for i in np.flatnonzero(mask):
                r = ev.iloc[i]
                b = bucket.iat[i]
                entries = games.get(r.app, {}).get(r.gkey, [])
                mine = by_proton.get(r.app, {}).get(r.gkey, {}).get(b) if b else None
                if mine is not None:  # the bucket's fix entries, the default row's popular ones
                    entries = sorted(mine + [e for e in entries if F.FLAGS[e["flag"]][0] not in T.RECOMMEND_KINDS],
                                     key=lambda e: (TIER_RANK[e["tier"]], -e["p"]))
                ctx = {"vendor": r.vendor, "kernel": r.kernel, "variant": r.variant, "comp": r.comp, "deck": r.deck}
                rec = set(core_select(entries, ctx, tiers))
                used = {f for f in act if r[f] == 1}
                tp += len(rec & used); fp += len(rec - used); fn += len(used - rec); covered += bool(rec)
            n = int(mask.sum())
            res[f"{name}/{subset}"] = {"n": n, "precision": tp / max(tp + fp, 1), "recall": tp / max(tp + fn, 1),
                                       "coverage": covered / max(n, 1), "suggestions": tp + fp}

    # equal coverage against proton-autotune: table p (0 for games without a row) vs the rule
    row_of = {k: i for i, k in enumerate(grid.k_av.values)}
    idx = ev.k_av.map(row_of)
    rows = idx.fillna(0).astype(int).values
    p_default = {f: np.where(idx.notna(), probs_all[None][f][rows], 0.0) for f in act}
    p_table = {}
    for f in act:
        p = p_default[f].copy()
        for b in (k for k in probs_all if k is not None):
            if f in habits[b]:
                continue  # the bucket ships the default row's entry for it
            m = (bucket == b).values & idx.notna().values
            p[m] = probs_all[b][f][rows[m]]
        p_table[f] = p
    base = T.autotune_baseline(trv, ev, act, T.TEST_START)
    vs = T.equal_coverage(ev, p_table, base, act)
    vs_default = T.equal_coverage(ev, p_default, base, act)
    per_report = meta.get("equal_coverage_vs_autotune", {})

    print(f"\nTABLE AS SHIPPED, built {dt.date.fromtimestamp(T.TEST_START)}, scored on later reports (fix flags only)")
    for k, v in res.items():
        print(f"  {k:42s} P={v['precision']:.3f} R={v['recall']:.3f} coverage={v['coverage']:.3f} "
              f"suggestions={v['suggestions']} (n={v['n']})")
    print(f"\nEQUAL COVERAGE vs proton-autotune ({vs['ons']} ONs each): baseline P={vs['baseline_precision']:.3f} "
          f"R={vs['baseline_recall']:.3f} | table P={vs['model_precision']:.3f} R={vs['model_recall']:.3f}"
          f" (default rows only: P={vs_default['model_precision']:.3f})")
    if per_report:
        print(f"  (per-report model in train.py: P={per_report['model_precision']:.3f} at {per_report['ons']} ONs)")
    for f, d in sorted(vs["per_flag"].items(), key=lambda kv: -kv[1]["k"])[:14]:
        print(f"    {f:16s} k={d['k']:4d} baseline hits={d['baseline_hits']:4d} table hits={d['model_hits']:4d}")
    return {"set_level": res, "equal_coverage_vs_autotune": vs, "equal_coverage_default_rows_only": vs_default,
            "dropped": dropped, "tier_counts": counts, "games": len(games),
            "proton_buckets": [k for k in probs_all if k is not None],
            "proton_bucket_rows": sum(len(v) for g in by_proton.values() for v in g.values())}


def main():
    global MIN_APP_REPORTS
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cache", type=Path, default=Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "steamtrain-ml")
    ap.add_argument("--out", type=Path, default=Path(__file__).resolve().parent / "out")
    ap.add_argument("--evaluate", action="store_true", help="score the as-of-TEST_START table instead of exporting")
    ap.add_argument("--min-app-reports", type=int, default=MIN_APP_REPORTS,
                    help=f"working reports a game needs for a table row (default {MIN_APP_REPORTS})")
    T.add_split_args(ap)
    args = ap.parse_args()
    MIN_APP_REPORTS = args.min_app_reports
    meta = json.loads((args.out / "metrics.json").read_text())
    df = T.load(args.cache)
    T.set_splits(args, float(df.ts.max()))
    if args.evaluate:
        result = evaluate(df, meta)
        (args.out / "table_eval.json").write_text(json.dumps(result, indent=1, default=float))
        return
    ref = float(df.ts.max())
    games, by_proton, _, probs_all, dropped, counts, _ = build(df, ref, meta)
    data = {"format": FORMAT, "data_through": dt.date.fromtimestamp(ref).isoformat(),
            "built": dt.date.today().isoformat(), "attribution": ATTRIBUTION,
            "gpu_keys": list(T.GPU_KEYS), "flags": vocabulary(meta), "games": games,
            "proton_buckets": [k for k in probs_all if k is not None], "by_proton": by_proton,
            "cold_start": cold_start(args.out, meta)}
    # every token in the file passes the grammar, or the export fails: the Core re-checks, but never relies on it
    rows = [(a, gk, es) for a, g in games.items() for gk, es in g.items() if gk != "title"]
    rows += [(a, gk, es) for a, g in by_proton.items() for gk, bs in g.items() for es in bs.values()]
    bad = [(a, gk, e["token"]) for a, gk, es in rows for e in es if not F.safe_token(F.RENDER[e["flag"]][0], e["token"])]
    if bad:
        raise SystemExit(f"unsafe tokens in export: {bad[:5]}")
    path = args.out / "suggestions.json"
    path.write_text(json.dumps(data, separators=(",", ":"), ensure_ascii=False))
    log(f"{path}: {len(games)} games, entries by tier {counts}, dropped {dropped}, "
        f"cold-start flags {len(data['cold_start'])}, {path.stat().st_size / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
