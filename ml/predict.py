# /// script
# requires-python = ">=3.11"
# dependencies = ["lightgbm>=4.3", "pandas>=2.2", "numpy>=1.26", "scikit-learn>=1.4"]
# [tool.uv]
# exclude-newer = "2026-12-01T00:00:00Z"
# ///
"""Recommend launch options for one game on this machine (or a hypothetical one).

Reads the local hardware/software read-only, scores every flag with the trained models,
marks each ON/off against its tuned threshold, applies hard technical gates and the
conflict constraints, and assembles a launch-options string. Never writes anything.

  uv run ml/predict.py 553850                      # HELLDIVERS 2 on this machine
  uv run ml/predict.py 553850 --vendor amd --comp gnome --variant ge
"""
import argparse
import json
import math
import os
import platform
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

import lightgbm as lgb
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import features as F  # noqa: E402
import train as T  # noqa: E402

VENDOR_IDS = {"0x10de": "nvidia", "0x1002": "amd", "0x8086": "intel"}


def sh(*cmd: str) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def os_release() -> dict:
    out = {}
    for path in ("/etc/os-release", "/usr/lib/os-release"):
        try:
            for line in Path(path).read_text().splitlines():
                if "=" in line and not line.startswith("#"):
                    k, v = line.split("=", 1)
                    out[k] = v.strip().strip('"')
            break
        except OSError:
            continue
    return out


def detect() -> dict:
    """Local context, read-only. Every value can be overridden from the command line."""
    vendors = []
    for card in sorted(Path("/sys/class/drm").glob("card[0-9]")):
        vid = (card / "device" / "vendor")
        if vid.exists():
            vendors.append(VENDOR_IDS.get(vid.read_text().strip(), "other"))
    gpu_names = [l.split('"')[5] for l in sh("lspci", "-mm").splitlines() if re.search(r'"(VGA|3D|Display)', l)]
    # prefer a discrete GPU when there are several
    vendor = next((v for v in ("nvidia", "amd", "intel") if v in vendors), vendors[0] if vendors else "other")
    name = next((n for n in gpu_names if F.gpu_vendor(n) == vendor), gpu_names[0] if gpu_names else "")
    if vendor == "nvidia":
        driver = "nvidia-prop" if Path("/proc/driver/nvidia/version").exists() else "nvk/nouveau"
    else:
        m = re.search(r"Mesa (\d+)", sh("glxinfo", "-B"))
        driver = f"mesa{m.group(1)}" if m else "mesa"
    cpu = "other"
    try:
        model = re.search(r"^model name\s*:\s*(.+)$", Path("/proc/cpuinfo").read_text(), re.M)
        cpu = F.cpu_class(model.group(1)) if model else "other"
    except OSError:
        pass
    osr = os_release()
    desktop = (os.environ.get("XDG_CURRENT_DESKTOP") or "").lower()
    comp = F.compositor({"kde": "KWin", "gnome": "GNOME Shell", "hyprland": "Hyprland", "sway": "sway",
                         "i3": "i3", "xfce": "Xfwm4", "x-cinnamon": "Cinnamon"}.get(desktop.split(":")[-1], desktop))
    w, h, r = 1920, 1080, 60
    m = re.search(r"(\d{3,5})x(\d{3,5})\s+([\d.]+)\*", sh("xrandr", "--current"))
    if m:
        w, h, r = int(m.group(1)), int(m.group(2)), round(float(m.group(3)))
    return {
        "vendor": vendor, "driver": driver, "series": F.gpu_series(name), "gpu_name": name, "cpu": cpu,
        "comp": comp, "distro": F.distro_family(osr.get("NAME", "") + " " + osr.get("ID", "")),
        "kernel": F.kernel_mm(platform.release()), "deck": int(osr.get("ID") == "steamos"),
        "flatpak": int((Path.home() / ".var/app/com.valvesoftware.Steam").exists()),
        "variant": "official", "proton_major": math.nan,
        "monitor": {"w": w, "h": h, "r": r, "source": "xrandr" if m else "default"},
    }


def learned_value(df: pd.DataFrame, app: str, flag: str) -> str | None:
    """The token this game's own reports use for a game-specific flag (features.learn_token)."""
    if flag not in F.LEARN:
        return None
    rows = df[(df.app == app) & (df[flag] == 1) & (df.lab == "pos")]
    return F.learn_token(flag, rows.lo_text)


