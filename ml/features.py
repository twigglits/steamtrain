"""Labels and features for the launch-option model.

Labels: free-text ProtonDB `launchOptions` (and the pre-2022 structured `launchFlagsUsed`)
normalised into a fixed vocabulary of boolean flags. Value-bearing options (gamescope's
-w/-h/-r, HDR, frame caps) are booleanised here; their values depend on the user's own
monitor and are filled in locally at apply time, never learned.

Features: the game (Steam app id), GPU vendor/series/driver stack, CPU vendor, distro family,
kernel, compositor/session, Steam Deck, Flatpak Steam, Proton variant and major version,
game engine and release year (Wikidata), anti-cheat (AreWeAntiCheatYet).
"""
import json
import math
import re
import shlex
from collections import Counter
from pathlib import Path

# name -> (kind, pattern). kind: fix (makes a game work), perf (performance), pref (preference)
FLAGS = {
    "nvapi":          ("fix",  r"PROTON_ENABLE_NVAPI=1"),
    "disable_nvapi":  ("fix",  r"PROTON_DISABLE_NVAPI=1"),
    "hide_nvidia":    ("fix",  r"PROTON_HIDE_NVIDIA_GPU="),
    "wined3d":        ("fix",  r"PROTON_USE_WINED3D=1|PROTON_USE_WINED3D11=1"),
    "no_d3d11":       ("fix",  r"PROTON_NO_D3D1[01]=1"),
    "wayland":        ("fix",  r"PROTON_ENABLE_WAYLAND=1"),
    "no_esync_fsync": ("fix",  r"PROTON_NO_(?:E|F)SYNC=1"),
    "vkd3d_config":   ("fix",  r"VKD3D_CONFIG="),
    "vkd3d_compat":   ("fix",  r"VKD3D_FEATURE_LEVEL=|VKD3D_DISABLE_EXTENSIONS="),
    "dll_overrides":  ("fix",  r"WINEDLLOVERRIDES="),
    "large_address":  ("fix",  r"PROTON_FORCE_LARGE_ADDRESS_AWARE=1"),
    "game_drive":     ("fix",  r"PROTON_SET_GAME_DRIVE=1"),
    "prefer_sdl":     ("fix",  r"PROTON_PREFER_SDL=1"),
    "sdl_videodriver": ("fix", r"SDL_VIDEODRIVER="),
    "gamescope":      ("fix",  r"\bgamescope\b"),
    # Unity spells these -force-d3d11 / -force-vulkan; the lookbehind keeps -no-dx11 etc. out
    "arg_dx11":       ("fix",  r"(?<![\w-])-(?:dx11|d3d11|force-d3d11)\b|--use-d3d11"),
    "arg_dx12":       ("fix",  r"(?<![\w-])-(?:dx12|d3d12|force-d3d12)\b"),
    "arg_vulkan":     ("fix",  r"(?<![\w-])-(?:force-)?vulkan\b"),
    "windowed":       ("fix",  r"(?<![\w-])-(?:windowed|window|noborder|popupwindow)\b|-screen-fullscreen\s+0\b"),
    "skip_launcher":  ("fix",  r"--(?:launcher-skip|skip-launcher)\b"),
    "steamdeck_env":  ("fix",  r"(?i)\b(?:SteamDeck|SteamOS)=1\b"),
    "cpu_topology":   ("fix",  r"WINE_CPU_TOPOLOGY="),
    "cpu_affinity":   ("fix",  r"\btaskset\b"),
    "openssl_cap":    ("fix",  r"OPENSSL_ia32cap="),
    "pulse_latency":  ("fix",  r"PULSE_LATENCY_MSEC="),
    "hybrid_gpu":     ("fix",  r"\bprime-run\b|DRI_PRIME=|__NV_PRIME_RENDER_OFFLOAD=|DXVK_FILTER_DEVICE_NAME=|VK_ICD_FILENAMES=|MESA_VK_DEVICE_SELECT="),
    "ntsync":         ("perf", r"PROTON_USE_NTSYNC=1"),
    "dxvk_async":     ("perf", r"DXVK_ASYNC=1"),
    "radv_perftest":  ("perf", r"RADV_PERFTEST="),
    "all_cores":      ("perf", r"(?i)(?<![\w-])-useallavailablecores\b"),
    "no_ld_preload":  ("perf", r"LD_PRELOAD=(?:\"\"|''|(?=\s|$))"),
    "hdr":            ("pref", r"PROTON_ENABLE_HDR=1|DXVK_HDR=1|ENABLE_HDR_WSI=1"),
    "fsr4_upgrade":   ("pref", r"PROTON_FSR4_UPGRADE="),
    "dlss_upgrade":   ("pref", r"PROTON_DLSS_UPGRADE="),
    "wine_fsr":       ("pref", r"WINE_FULLSCREEN_FSR=1"),
    "frame_cap":      ("pref", r"DXVK_FRAME_RATE=|\bstrangle\b"),
    "gamemode":       ("pref", r"\bgamemoderun\b|\bgame-performance\b"),
    "mangohud":       ("pref", r"\bmangohud\b|MANGOHUD="),
    "skip_intro":     ("pref", r"(?<![\w-])-(?:skipintro|nosplash|novid|skipstartscreen)\b"),
}
RX = {f: re.compile(p) for f, (_, p) in FLAGS.items()}
# pre-2022 ProtonDB form: structured checkboxes
LEGACY = {"enableNvapi": "nvapi", "useWineD3d11": "wined3d", "disableEsync": "no_esync_fsync",
          "disableFsync": "no_esync_fsync", "hideNvidia": "hide_nvidia", "largeAddressAware": "large_address",
          "gameDrive": "game_drive", "disableD3d11": "no_d3d11", "disableD3d10": "no_d3d11"}