def render(chosen: list[str], prefs: list[str], values: dict, mon: dict) -> str:
    env, wrap, args = [], [], []
    for f in chosen + prefs:
        pos, default = F.RENDER[f]
        tok = values.get(f) or default
        if tok is None:
            continue
        try:
            tok = tok.format(**mon) if "{" in tok else tok
        except KeyError:  # a placeholder only the Core can fill (e.g. {p_cores})
            continue
        {"env": env, "wrap": wrap, "arg": args}[pos].append(tok)
    order = {"prime-run": 0, "gamemoderun": 1, "mangohud": 2}
    wrap.sort(key=lambda t: order.get(t.split()[0], 3))  # gamescope wraps everything else; it goes last
    return " ".join(env + wrap + ["%command%"] + args)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("appid")
    ap.add_argument("--cache", type=Path, default=Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "steamtrain-ml")
    ap.add_argument("--out", type=Path, default=Path(__file__).resolve().parent / "out")
    for k in ("vendor", "driver", "series", "cpu", "comp", "distro", "variant"):
        ap.add_argument(f"--{k}")
    ap.add_argument("--kernel", type=float)
    ap.add_argument("--proton-major", type=float)
    ap.add_argument("--deck", type=int, choices=(0, 1))
    ap.add_argument("--with-preferences", action="store_true", help="also add popular preference flags (gamemoderun, mangohud, ...)")
    args = ap.parse_args()

    meta = json.loads((args.out / "metrics.json").read_text())
    ctx = detect()
    for k in ("vendor", "driver", "series", "cpu", "comp", "distro", "variant", "kernel", "deck"):
        if getattr(args, k) is not None:
            ctx[k] = getattr(args, k)
    if args.proton_major is not None:
        ctx["proton_major"] = args.proton_major

    df = T.load(args.cache)
    ref = float(df.ts.max())
    app = str(args.appid)
    seen = df[df.app == app]
    wd, ac = F.load_external(args.cache)
    ext = wd.get(app, {})
    row = {c: ctx.get(c) for c in F.CATEGORICAL + F.NUMERIC}
    row.update({"engine": F.engine_family(ext.get("engines") or []), "year": float(ext["year"]) if ext.get("year") else math.nan,
                "has_ac": int(app in ac), "ac_status": ac.get(app, "none"), "app": app})
    q = pd.DataFrame([row])
    for c in F.CATEGORICAL:
        q[c] = pd.Categorical(q[c].astype(str), categories=df[c].cat.categories)
    q["gkey"] = "steamdeck" if ctx.get("deck") else str(row["vendor"])
    q["k_app"] = app; q["k_av"] = app + "|" + q.gkey.iat[0]; q["k_ac"] = app + "|" + str(row["comp"])
    q["k_eng"] = str(row["engine"])

    title = seen.title.iloc[-1] if len(seen) else f"app {app}"
    print(f"\n{title}  (appid {app}; {len(seen)} working reports, engine={row['engine']}, "
          f"year={row['year'] if not math.isnan(row['year']) else '?'}, anticheat={row['ac_status']})")
    print(f"context: GPU {ctx['vendor']} {ctx.get('gpu_name') or ctx['series']} [{ctx['driver']}], CPU {ctx['cpu']}, "
          f"{ctx['distro']} kernel {ctx['kernel']}, {ctx['comp']}, deck={ctx['deck']}, proton={ctx['variant']}, "
          f"monitor {ctx['monitor']['w']}x{ctx['monitor']['h']}@{ctx['monitor']['r']} ({ctx['monitor']['source']})")
    if row["ac_status"] in ("Broken", "Denied"):
        print(f"! anti-cheat status is {row['ac_status']}: launch options cannot fix this; online play will not work.")

    probs, taus, gates = {}, {}, {}
    for f, info in meta["flags"].items():
        model = lgb.Booster(model_file=str(args.out / "models" / f"{f}.txt"))
        enc, _ = T.encode_all(df[T.rows_for(df, f)], ref, float(info["half_life_days"]), q, f, oof=False)
        a = info["alpha"]
        probs[f] = float(a * model.predict(T.design(q, enc))[0] + (1 - a) * enc.enc_gv.iat[0])
        taus[f] = info["tau"]
        gates[f] = F.gate(f, ctx)
    eligible = {f: (p if gates[f] is None else 0.0) for f, p in probs.items()}
    chosen = list(T.choose(eligible, taus, ctx["vendor"]))
    prefs = [f for f in probs if F.FLAGS[f][0] in T.POPULAR_KINDS and gates[f] is None and probs[f] > taus[f]]

    print(f"\n{'flag':16s} {'kind':5s} {'p':>6s} {'tau':>6s}  state")
    for f in sorted(probs, key=lambda f: -(probs[f] / max(taus[f], 1e-6))):
        on = f in chosen or (f in prefs)
        state = "ON" if on else "off"
        why = f"  [{gates[f]}]" if gates[f] else ("  [above threshold, dropped by a conflict]" if probs[f] > taus[f]
                                                 and F.FLAGS[f][0] in T.RECOMMEND_KINDS and f not in chosen else "")
        print(f"{f:16s} {F.FLAGS[f][0]:5s} {probs[f]:6.3f} {taus[f]:6.3f}  {state}{why}")
    values = {f: learned_value(df, app, f) for f in chosen + prefs}
    print("\nlaunch options:", render(chosen, prefs if args.with_preferences else [], values, ctx["monitor"]))
    if prefs and not args.with_preferences:
        print("popular with this game (preferences, not applied):", ", ".join(prefs))


if __name__ == "__main__":
    main()