# at most one flag from each group may be recommended together
CONFLICTS = [
    {"arg_dx11", "arg_dx12", "arg_vulkan"},
    {"wined3d", "vkd3d_config"}, {"wined3d", "dxvk_async"}, {"wined3d", "arg_dx12"}, {"wined3d", "arg_vulkan"},
    {"ntsync", "no_esync_fsync"}, {"nvapi", "disable_nvapi"}, {"no_d3d11", "arg_dx11"},
    {"cpu_topology", "cpu_affinity"},
]
VENDOR_ONLY = {"nvapi": {"nvidia"}, "disable_nvapi": {"nvidia"}, "hide_nvidia": {"nvidia"}, "dlss_upgrade": {"nvidia"},
               "radv_perftest": {"amd"}}

def gate(flag: str, ctx: dict) -> str | None:
    """Hard technical preconditions. Returns why a flag cannot apply in this context, else None."""
    k = ctx.get("kernel") or 0.0
    if flag == "ntsync" and k and k < 6.14:
        return "needs kernel >= 6.14 (ntsync driver)"
    if flag == "dxvk_async" and ctx.get("variant") != "ge":
        return "DXVK_ASYNC only exists in GE-Proton builds"
    if flag == "wayland" and ctx.get("comp") in ("x11-tiling", "xfwm"):
        return "X11 session"
    if flag == "steamdeck_env" and ctx.get("deck"):
        return "already a Steam Deck"
    if flag in VENDOR_ONLY and ctx.get("vendor") not in VENDOR_ONLY[flag]:
        return f"{'/'.join(sorted(VENDOR_ONLY[flag]))} only"
    return None


# canonical rendering of each flag into the launch-options string: (position, default token)
# position: env (before the command), wrap (wrapper program), arg (after %command%)
RENDER = {
    "nvapi": ("env", "PROTON_ENABLE_NVAPI=1"), "hide_nvidia": ("env", "PROTON_HIDE_NVIDIA_GPU=0"),
    "wined3d": ("env", "PROTON_USE_WINED3D=1"), "wayland": ("env", "PROTON_ENABLE_WAYLAND=1"),
    "no_esync_fsync": ("env", "PROTON_NO_ESYNC=1 PROTON_NO_FSYNC=1"), "vkd3d_config": ("env", None),
    "dll_overrides": ("env", None), "gamescope": ("wrap", "gamescope -f -W {w} -H {h} -r {r} --"),
    "arg_dx11": ("arg", "-dx11"), "arg_dx12": ("arg", "-dx12"), "arg_vulkan": ("arg", "-vulkan"),
    "skip_launcher": ("arg", "--launcher-skip"), "steamdeck_env": ("env", "SteamDeck=1"),
    "cpu_topology": ("env", None), "pulse_latency": ("env", None),
    "hybrid_gpu": ("wrap", "prime-run"), "ntsync": ("env", "PROTON_USE_NTSYNC=1"),
    "dxvk_async": ("env", "DXVK_ASYNC=1"), "radv_perftest": ("env", None),
    "all_cores": ("arg", "-useallavailablecores"), "hdr": ("env", "PROTON_ENABLE_HDR=1"),
    "fsr4_upgrade": ("env", "PROTON_FSR4_UPGRADE=1"), "dlss_upgrade": ("env", "PROTON_DLSS_UPGRADE=1"),
    "gamemode": ("wrap", "gamemoderun"), "mangohud": ("wrap", "mangohud"), "skip_intro": ("arg", None),
    "disable_nvapi": ("env", "PROTON_DISABLE_NVAPI=1"), "no_d3d11": ("env", "PROTON_NO_D3D11=1"),
    "vkd3d_compat": ("env", None), "large_address": ("env", "PROTON_FORCE_LARGE_ADDRESS_AWARE=1"),
    "game_drive": ("env", "PROTON_SET_GAME_DRIVE=1"), "prefer_sdl": ("env", "PROTON_PREFER_SDL=1"),
    "sdl_videodriver": ("env", None), "windowed": ("arg", "-windowed"), "cpu_affinity": ("wrap", "taskset -c {p_cores}"),
    "openssl_cap": ("env", 'OPENSSL_ia32cap="~0x20000000"'), "no_ld_preload": ("env", 'LD_PRELOAD=""'),
    "wine_fsr": ("env", "WINE_FULLSCREEN_FSR=1"), "frame_cap": ("env", None),
}

# ---------------------------------------------------------------- tokens (DESIGN.md §6)
# A launch-options string runs through a shell, and learned tokens come from crowd free text, so
# every token must be in a canonical, inert form. The Core re-checks the same grammar on load.

# flags whose exact token is game-specific, learned from that game's own reports
LEARN = {"dll_overrides", "vkd3d_config", "vkd3d_compat", "sdl_videodriver", "cpu_topology", "pulse_latency",
         "radv_perftest", "skip_launcher", "skip_intro", "steamdeck_env", "arg_vulkan", "arg_dx11", "arg_dx12"}
# wrappers are never learned: only these templates, whose {placeholders} the Core fills locally
WRAPPERS = {tok for pos, tok in RENDER.values() if pos == "wrap" and tok}
# a value free of $ ` " ' \ newlines and %, which Steam itself expands (%command%)
ENV_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=[^$`\"'\\\n%]*")
PLAIN_VALUE = re.compile(r"[\w.,:/+=@-]+")
ARG_WORD = re.compile(r"--?[A-Za-z][\w.-]*(?:=[\w.,:/+-]*)?")
MIN_TOKEN_VOTES = 3


def render_env(words: list[str]) -> str:
    """Canonical form of NAME=value words: unquoted when plain, else in double quotes."""
    out = []
    for w in words:
        name, value = w.split("=", 1)
        out.append(f"{name}={value}" if PLAIN_VALUE.fullmatch(value) else f'{name}="{value}"')
    return " ".join(out)


def safe_token(position: str, token: str | None) -> bool:
    """True only for a token that is inert in a shell and already in canonical form."""
    if not token:
        return False
    if position == "wrap":
        return token in WRAPPERS
    try:
        words = shlex.split(token)
    except ValueError:
        return False
    if not words:
        return False
    if position == "env":
        return all(ENV_WORD.fullmatch(w) for w in words) and render_env(words) == token
    return all(ARG_WORD.fullmatch(w) for w in words) and " ".join(words) == token


def learn_token(flag: str, texts) -> str | None:
    """The most common safe token for this flag across a game's reports: one vote per report,
    at least MIN_TOKEN_VOTES reports. None when no token qualifies."""
    pos = RENDER[flag][0]
    votes = Counter()
    for text in texts:
        try:
            words = shlex.split(text or "")
        except ValueError:
            continue
        found = set()
        for w in words:
            if RX[flag].search(w):
                tok = render_env([w]) if pos == "env" and ENV_WORD.fullmatch(w) else w
                if safe_token(pos, tok):
                    found.add(tok)
        votes.update(found)
    if not votes:
        return None
    tok, n = votes.most_common(1)[0]
    return tok if n >= MIN_TOKEN_VOTES else None


# Direct3D versions a flag only means something for. Reports do not record the game's API, so
# this gate exists only for the Core, which reads it from the installed game's binaries.
API_ONLY = {"arg_dx11": ["d3d11"], "no_d3d11": ["d3d11"], "arg_dx12": ["d3d12"],
            "vkd3d_config": ["d3d12"], "vkd3d_compat": ["d3d12"]}

# Sets of Proton's own options (from its `proton` script or Steam's per-game config) of which
# any one, fully applied, makes a flag redundant: the Core reports it as `proton-applies`.
PROTON_OPTIONS = {"game_drive": [["gamedrive"]], "no_esync_fsync": [["noesync", "nofsync"]],
                  "disable_nvapi": [["disablenvapi"]], "nvapi": [["forcenvapi"], ["enablenvapi"]],
                  "large_address": [["forcelgadd"]]}


def gate_spec(flag: str) -> dict:
    """The hard gates of `gate`, as data for the Core (closed predicate set: vendor, min_kernel,
    session, deck, proton_variant, api). A Steam Deck counts as an AMD GPU. `api` is checked only
    by the Core (see API_ONLY)."""
    g = {}
    if flag in API_ONLY:
        g["api"] = API_ONLY[flag]
    if flag in VENDOR_ONLY:
        g["vendor"] = sorted(VENDOR_ONLY[flag])
    if flag == "ntsync":
        g["min_kernel"] = "6.14"
    if flag == "dxvk_async":
        g["proton_variant"] = ["ge"]
    if flag == "wayland":
        g["session"] = ["wayland"]
    if flag == "steamdeck_env":
        g["deck"] = False
    return g


CATEGORICAL = ["vendor", "driver", "series", "cpu", "comp", "distro", "variant", "engine", "ac_status"]
NUMERIC = ["kernel", "proton_major", "deck", "flatpak", "year", "has_ac"]


def gpu_vendor(g: str) -> str:
    g = g.lower()
    if "nvidia" in g or "geforce" in g:
        return "nvidia"
    if "amd" in g or "radeon" in g or "van gogh" in g or "custom gpu 0405" in g:
        return "amd"
    return "intel" if "intel" in g else "other"


def driver_stack(vendor: str, drv: str) -> str:
    d = (drv or "").lower()
    if vendor == "nvidia":
        return "nvidia-prop" if d.startswith("nvidia") else "nvk/nouveau"
    m = re.search(r"mesa\s*(\d+)", d)
    return f"mesa{m.group(1)}" if m else ("mesa" if "mesa" in d else "other")


SERIES = [(r"rtx\s*50", "rtx50"), (r"rtx\s*40", "rtx40"), (r"rtx\s*30", "rtx30"), (r"rtx\s*20", "rtx20"),
          (r"gtx\s*16", "gtx16"), (r"gtx\s*10", "gtx10"), (r"gtx\s*9\d\d", "gtx9"),
          (r"rx\s*9\d{3}", "rx9000"), (r"rx\s*7\d{3}", "rx7000"), (r"rx\s*6\d{3}", "rx6000"),
          (r"rx\s*5\d{3}", "rx5000"), (r"vega|rx\s*5\d0|rx\s*4\d0", "polaris/vega"), (r"\barc\b", "arc"),
          (r"van gogh|custom gpu 0405", "deck-apu"), (r"radeon\s*(?:\d{3}m|graphics)|uhd|iris|hd graphics", "igpu")]


def gpu_series(g: str) -> str:
    g = g.lower()
    return next((lab for pat, lab in SERIES if re.search(pat, g)), "other")


def cpu_class(cpu: str) -> str:
    """CPU class, not just vendor: hybrid P/E-core Intel parts and X3D (two-CCD V-cache) Ryzens are the
    ones that need WINE_CPU_TOPOLOGY / taskset / OPENSSL_ia32cap far more often (RESEARCH.md §3)."""
    c = cpu or ""
    m = re.search(r"i[3579]-(\d{4,5})", c)
    if m:
        digits = m.group(1)
        gen = int(digits[:2]) if len(digits) == 5 else int(digits[0])
        return "intel-hybrid" if gen >= 12 else "intel-legacy"
    if re.search(r"Core\(TM\) Ultra|Core Ultra", c):
        return "intel-hybrid"
    if "Custom APU" in c:
        return "deck-apu"
    if "X3D" in c:
        return "amd-x3d"
    if "Ryzen" in c or "Threadripper" in c:
        return "amd-ryzen"
    if "AMD" in c:
        return "amd-other"
    return "intel-other" if "Intel" in c else "other"


def label_class(resp: dict) -> str:
    """How far a working report's flag labels can be trusted.
    pos: launch options given, so listed flags are 1 and unlisted ones 0.
    neg: said no tinkering, or worked out of the box with no customisation, so every fix flag is 0.
    unk: neither; missing flags here mean "not said", not "not used"."""
    if label_text(resp).strip() or isinstance(resp.get("launchFlagsUsed"), dict):
        return "pos"
    cu = resp.get("customizationsUsed")
    tinkered = isinstance(cu, dict) and any(cu.values())
    if not tinkered and resp.get("tinkerOverride") != "yes" and (
            resp.get("tinkerOverride") == "no" or resp.get("verdictOob") == "yes"):
        return "neg"
    return "unk"


def compositor(wm: str | None) -> str:
    w = (wm or "").lower()
    for key, lab in [("kwin", "kwin"), ("gnome", "gnome"), ("mutter", "gnome"), ("gamescope", "gamescope"),
                     ("wlroots", "wlroots"), ("hyprland", "wlroots"), ("sway", "wlroots"), ("niri", "wlroots"),
                     ("i3", "x11-tiling"), ("xfwm", "xfwm"), ("cinnamon", "gnome")]:
        if key in w:
            return lab
    return "unknown" if not w else "other"


def distro_family(os_name: str) -> str:
    o = (os_name or "").lower()
    for keys, lab in [(("steamos",), "steamos"), (("bazzite", "nobara", "fedora", "ultramarine"), "fedora"),
                      (("arch", "cachyos", "endeavour", "manjaro", "garuda"), "arch"),
                      (("ubuntu", "mint", "pop!_os", "debian", "zorin", "elementary", "kubuntu", "neon", "tuxedo"), "debian"),
                      (("nixos",), "nixos"), (("opensuse", "suse"), "suse"), (("gentoo",), "gentoo"),
                      (("freedesktop sdk",), "flatpak-runtime")]:
        if any(k in o for k in keys):
            return lab
    return "other"


def kernel_mm(k: str | None) -> float:
    m = re.match(r"(\d+)\.(\d+)", k or "")
    return float(f"{m.group(1)}.{int(m.group(2)):02d}") if m else math.nan


def proton_bucket(variant, major) -> str | None:
    """The table's Proton bucket for a report or a game's compat tool: "experimental", "ge<major>", or None
    for official Proton (the default rows) and anything else. Keep identical to suggest::proton_bucket."""
    if variant == "experimental":
        return "experimental"
    if variant == "ge" and major == major and major is not None:  # major == major: not NaN
        return f"ge{int(major)}"
    return None


def proton_major(resp: dict) -> float:
    for key in ("customProtonVersion", "protonVersion"):
        v = resp.get(key)
        if isinstance(v, str):
            m = re.search(r"(?:proton[-\s]?)?(\d+)(?:[.-]\d+)?", v.lower())
            if m and 3 <= int(m.group(1)) <= 20:
                return float(m.group(1))
    return math.nan


ENGINE_FAMILIES = [("unreal engine 5", "ue5"), ("unreal engine 4", "ue4"), ("unreal engine 3", "ue3"),
                   ("unreal engine", "unreal-other"), ("unity", "unity"), ("source 2", "source2"),
                   ("source", "source"), ("id tech", "idtech"), ("re engine", "re-engine"),
                   ("frostbite", "frostbite"), ("cryengine", "cryengine"), ("godot", "godot"),
                   ("gamemaker", "gamemaker"), ("rpg maker", "rpgmaker"), ("redengine", "redengine"),
                   ("creation engine", "creation"), ("gamebryo", "creation"), ("ren'py", "renpy"),
                   ("decima", "decima"), ("anvil", "anvil"), ("snowdrop", "snowdrop"), ("dunia", "dunia"),
                   ("clausewitz", "clausewitz"), ("iw engine", "iw"), ("fox engine", "fox"),
                   ("luminous", "luminous"), ("havok", "havok"), ("xna", "xna"), ("monogame", "xna"),
                   ("glacier", "glacier"), ("4a engine", "4a"), ("northlight", "northlight")]


def engine_family(engines: list[str]) -> str:
    for e in engines:
        el = e.lower()
        for key, lab in ENGINE_FAMILIES:
            if key in el:
                return lab
    return "other" if engines else "unknown"


def load_external(cache: Path):
    wd = json.loads((cache / "wikidata" / "steam_engine_year.json").read_text())
    ac = {}
    for g in json.loads((cache / "awacy" / "games.json").read_text()):
        sid = (g.get("storeIds") or {}).get("steam")
        if sid:
            ac[str(sid)] = g.get("status") or "unknown"
    return wd, ac


def label_text(resp: dict) -> str:
    lo = resp.get("launchOptions")
    return lo if isinstance(lo, str) else ""


def labels(resp: dict) -> dict:
    text = label_text(resp)
    out = {f: int(bool(RX[f].search(text))) for f in FLAGS}
    legacy = resp.get("launchFlagsUsed")
    if isinstance(legacy, dict):
        for k, f in LEGACY.items():
            if legacy.get(k) is True:
                out[f] = 1
    return out


def row(report: dict, wd: dict, ac: dict) -> dict | None:
    resp = report.get("responses") or {}
    if resp.get("verdict") != "yes":
        return None
    si = report.get("systemInfo") or {}
    app = str((((report.get("app") or {}).get("steam")) or {}).get("appId") or "")
    if not app.isdigit():
        return None
    gpu = si.get("gpu") or ""
    vendor = gpu_vendor(gpu)
    os_name = si.get("os") or ""
    ext = wd.get(app, {})
    r = {
        "ts": report.get("timestamp", 0),
        "app": app,
        "title": (report.get("app") or {}).get("title") or "",
        "vendor": vendor,
        "driver": driver_stack(vendor, si.get("gpuDriver") or ""),
        "series": gpu_series(gpu),
        "cpu": cpu_class(si.get("cpu") or ""),
        "comp": compositor(si.get("xWindowManager")),
        "distro": distro_family(os_name),
        "kernel": kernel_mm(si.get("kernel")),
        "deck": int("steamos" in os_name.lower()),
        "flatpak": int("freedesktop sdk" in os_name.lower()),
        "variant": resp.get("variant") or "unknown",
        "proton_major": proton_major(resp),
        "engine": engine_family(ext.get("engines") or []),
        "year": float(ext["year"]) if ext.get("year") else math.nan,
        "has_ac": int(app in ac),
        "ac_status": ac.get(app, "none"),
        "fixed": int(resp.get("triedOob") == "yes" and resp.get("verdictOob") == "no"),
        "lab": label_class(resp),
        "has_lo": int(bool(label_text(resp).strip()) or isinstance(resp.get("launchFlagsUsed"), dict)),
        "lo_text": label_text(resp)[:400],
    }
    r.update(labels(resp))
    return r
