//! Local facts the suggestion data cannot carry: what this machine and each
//! installed game are, encoded exactly as `ml/features.py` encodes ProtonDB
//! reports, so a cold-start rule or a placeholder means the same thing here as
//! it did in training.
//!
//! Every answer is optional. A fact that cannot be determined is `None`, never
//! a guess, because a wrong value can make a rule fire that should not.
//! Machine facts go through `SystemProbe` (tests fake it); game facts read the
//! game's install directory, which comes from the Steam root.

use std::collections::{BTreeMap, BTreeSet};
use std::fs::File;
use std::io::Read;
use std::path::{Path, PathBuf};

use crate::sysinfo::SystemProbe;

// ------------------------------------------------------------------ machine

/// `features.cpu_class`: hybrid P/E-core Intel and X3D Ryzens are the parts
/// that need CPU-topology fixes. Ported with its quirks (an `i5-1235U` reads
/// as gen 1, as it did in training).
pub fn cpu_class(model: &str) -> &'static str {
    for prefix in ["i3-", "i5-", "i7-", "i9-"] {
        for (at, _) in model.match_indices(prefix) {
            let digits: String = model[at + prefix.len()..]
                .chars()
                .take_while(char::is_ascii_digit)
                .take(5)
                .collect();
            if digits.len() >= 4 {
                let gen: u32 = if digits.len() == 5 {
                    digits[..2].parse().unwrap_or(0)
                } else {
                    digits[..1].parse().unwrap_or(0)
                };
                return if gen >= 12 {
                    "intel-hybrid"
                } else {
                    "intel-legacy"
                };
            }
        }
    }
    if model.contains("Core(TM) Ultra") || model.contains("Core Ultra") {
        "intel-hybrid"
    } else if model.contains("Custom APU") {
        "deck-apu"
    } else if model.contains("X3D") {
        "amd-x3d"
    } else if model.contains("Ryzen") || model.contains("Threadripper") {
        "amd-ryzen"
    } else if model.contains("AMD") {
        "amd-other"
    } else if model.contains("Intel") {
        "intel-other"
    } else {
        "other"
    }
}

/// The first `model name` in /proc/cpuinfo.
pub fn cpu_model(probe: &dyn SystemProbe) -> Option<String> {
    let text = probe.read_text("/proc/cpuinfo")?;
    text.lines()
        .find(|line| line.starts_with("model name"))
        .and_then(|line| line.split_once(':'))
        .map(|(_, value)| value.trim().to_string())
        .filter(|value| !value.is_empty())
}

/// Each remainder of `text` after `prefix`, leading whitespace dropped.
fn after<'a>(text: &'a str, prefix: &'a str) -> impl Iterator<Item = &'a str> + 'a {
    text.match_indices(prefix)
        .map(move |(at, _)| text[at + prefix.len()..].trim_start())
}

fn digits_then(rest: &str, first: &str, more: usize) -> bool {
    let Some(tail) = rest.strip_prefix(first) else {
        return false;
    };
    tail.len() >= more && tail.bytes().take(more).all(|b| b.is_ascii_digit())
}

/// `features.gpu_series`, in its list order: the first family that matches
/// wins. `None` for the generic names the Core uses when it only knows the
/// vendor, which training never saw.
pub fn gpu_series(name: &str) -> Option<&'static str> {
    if name.is_empty() || matches!(name, "NVIDIA GPU" | "AMD GPU" | "Intel GPU") {
        return None;
    }
    let g = name.to_lowercase();
    let rtx = |n: &str| after(&g, "rtx").any(|r| r.starts_with(n));
    let gtx = |n: &str| after(&g, "gtx").any(|r| r.starts_with(n));
    let rx = |first: &str, more: usize| after(&g, "rx").any(|r| digits_then(r, first, more));
    let rx_x0 = |first: char| {
        after(&g, "rx").any(|r| {
            let b = r.as_bytes();
            b.len() >= 3 && b[0] == first as u8 && b[1].is_ascii_digit() && b[2] == b'0'
        })
    };
    let word = |w: &str| g.split(|c: char| !c.is_alphanumeric()).any(|x| x == w);
    let radeon_igpu = after(&g, "radeon").any(|r| {
        let b = r.as_bytes();
        r.starts_with("graphics")
            || (b.len() >= 4 && b[..3].iter().all(u8::is_ascii_digit) && b[3] == b'm')
    });
    let series = if rtx("50") {
        "rtx50"
    } else if rtx("40") {
        "rtx40"
    } else if rtx("30") {
        "rtx30"
    } else if rtx("20") {
        "rtx20"
    } else if gtx("16") {
        "gtx16"
    } else if gtx("10") {
        "gtx10"
    } else if after(&g, "gtx").any(|r| digits_then(r, "9", 2)) {
        "gtx9"
    } else if rx("9", 3) {
        "rx9000"
    } else if rx("7", 3) {
        "rx7000"
    } else if rx("6", 3) {
        "rx6000"
    } else if rx("5", 3) {
        "rx5000"
    } else if g.contains("vega") || rx_x0('5') || rx_x0('4') {
        "polaris/vega"
    } else if word("arc") {
        "arc"
    } else if g.contains("van gogh") || g.contains("custom gpu 0405") {
        "deck-apu"
    } else if radeon_igpu || g.contains("uhd") || g.contains("iris") || g.contains("hd graphics") {
        "igpu"
    } else {
        "other"
    };
    Some(series)
}

const PCI_IDS: [&str; 2] = ["/usr/share/hwdata/pci.ids", "/usr/share/misc/pci.ids"];

/// The device name `pci.ids` gives `vendor:device` (hex, no `0x`), e.g.
/// `GB202 [GeForce RTX 5090]`.
fn pci_name(ids: &str, vendor: &str, device: &str) -> Option<String> {
    let mut in_vendor = false;
    for line in ids.lines() {
        if line.starts_with('#') || line.is_empty() {
            continue;
        }
        if !line.starts_with('\t') {
            if in_vendor {
                return None; // past the vendor's devices
            }
            in_vendor = line
                .get(..4)
                .is_some_and(|id| id.eq_ignore_ascii_case(vendor));
            continue;
        }
        if in_vendor && !line.starts_with("\t\t") {
            let entry = &line[1..];
            if entry
                .get(..4)
                .is_some_and(|id| id.eq_ignore_ascii_case(device))
            {
                return Some(entry[4..].trim().to_string());
            }
        }
    }
    None
}

/// The model name of the GPU from `vendor` ('nvidia' | 'amd' | 'intel'), from
/// its PCI ids and the system's `pci.ids` (what `lspci` prints). The Core's
/// profile only knows a generic name for AMD and Intel, and for NVIDIA when
/// `nvidia-smi` fails, which a GPU series needs more than.
pub fn gpu_pci_name(probe: &dyn SystemProbe, vendor: &str) -> Option<String> {
    let want = match vendor {
        "nvidia" => "10de",
        "amd" => "1002",
        "intel" => "8086",
        _ => return None,
    };
    const DRM: &str = "/sys/class/drm";
    let read_id = |card: &str, field: &str| {
        probe
            .read_text(&format!("{DRM}/{card}/device/{field}"))
            .map(|t| t.trim().trim_start_matches("0x").to_lowercase())
    };
    let device = probe
        .list_dir(DRM)
        .into_iter()
        .filter(|name| name.starts_with("card") && !name.contains('-'))
        .find(|card| read_id(card, "vendor").as_deref() == Some(want))
        .and_then(|card| read_id(&card, "device"))?;
    let ids = PCI_IDS.iter().find_map(|path| probe.read_text(path))?;
    pci_name(&ids, want, &device)
}

/// The display a game would run on: the connected output with the most
/// pixels, then the highest refresh, at its EDID preferred timing.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Display {
    pub width: u32,
    pub height: u32,
    pub refresh: u32,
}

/// One detailed timing descriptor: (width, height, refresh in mHz).
fn timing(d: &[u8]) -> Option<(u32, u32, u64)> {
    let clock = u64::from(u16::from_le_bytes([d[0], d[1]])) * 10_000;
    if clock == 0 {
        return None; // a display descriptor, not a timing
    }
    let width = u32::from(d[2]) | (u32::from(d[4] & 0xf0) << 4);
    let h_blank = u32::from(d[3]) | (u32::from(d[4] & 0x0f) << 8);
    let height = u32::from(d[5]) | (u32::from(d[7] & 0xf0) << 4);
    let v_blank = u32::from(d[6]) | (u32::from(d[7] & 0x0f) << 8);
    let total = u64::from(width + h_blank) * u64::from(height + v_blank);
    (width > 0 && height > 0 && total > 0).then(|| (width, height, clock * 1000 / total))
}

/// The panel's native mode: the resolution of the EDID's preferred (first)
/// timing, at the highest refresh any detailed timing offers for it, in the
/// base block or a CTA-861 extension. A 100 Hz monitor often prefers 60 Hz
/// and lists 100 Hz only in its extension.
pub fn edid_native_mode(edid: &[u8]) -> Option<Display> {
    const HEADER: [u8; 8] = [0x00, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0x00];
    if edid.len() < 128 || edid[..8] != HEADER {
        return None;
    }
    let mut timings: Vec<(u32, u32, u64)> = edid[54..126].chunks(18).filter_map(timing).collect();
    for block in edid[128..].chunks_exact(128) {
        let start = usize::from(block[2]);
        if block[0] == 0x02 && (4..127).contains(&start) {
            timings.extend(block[start..127].chunks_exact(18).filter_map(timing));
        }
    }
    let &(width, height, _) = timings.first()?;
    let best = timings
        .iter()
        .filter(|(w, h, _)| (*w, *h) == (width, height))
        .map(|(_, _, mhz)| *mhz)
        .max()?;
    let refresh = ((best + 500) / 1000) as u32;
    (refresh > 0).then_some(Display {
        width,
        height,
        refresh,
    })
}

pub fn display(probe: &dyn SystemProbe) -> Option<Display> {
    const DRM: &str = "/sys/class/drm";
    probe
        .list_dir(DRM)
        .into_iter()
        .filter(|name| name.starts_with("card") && name.contains('-'))
        .filter(|name| {
            probe
                .read_text(&format!("{DRM}/{name}/status"))
                .is_some_and(|s| s.trim() == "connected")
        })
        .filter_map(|name| edid_native_mode(&probe.read_bytes(&format!("{DRM}/{name}/edid"))?))
        .max_by_key(|d| (u64::from(d.width) * u64::from(d.height), d.refresh))
}

/// A kernel CPU list (`0-7,16-23`): digits, commas and dashes only.
fn cpu_list(text: &str) -> Option<String> {
    let list = text.trim();
    (!list.is_empty()
        && list
            .bytes()
            .all(|b| b.is_ascii_digit() || b == b',' || b == b'-'))
    .then(|| list.to_string())
}

/// The cores a game should be pinned to with `taskset`: the P-cores of a
/// hybrid Intel part, or the CCD with the larger L3 (the V-cache die of a
/// two-CCD X3D Ryzen). `None` when every core is alike.
pub fn preferred_cores(probe: &dyn SystemProbe) -> Option<String> {
    if let Some(list) = probe
        .read_text("/sys/devices/cpu_core/cpus")
        .and_then(|t| cpu_list(&t))
    {
        return Some(list);
    }
    const CPUS: &str = "/sys/devices/system/cpu";
    let mut groups: Vec<(u64, String)> = Vec::new();
    for name in probe.list_dir(CPUS) {
        let Some(n) = name.strip_prefix("cpu") else {
            continue;
        };
        if n.is_empty() || !n.bytes().all(|b| b.is_ascii_digit()) {
            continue;
        }
        let cache = format!("{CPUS}/{name}/cache/index3");
        let size = probe.read_text(&format!("{cache}/size")).and_then(|s| {
            let s = s.trim();
            let kib: u64 = s.trim_end_matches(['K', 'k']).parse().ok()?;
            Some(if s.ends_with(['K', 'k']) {
                kib
            } else {
                kib / 1024
            })
        });
        let shared = probe
            .read_text(&format!("{cache}/shared_cpu_list"))
            .and_then(|t| cpu_list(&t));
        if let (Some(size), Some(shared)) = (size, shared) {
            if !groups.iter().any(|(_, s)| s == &shared) {
                groups.push((size, shared));
            }
        }
    }
    let largest = groups.iter().map(|(size, _)| *size).max()?;
    let smallest = groups.iter().map(|(size, _)| *size).min()?;
    (largest > smallest)
        .then(|| groups.into_iter().find(|(size, _)| *size == largest))
        .flatten()
        .map(|(_, list)| list)
}

// ------------------------------------------------------------------ game

/// `features.proton_major` for a compat tool name: `proton_9` → 9,
/// `GE-Proton10-34` → 10, Steam's `proton_63` (6.3) → 6. `None` for
/// Experimental, Hotfix, or no forced tool.
pub fn proton_major(tool: Option<&str>) -> Option<f64> {
    let tool = tool?.to_lowercase();
    if !tool.contains("proton") {
        return None;
    }
    let digits: String = tool
        .chars()
        .skip_while(|c| !c.is_ascii_digit())
        .take_while(char::is_ascii_digit)
        .collect();
    let value: u32 = digits.parse().ok()?;
    let major = if (3..=20).contains(&value) {
        value
    } else if digits.len() >= 2 {
        digits[..1].parse().ok()?
    } else {
        return None;
    };
    (3..=20).contains(&major).then_some(f64::from(major))
}

/// One directory's entries as (lowercased name, path, is_dir).
fn entries(dir: &Path) -> Vec<(String, PathBuf, bool)> {
    let Ok(read) = std::fs::read_dir(dir) else {
        return Vec::new();
    };
    read.flatten()
        .map(|e| {
            let path = e.path();
            let is_dir = path.is_dir();
            (e.file_name().to_string_lossy().to_lowercase(), path, is_dir)
        })
        .collect()
}

/// `relative` under `dir`, matching each component case-insensitively, as
/// Windows games are written without regard to case.
fn find_ci(dir: &Path, relative: &str) -> Option<PathBuf> {
    let mut at = dir.to_path_buf();
    for part in relative.split('/') {
        let part = part.to_lowercase();
        at = entries(&at)
            .into_iter()
            .find(|(name, _, _)| *name == part)?
            .1;
    }
    Some(at)
}

/// True when `path` contains `needle`, reading at most `limit` bytes.
fn file_contains(path: &Path, needle: &[u8], limit: u64) -> bool {
    let Ok(file) = File::open(path) else {
        return false;
    };
    let mut reader = file.take(limit);
    let mut buf = vec![0u8; 1 << 20];
    let mut carry: Vec<u8> = Vec::new();
    loop {
        let Ok(n) = reader.read(&mut buf) else {
            return false;
        };
        if n == 0 {
            return false;
        }
        carry.extend_from_slice(&buf[..n]);
        if carry.windows(needle.len()).any(|w| w == needle) {
            return true;
        }
        let keep = needle.len().saturating_sub(1).min(carry.len());
        carry.drain(..carry.len() - keep);
    }
}

/// The engine of an Unreal game whose major version was not determined.
pub const UNREAL_UNKNOWN: &str = "unreal";

/// UE4 or UE5, from the build string in the game's `*-Shipping.exe`.
fn unreal_version(root: &Path) -> Option<&'static str> {
    const LIMIT: u64 = 512 << 20;
    for (_, project, is_dir) in entries(root) {
        if !is_dir {
            continue;
        }
        let Some(win64) = find_ci(&project, "binaries/win64") else {
            continue;
        };
        for (name, exe, _) in entries(&win64) {
            if !(name.ends_with("-shipping.exe")) {
                continue;
            }
            if file_contains(&exe, b"++UE5+Release-", LIMIT) {
                return Some("ue5");
            }
            if file_contains(&exe, b"++UE4+Release-", LIMIT) {
                return Some("ue4");
            }
        }
    }
    None
}

/// The engine family, labelled as `features.ENGINE_FAMILIES` labels it, from
/// marker files any build of that engine ships. Unreal 4 and 5 are told apart
/// by scanning the game's executable, so only when `deep` is set.
pub fn engine(root: &Path, deep: bool) -> Option<&'static str> {
    let top = entries(root);
    let has = |rel: &str| find_ci(root, rel).is_some();
    let top_file = |pred: &dyn Fn(&str) -> bool| top.iter().any(|(n, _, d)| !d && pred(n));

    if has("game/bin/win64/engine2.dll") {
        return Some("source2");
    }
    if [
        "bin/engine.dll",
        "bin/win64/engine.dll",
        "bin/x64/engine.dll",
        "bin/engine.so",
    ]
    .iter()
    .any(|rel| has(rel))
    {
        return Some("source");
    }
    let unity_data = top.iter().any(|(n, p, d)| {
        *d && n.ends_with("_data")
            && ["globalgamemanagers", "maindata", "data.unity3d"]
                .iter()
                .any(|f| find_ci(p, f).is_some())
    });
    if top_file(&|n| n == "unityplayer.dll") || unity_data {
        return Some("unity");
    }
    let shipping = top.iter().any(|(_, p, d)| {
        *d && find_ci(p, "binaries/win64").is_some_and(|w| {
            entries(&w)
                .iter()
                .any(|(n, _, _)| n.ends_with("-shipping.exe"))
        })
    });
    if has("engine/binaries") || shipping {
        // "unreal" = an Unreal game of unknown version. Shown, but never
        // given to a rule, which may test ue4 against ue5.
        let version = if deep { unreal_version(root) } else { None };
        return Some(version.unwrap_or(UNREAL_UNKNOWN));
    }
    let cooked = top.iter().any(|(_, p, d)| {
        *d && entries(p)
            .iter()
            .any(|(n, _, d)| *d && n.starts_with("cookedpc"))
    });
    if cooked {
        return Some("ue3");
    }
    if top_file(&|n| n == "re_chunk_000.pak") {
        return Some("re-engine");
    }
    if (has("r6") && has("archive/pc")) || (has("content/content0") && has("bin/x64")) {
        return Some("redengine");
    }
    if find_ci(root, "data")
        .is_some_and(|d| entries(&d).iter().any(|(n, _, _)| n.ends_with(".esm")))
    {
        return Some("creation");
    }
    if find_ci(root, "base").is_some_and(|d| {
        entries(&d)
            .iter()
            .any(|(n, _, _)| n.ends_with(".resources"))
    }) {
        return Some("idtech");
    }
    if has("bin64/crysystem.dll") || has("bin/win_x64/crysystem.dll") {
        return Some("cryengine");
    }
    let exe_stems: Vec<&str> = top
        .iter()
        .filter_map(|(n, _, d)| (!d).then(|| n.strip_suffix(".exe")).flatten())
        .collect();
    // A Godot export: a .pck beside the .exe, or embedded in it, which leaves
    // the `<name>.console.exe` wrapper or a GDExtension `libgodot*` library.
    let godot_file = |n: &str| {
        n.strip_suffix(".pck")
            .or_else(|| n.strip_suffix(".console.exe"))
            .is_some_and(|s| exe_stems.contains(&s))
            || (n.starts_with("libgodot") && n.ends_with(".dll"))
    };
    if top.iter().any(|(n, _, d)| !d && godot_file(n)) {
        return Some("godot");
    }
    if top_file(&|n| n == "data.win") {
        return Some("gamemaker");
    }
    if has("www/js/rpg_core.js")
        || has("js/rmmz_core.js")
        || top_file(&|n| n.starts_with("rgss") && n.ends_with(".dll"))
    {
        return Some("rpgmaker");
    }
    if has("renpy") {
        return Some("renpy");
    }
    if top_file(&|n| {
        matches!(
            n,
            "microsoft.xna.framework.dll" | "monogame.framework.dll" | "fna.dll"
        )
    }) {
        return Some("xna");
    }
    None
}

/// The anti-cheat a game ships, if its files show one. Absence proves
/// nothing (some anti-cheats install elsewhere), so callers treat `None` as
/// unknown, not as "no anti-cheat".
pub fn anti_cheat(root: &Path) -> Option<&'static str> {
    let mut dirs = vec![root.to_path_buf()];
    dirs.extend(
        entries(root)
            .into_iter()
            .filter(|(_, _, d)| *d)
            .map(|(_, p, _)| p),
    );
    for dir in dirs {
        for (name, _, _) in entries(&dir) {
            let found = match name.as_str() {
                "easyanticheat"
                | "easyanticheat_eos_setup.exe"
                | "easyanticheat_setup.exe"
                | "start_protected_game.exe" => "EasyAntiCheat",
                "battleye" | "beservice.exe" | "beservice_x64.exe" => "BattlEye",
                "gameguard" | "npgamemon.des" => "nProtect GameGuard",
                "xigncode" | "x3.xem" => "XIGNCODE3",
                _ => continue,
            };
            return Some(found);
        }
    }
    None
}

// ------------------------------------------------------------------ Proton

/// What a Proton build turns on by itself, from `default_compat_config()` in
/// its `proton` script: options for every game, and options per appid. Also
/// the options it turns on unless another is set (`forcelgadd` unless
/// `noforcelgadd`).
#[derive(Debug, Clone, Default, PartialEq)]
pub struct ProtonDefaults {
    pub all: BTreeSet<String>,
    pub by_app: BTreeMap<String, BTreeSet<String>>,
    /// (option, unless this option is set)
    pub unless: Vec<(String, String)>,
}

impl ProtonDefaults {
    /// The options this Proton applies to `appid`, given the options Steam
    /// passes it for the game (`appinfo.vdf`).
    pub fn for_app(&self, appid: &str, from_steam: &BTreeSet<String>) -> BTreeSet<String> {
        let mut out = self.all.clone();
        if let Some(extra) = self.by_app.get(appid) {
            out.extend(extra.iter().cloned());
        }
        out.extend(from_steam.iter().cloned());
        for (option, unless) in &self.unless {
            if !out.contains(unless) {
                out.insert(option.clone());
            }
        }
        out
    }
}

/// The option in a quoted Python string literal that makes up all of `text`.
fn option_literal(text: &str) -> Option<&str> {
    let inner = text.strip_prefix('"')?.strip_suffix('"')?;
    (!inner.is_empty()
        && inner
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'_'))
    .then_some(inner)
}

/// `if "X" not in self.compat_config:` directly followed by
/// `self.compat_config.add("Y")`, anywhere in the script.
fn default_unless(script: &str) -> Vec<(String, String)> {
    let lines: Vec<&str> = script.lines().collect();
    let mut out = Vec::new();
    for pair in lines.windows(2) {
        let cond = pair[0].trim();
        let Some(unless) = cond
            .strip_prefix("if ")
            .and_then(|c| c.strip_suffix(" not in self.compat_config:"))
            .and_then(option_literal)
        else {
            continue;
        };
        let Some(option) = pair[1]
            .trim()
            .strip_prefix("self.compat_config.add(")
            .and_then(|a| a.strip_suffix(')'))
            .and_then(option_literal)
        else {
            continue;
        };
        if indent(pair[1]) > indent(pair[0]) {
            out.push((option.to_string(), unless.to_string()));
        }
    }
    out
}

fn indent(line: &str) -> usize {
    line.len() - line.trim_start().len()
}

/// The option in a `ret.add("option")` statement.
fn added(statement: &str) -> Option<String> {
    let rest = statement.trim().strip_prefix("ret.add(\"")?;
    let (option, tail) = rest.split_once('"')?;
    (tail.trim_end() == ")"
        && !option.is_empty()
        && option
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'_'))
    .then(|| option.to_string())
}

/// Every `"digits"` string in `text`, ignoring a `#` comment.
fn quoted_ids(text: &str, into: &mut Vec<String>) {
    let code = text.split('#').next().unwrap_or("");
    let mut parts = code.split('"');
    parts.next();
    while let (Some(inside), _) = (parts.next(), parts.next()) {
        if !inside.is_empty() && inside.bytes().all(|b| b.is_ascii_digit()) {
            into.push(inside.to_string());
        }
    }
}

/// Read `default_compat_config()` from a `proton` script's text. Only what is
/// certain counts: an add at the function's own level applies to every game,
/// an add directly under `if appid in [...]:` to the listed games. An add that
/// sits under any further condition (a driver check, say) is left out.
pub fn proton_defaults(script: &str) -> ProtonDefaults {
    let mut out = ProtonDefaults {
        unless: default_unless(script),
        ..ProtonDefaults::default()
    };
    let mut lines = script
        .lines()
        .skip_while(|l| !l.starts_with("def default_compat_config("))
        .skip(1)
        .take_while(|l| {
            l.trim().is_empty() || l.starts_with(' ') || l.starts_with('\t') || l.starts_with('#')
        })
        .filter(|l| !l.trim().is_empty() && !l.trim_start().starts_with('#'))
        .peekable();
    let Some(base) = lines.peek().map(|l| indent(l)) else {
        return out;
    };
    while let Some(line) = lines.next() {
        let level = indent(line);
        let code = line.trim();
        if level == base {
            if let Some(option) = added(code) {
                out.all.insert(option);
                continue;
            }
        }
        let Some(rest) = code.strip_prefix("if appid in [") else {
            continue;
        };
        let mut ids = Vec::new();
        quoted_ids(rest, &mut ids);
        let mut closed = rest.contains("]:");
        while !closed {
            let Some(next) = lines.next() else {
                return out;
            };
            quoted_ids(next, &mut ids);
            closed = next.split('#').next().unwrap_or("").contains("]:");
        }
        while let Some(next) = lines.peek() {
            if indent(next) != level + 4 {
                break;
            }
            let Some(option) = added(next.trim()) else {
                break; // another statement opens a condition the Core cannot evaluate
            };
            lines.next();
            for id in &ids {
                out.by_app
                    .entry(id.clone())
                    .or_default()
                    .insert(option.clone());
            }
        }
    }
    out
}

/// Every `PROTON_*` name a Proton build mentions anywhere it could read one:
/// its scripts, `protonfixes`, and its Linux and Windows binaries (ASCII or
/// UTF-16). A setting whose name is not among them does nothing in that build.
/// Skips `files/share` (fonts, Gecko, Mono, the template prefix), sample
/// settings and bytecode caches. `None` when the folder cannot be read in full.
pub fn proton_names(tool_dir: &Path) -> Option<BTreeSet<String>> {
    const BUDGET: u64 = 4 << 30;
    let mut budget = BUDGET;
    let mut names = BTreeSet::new();
    let mut queue = vec![(tool_dir.to_path_buf(), 0)];
    let share = tool_dir.join("files").join("share");
    let mut read_any = false;
    while let Some((dir, depth)) = queue.pop() {
        let read = std::fs::read_dir(&dir).ok()?;
        for entry in read.flatten() {
            let path = entry.path();
            let Ok(meta) = std::fs::symlink_metadata(&path) else {
                continue;
            };
            let name = entry.file_name().to_string_lossy().into_owned();
            if meta.is_dir() {
                if path != share && name != "__pycache__" && depth < 8 {
                    queue.push((path, depth + 1));
                }
            } else if meta.is_file() && !name.ends_with(".sample.py") && !name.ends_with(".pyc") {
                budget = budget.checked_sub(meta.len())?;
                if !scan_names(&path, &mut names) {
                    return None;
                }
                read_any |= name == "proton";
            }
        }
    }
    read_any.then_some(names)
}

/// Add each `PROTON_[A-Z0-9_]+` name in the file (ASCII or UTF-16LE) to
/// `names`. False when the file cannot be read.
fn scan_names(path: &Path, names: &mut BTreeSet<String>) -> bool {
    const PREFIX: &[u8] = b"PROTON_";
    const LONGEST: usize = 96; // a name, in UTF-16
    let name_byte = |b: u8| b.is_ascii_uppercase() || b.is_ascii_digit() || b == b'_';
    let Ok(mut file) = File::open(path) else {
        return false;
    };
    let wide: Vec<u8> = utf16(PREFIX);
    let mut buf = vec![0u8; 1 << 20];
    let mut data: Vec<u8> = Vec::new();
    loop {
        let n = match file.read(&mut buf) {
            Ok(n) => n,
            Err(_) => return false,
        };
        let eof = n == 0;
        data.extend_from_slice(&buf[..n]);
        // a name that starts here ends inside `data`, or the file ends first
        let limit = if eof {
            data.len()
        } else {
            data.len().saturating_sub(2 * LONGEST)
        };
        let mut at = 0;
        while let Some(found) = data[at..limit].iter().position(|b| *b == b'P') {
            let p = at + found;
            at = p + 1;
            let rest = &data[p..];
            let (step, start) = if rest.starts_with(PREFIX) {
                (1, PREFIX.len())
            } else if rest.starts_with(&wide) {
                (2, wide.len())
            } else {
                continue;
            };
            let mut end = start;
            while end + step <= rest.len()
                && name_byte(rest[end])
                && (step == 1 || rest[end + 1] == 0)
                && (end - start) / step < LONGEST / 2
            {
                end += step;
            }
            if end > start {
                let name: Vec<u8> = rest[..end].iter().step_by(step).copied().collect();
                names.insert(String::from_utf8_lossy(&name).into_owned());
            }
        }
        if eof {
            return true;
        }
        data.drain(..limit);
    }
}

// ------------------------------------------------------------------ graphics API

/// Folders of installers and middleware whose binaries say nothing about the
/// game's own renderer.
const NOT_THE_GAME: [&str; 12] = [
    "_commonredist",
    "commonredist",
    "redist",
    "redistributables",
    "directx",
    "vcredist",
    "easyanticheat",
    "battleye",
    "__installer",
    "installers",
    "prerequisites",
    "prereqs",
];

/// DLLs that are a graphics API, a proxy of one (ReShade, DXVK) or a shader
/// compiler, rather than a user of one: they name Direct3D DLLs whatever the
/// game renders with.
fn api_dll(name: &str) -> bool {
    let Some(stem) = name.strip_suffix(".dll") else {
        return false;
    };
    let digits = |s: &str| !s.is_empty() && s.bytes().all(|b| b.is_ascii_digit());
    if let Some(rest) = stem.strip_prefix("d3d") {
        let core = rest
            .strip_suffix("core")
            .or_else(|| rest.strip_suffix("_1"))
            .unwrap_or(rest);
        return digits(core)
            || rest.strip_prefix("compiler_").is_some_and(digits)
            || rest.starts_with('x');
    }
    matches!(
        stem,
        "dxgi" | "dxil" | "dxcompiler" | "ddraw" | "vulkan-1" | "opengl32" | "dinput8"
    )
}

fn utf16(text: &[u8]) -> Vec<u8> {
    text.iter().flat_map(|b| [*b, 0]).collect()
}

/// Which Direct3D versions the game's own binaries load (`d3d11`, `d3d12`),
/// from the DLL names in its executables and libraries, ASCII or UTF-16, and
/// the D3D12 Agility SDK folder. `None` when the folder has no Windows
/// binaries, or when the binaries are too big to read in full (about a
/// gigabyte) and an API is still unaccounted for: a guess here would hide a
/// valid suggestion.
pub fn graphics_apis(root: &Path) -> Option<BTreeSet<&'static str>> {
    const BUDGET: u64 = 1 << 30;
    let apis: [&'static str; 2] = ["d3d11", "d3d12"];
    let needles: Vec<Vec<u8>> = apis
        .iter()
        .flat_map(|api| {
            let ascii = format!("{api}.dll").into_bytes();
            [utf16(&ascii), ascii]
        })
        .collect();
    let mut binaries: Vec<(u64, PathBuf)> = Vec::new();
    let mut found = BTreeSet::new();
    let mut queue = vec![(root.to_path_buf(), 0)];
    while let Some((dir, depth)) = queue.pop() {
        for (name, path, is_dir) in entries(&dir) {
            if is_dir {
                if name == "d3d12" && find_ci(&path, "d3d12core.dll").is_some() {
                    found.insert("d3d12"); // the D3D12 Agility SDK ships only with D3D12 games
                }
                if depth < 4 && !NOT_THE_GAME.contains(&name.as_str()) {
                    queue.push((path, depth + 1));
                }
            } else if name.ends_with(".exe") || (name.ends_with(".dll") && !api_dll(&name)) {
                binaries.push((path.metadata().map(|m| m.len()).unwrap_or(0), path));
            }
        }
    }
    if binaries.is_empty() {
        return None;
    }
    // biggest first: the game's main executable or engine library
    binaries.sort_by_key(|(size, _)| std::cmp::Reverse(*size));
    let mut budget = BUDGET;
    for (size, path) in binaries {
        if found.len() == apis.len() {
            break;
        }
        if size > budget {
            return None;
        }
        budget -= size;
        let hits = file_contains_any(&path, &needles);
        for (i, api) in apis.iter().enumerate() {
            if hits[2 * i] || hits[2 * i + 1] {
                found.insert(*api);
            }
        }
    }
    Some(found)
}

/// Which of `needles` occur in the file, with ASCII case folded (`D3D12.dll`
/// and `d3d12.dll`), in one pass.
fn file_contains_any(path: &Path, needles: &[Vec<u8>]) -> Vec<bool> {
    let mut hits = vec![false; needles.len()];
    let Ok(mut file) = File::open(path) else {
        return hits;
    };
    let longest = needles.iter().map(Vec::len).max().unwrap_or(0);
    let mut buf = vec![0u8; 1 << 20];
    let mut window: Vec<u8> = Vec::new();
    loop {
        let n = match file.read(&mut buf) {
            Ok(0) | Err(_) => return hits,
            Ok(n) => n,
        };
        window.extend(buf[..n].iter().map(u8::to_ascii_lowercase));
        for (hit, needle) in hits.iter_mut().zip(needles) {
            *hit = *hit || window.windows(needle.len()).any(|w| w == needle.as_slice());
        }
        if hits.iter().all(|h| *h) {
            return hits;
        }
        let keep = longest.saturating_sub(1).min(window.len());
        window.drain(..window.len() - keep);
    }
}

/// What `suggest` knows about one installed game.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct GameFacts {
    pub engine: Option<&'static str>,
    pub anti_cheat: Option<&'static str>,
    pub proton_major: Option<f64>,
    /// Direct3D versions the game's binaries load; `None` when not read.
    pub apis: Option<BTreeSet<&'static str>>,
    /// Options the game's Proton applies to it by itself, or that Steam passes
    /// it; `None` when neither the Proton build nor `appinfo.vdf` could be read.
    pub proton_applies: Option<BTreeSet<String>>,
    /// Environment words Steam sets for the game itself (`appinfo.vdf`).
    pub steam_env: BTreeSet<String>,
    /// Every `PROTON_*` name the game's Proton build mentions; `None` when not
    /// read in full.
    pub proton_names: Option<BTreeSet<String>>,
}

pub fn game_facts(installdir: &Path, tool: Option<&str>, deep: bool) -> GameFacts {
    GameFacts {
        engine: engine(installdir, deep),
        anti_cheat: anti_cheat(installdir),
        proton_major: proton_major(tool),
        apis: None,
        proton_applies: None,
        steam_env: BTreeSet::new(),
        proton_names: None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cpu_classes_match_the_training_encoding() {
        for (model, class) in [
            ("12th Gen Intel(R) Core(TM) i7-12700K", "intel-hybrid"),
            ("Intel(R) Core(TM) i7-8700K CPU @ 3.70GHz", "intel-legacy"),
            ("12th Gen Intel(R) Core(TM) i5-1235U", "intel-legacy"), // ported quirk
            ("Intel(R) Core(TM) Ultra 7 155H", "intel-hybrid"),
            ("AMD Custom APU 0405", "deck-apu"),
            ("AMD Ryzen 7 5800X3D 8-Core Processor", "amd-x3d"),
            ("AMD Ryzen 9 7950X 16-Core Processor", "amd-ryzen"),
            ("AMD Athlon 3000G", "amd-other"),
            ("Intel(R) Pentium(R) Gold G6400", "intel-other"),
            ("Apple M2", "other"),
        ] {
            assert_eq!(cpu_class(model), class, "{model}");
        }
    }

    #[test]
    fn gpu_series_match_the_training_encoding() {
        for (name, series) in [
            ("NVIDIA GeForce RTX 3080", Some("rtx30")),
            ("NVIDIA GeForce RTX 5090", Some("rtx50")),
            ("NVIDIA GeForce GTX 1660 SUPER", Some("gtx16")),
            ("NVIDIA GeForce GTX 970", Some("gtx9")),
            ("AMD Radeon RX 7900 XTX", Some("rx7000")),
            ("AMD Radeon RX 580", Some("polaris/vega")),
            ("Intel(R) Arc(TM) A770 Graphics", Some("arc")),
            ("AMD Radeon 780M", Some("igpu")),
            ("Intel(R) UHD Graphics 620", Some("igpu")),
            ("NVIDIA Quadro P2000", Some("other")),
            ("NVIDIA GPU", None),
            ("AMD GPU", None),
            ("", None),
        ] {
            assert_eq!(gpu_series(name), series, "{name}");
        }
    }

    #[test]
    fn proton_major_reads_steam_and_ge_tool_names() {
        assert_eq!(proton_major(Some("proton_9")), Some(9.0));
        assert_eq!(proton_major(Some("GE-Proton10-34")), Some(10.0));
        assert_eq!(proton_major(Some("proton_63")), Some(6.0));
        assert_eq!(proton_major(Some("proton_513")), Some(5.0));
        assert_eq!(proton_major(Some("proton_experimental")), None);
        assert_eq!(proton_major(Some("steamlinuxruntime_sniper")), None);
        assert_eq!(proton_major(None), None);
    }

    /// A 128-byte EDID whose first descriptor is the given timing.
    fn edid(clock_10khz: u16, w: u32, hb: u32, h: u32, vb: u32) -> Vec<u8> {
        let mut e = vec![0u8; 128];
        e[..8].copy_from_slice(&[0x00, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0x00]);
        let d = &mut e[54..72];
        d[..2].copy_from_slice(&clock_10khz.to_le_bytes());
        d[2] = (w & 0xff) as u8;
        d[3] = (hb & 0xff) as u8;
        d[4] = (((w >> 8) as u8) << 4) | ((hb >> 8) as u8);
        d[5] = (h & 0xff) as u8;
        d[6] = (vb & 0xff) as u8;
        d[7] = (((h >> 8) as u8) << 4) | ((vb >> 8) as u8);
        e
    }

    #[test]
    fn gpu_names_come_from_pci_ids_when_the_profile_has_none() {
        let ids = "# comment\n10de  NVIDIA Corporation\n\t2b85  GB202 [GeForce RTX 5090]\n\t\t10de 0001  Subsystem\n\
                   1002  Advanced Micro Devices, Inc. [AMD/ATI]\n\t163f  VanGogh [AMD Custom GPU 0405]\n\
                   \t744c  Navi 31 [Radeon RX 7900 XT/7900 XTX/7900 GRE/7900M]\n8086  Intel Corporation\n";
        let sys = |vendor: &str, device: &str| Sys {
            text: vec![
                (
                    s("/sys/class/drm/card1/device/vendor"),
                    format!("0x{vendor}\n"),
                ),
                (
                    s("/sys/class/drm/card1/device/device"),
                    format!("0x{device}\n"),
                ),
                (s("/usr/share/misc/pci.ids"), s(ids)),
            ],
            bytes: vec![],
            dirs: vec![(
                s("/sys/class/drm"),
                vec![s("card1"), s("card1-DP-1"), s("version")],
            )],
        };
        let name = gpu_pci_name(&sys("10de", "2b85"), "nvidia").unwrap();
        assert_eq!(name, "GB202 [GeForce RTX 5090]");
        assert_eq!(gpu_series(&name), Some("rtx50"));
        let name = gpu_pci_name(&sys("1002", "744c"), "amd").unwrap();
        assert_eq!(gpu_series(&name), Some("rx7000"));
        let name = gpu_pci_name(&sys("1002", "163f"), "amd").unwrap();
        assert_eq!(gpu_series(&name), Some("deck-apu"));
        assert_eq!(
            gpu_pci_name(&sys("1002", "744c"), "nvidia"),
            None,
            "wrong vendor"
        );
        assert_eq!(
            gpu_pci_name(&sys("10de", "ffff"), "nvidia"),
            None,
            "unknown device"
        );
    }

    const PROTON: &str = r#"
import os

def default_compat_config():
    ret = set()
    if "SteamAppId" in os.environ:
        appid = os.environ["SteamAppId"]
        if appid in [
                #a comment with "quotes"
                "1331440", #FUSER
                "2620730", #DEVIATOR
                ]:
            ret.add("nomfdxgiman")

        if appid in ["100", "200"]:
            ret.add("nofsync")
            ret.add("noesync")

        if appid in [
                "300",
                ]:
            try:
                with open('/proc/modules') as f:
                    ret.add("disablenvapi")
            except OSError:
                ret.add("disablenvapi")

        if appid in [
                "1252330" #Deathloop
                ]:
            ret.add("hideapu")

    #options to also be enabled for prerequisite setup steps
    ret.add("gamedrive")

    if "STEAM_COMPAT_APP_ID" in os.environ:
        appid = os.environ["STEAM_COMPAT_APP_ID"]
        if appid in [
                "400",
                ]:
            ret.add("noxalia")

    return ret

def other():
    ret.add("nothing")

class Session:
    def init(self):
        #turn forcelgadd on by default unless it is disabled in compat config
        if "noforcelgadd" not in self.compat_config:
            self.compat_config.add("forcelgadd")
        if "x" not in self.compat_config:
            pass
"#;

    #[test]
    fn proton_defaults_keep_only_what_is_certain() {
        let d = proton_defaults(PROTON);
        assert_eq!(d.all, BTreeSet::from(["gamedrive".to_string()]));
        let set = |items: &[&str]| items.iter().map(|s| s.to_string()).collect::<BTreeSet<_>>();
        let none = BTreeSet::new();
        let lgadd = |items: &[&str]| {
            let mut s = set(items);
            s.insert("forcelgadd".to_string());
            s
        };
        assert_eq!(
            d.for_app("100", &none),
            lgadd(&["gamedrive", "noesync", "nofsync"])
        );
        assert_eq!(
            d.for_app("1331440", &none),
            lgadd(&["gamedrive", "nomfdxgiman"])
        );
        assert_eq!(
            d.for_app("1252330", &none),
            lgadd(&["gamedrive", "hideapu"])
        );
        assert_eq!(d.for_app("400", &none), lgadd(&["gamedrive", "noxalia"]));
        // a driver check decides this one at run time
        assert_eq!(d.for_app("300", &none), lgadd(&["gamedrive"]));
        assert!(!d.for_app("999", &none).contains("nothing"));
        // Steam's own options join in, and switch the default off
        assert_eq!(
            d.for_app("999", &set(&["noforcelgadd", "oldglstr"])),
            set(&["gamedrive", "noforcelgadd", "oldglstr"])
        );
        assert_eq!(
            proton_defaults("#!/usr/bin/env python3\n"),
            ProtonDefaults::default()
        );
    }

    #[test]
    fn proton_names_cover_scripts_and_binaries_in_both_encodings() {
        let tmp = tempfile::tempdir().unwrap();
        assert_eq!(proton_names(tmp.path()), None, "no proton script");
        let write = |rel: &str, bytes: &[u8]| {
            let path = tmp.path().join(rel);
            std::fs::create_dir_all(path.parent().unwrap()).unwrap();
            std::fs::write(path, bytes).unwrap();
        };
        write(
            "proton",
            b"self.check_environment(\"PROTON_NO_FSYNC\", \"nofsync\")\nPROTON_ (bare)",
        );
        write("user_settings.sample.py", b"PROTON_SAMPLE_ONLY=1");
        write("files/share/fonts/x.ttf", b"PROTON_IN_SHARE");
        let wide: Vec<u8> = "xxPROTON_WIDE_ONE\0".bytes().flat_map(|b| [b, 0]).collect();
        write("files/lib/wine/x86_64-windows/kernelbase.dll", &wide);
        // a name straddling the 1 MiB read boundary
        let mut big = vec![b'.'; (1 << 20) - 4];
        big.extend(b"PROTON_ACROSS_THE_EDGE ");
        write("files/lib/wine/x86_64-unix/ntdll.so", &big);
        write(
            "protonfixes/util.py",
            b"os.environ['PROTON_ENABLE_WAYLAND']",
        );
        let names = proton_names(tmp.path()).unwrap();
        let want: BTreeSet<String> = [
            "PROTON_NO_FSYNC",
            "PROTON_WIDE_ONE",
            "PROTON_ACROSS_THE_EDGE",
            "PROTON_ENABLE_WAYLAND",
        ]
        .iter()
        .map(|s| s.to_string())
        .collect();
        assert_eq!(names, want);
    }

    #[test]
    fn graphics_api_dlls_are_not_read_as_game_code() {
        for name in [
            "d3d9.dll",
            "d3d10_1.dll",
            "d3d11.dll",
            "d3d12.dll",
            "d3d12core.dll",
            "d3dcompiler_47.dll",
            "d3dx9_43.dll",
            "dxgi.dll",
            "vulkan-1.dll",
            "opengl32.dll",
            "dinput8.dll",
        ] {
            assert!(api_dll(name), "{name}");
        }
        for name in [
            "d3d12renderer.dll",
            "renderer_d3d12.dll",
            "unityplayer.dll",
            "game.exe",
            "d3d12",
        ] {
            assert!(!api_dll(name), "{name}");
        }
    }

    #[test]
    fn graphics_apis_come_from_the_games_binaries() {
        let tmp = tempfile::tempdir().unwrap();
        assert_eq!(graphics_apis(tmp.path()), None, "nothing to read");
        let write = |rel: &str, bytes: &[u8]| {
            let path = tmp.path().join(rel);
            std::fs::create_dir_all(path.parent().unwrap()).unwrap();
            std::fs::write(path, bytes).unwrap();
        };
        write("Game.exe", b"MZ ... KERNEL32.dll D3D11.dll ...");
        write("_CommonRedist/DirectX/dxsetup.exe", b"d3d12.dll"); // an installer, not the game
        write("d3d12.dll", b"a proxy, not a user");
        write("d3dcompiler_47.dll", b"d3d12.dll");
        write("D3DX9_43.dll", b"d3d12.dll");
        assert_eq!(graphics_apis(tmp.path()), Some(BTreeSet::from(["d3d11"])));

        let utf16: Vec<u8> = "LoadLibraryW d3d12.dll"
            .bytes()
            .flat_map(|b| [b, 0])
            .collect();
        write("Engine/Binaries/Win64/Game-Win64-Shipping.exe", &utf16);
        assert_eq!(
            graphics_apis(tmp.path()),
            Some(BTreeSet::from(["d3d11", "d3d12"]))
        );

        let tmp2 = tempfile::tempdir().unwrap();
        std::fs::write(tmp2.path().join("Old.exe"), b"MZ opengl32.dll").unwrap();
        assert_eq!(graphics_apis(tmp2.path()), Some(BTreeSet::new()), "neither");
        std::fs::create_dir_all(tmp2.path().join("D3D12")).unwrap();
        std::fs::write(tmp2.path().join("D3D12/D3D12Core.dll"), b"x").unwrap();
        assert_eq!(graphics_apis(tmp2.path()), Some(BTreeSet::from(["d3d12"])));
    }

    #[test]
    fn a_higher_refresh_in_the_cta_extension_wins() {
        // 3440x1440: preferred at 60 Hz in the base block, 100 Hz in the CTA block
        let mut e = edid(31279, 3440, 80, 1440, 41); // 60 Hz over a 3520x1481 total
        e[126] = 1; // one extension block
        let mut cta = vec![0u8; 128];
        cta[0] = 0x02;
        cta[1] = 0x03;
        cta[2] = 4; // DTDs start right after the header
        let hundred = edid(52131, 3440, 80, 1440, 41); // 100 Hz
        cta[4..22].copy_from_slice(&hundred[54..72]);
        let other = edid(14850, 1920, 280, 1080, 45); // another resolution, ignored
        cta[22..40].copy_from_slice(&other[54..72]);
        e.extend(cta);
        assert_eq!(
            edid_native_mode(&e),
            Some(Display {
                width: 3440,
                height: 1440,
                refresh: 100
            })
        );
    }

    #[test]
    fn edid_gives_the_preferred_mode() {
        // 2560x1440@144 (580.08 MHz over a 2720x1481 total)
        let d = edid_native_mode(&edid(58008, 2560, 160, 1440, 41)).unwrap();
        assert_eq!(
            d,
            Display {
                width: 2560,
                height: 1440,
                refresh: 144
            }
        );
        // 1920x1080@60 (148.5 MHz, 2200x1125 total)
        let d = edid_native_mode(&edid(14850, 1920, 280, 1080, 45)).unwrap();
        assert_eq!(
            d,
            Display {
                width: 1920,
                height: 1080,
                refresh: 60
            }
        );
        assert_eq!(edid_native_mode(&[0u8; 128]), None);
        assert_eq!(edid_native_mode(&edid(0, 1920, 280, 1080, 45)), None);
    }

    struct Sys {
        text: Vec<(String, String)>,
        bytes: Vec<(String, Vec<u8>)>,
        dirs: Vec<(String, Vec<String>)>,
    }

    impl SystemProbe for Sys {
        fn env(&self, _: &str) -> Option<String> {
            None
        }
        fn read_text(&self, path: &str) -> Option<String> {
            self.text
                .iter()
                .find(|(p, _)| p == path)
                .map(|(_, t)| t.clone())
        }
        fn which(&self, _: &str) -> Option<PathBuf> {
            None
        }
        fn path_exists(&self, _: &Path) -> bool {
            false
        }
        fn run(&self, _: &[String], _: std::time::Duration) -> Option<String> {
            None
        }
        fn read_bytes(&self, path: &str) -> Option<Vec<u8>> {
            self.bytes
                .iter()
                .find(|(p, _)| p == path)
                .map(|(_, b)| b.clone())
        }
        fn list_dir(&self, path: &str) -> Vec<String> {
            self.dirs
                .iter()
                .find(|(p, _)| p == path)
                .map(|(_, d)| d.clone())
                .unwrap_or_default()
        }
    }

    fn s(x: &str) -> String {
        x.to_string()
    }

    #[test]
    fn the_largest_connected_display_wins() {
        let sys = Sys {
            text: vec![
                (s("/sys/class/drm/card1-DP-1/status"), s("connected\n")),
                (s("/sys/class/drm/card1-DP-2/status"), s("connected\n")),
                (
                    s("/sys/class/drm/card1-HDMI-A-1/status"),
                    s("disconnected\n"),
                ),
            ],
            bytes: vec![
                (
                    s("/sys/class/drm/card1-DP-1/edid"),
                    edid(14850, 1920, 280, 1080, 45),
                ),
                (
                    s("/sys/class/drm/card1-DP-2/edid"),
                    edid(58659, 2560, 160, 1440, 41),
                ),
                (
                    s("/sys/class/drm/card1-HDMI-A-1/edid"),
                    edid(58659, 3840, 160, 2160, 41),
                ),
            ],
            dirs: vec![(
                s("/sys/class/drm"),
                vec![
                    s("card1"),
                    s("card1-DP-1"),
                    s("card1-DP-2"),
                    s("card1-HDMI-A-1"),
                    s("version"),
                ],
            )],
        };
        assert_eq!(
            display(&sys).map(|d| (d.width, d.height)),
            Some((2560, 1440))
        );
    }

    #[test]
    fn preferred_cores_are_p_cores_or_the_vcache_die() {
        let hybrid = Sys {
            text: vec![(s("/sys/devices/cpu_core/cpus"), s("0-15\n"))],
            bytes: vec![],
            dirs: vec![],
        };
        assert_eq!(preferred_cores(&hybrid), Some(s("0-15")));

        let mut text = Vec::new();
        for (cpu, size, list) in [
            (0, "98304K", "0-7,16-23"),
            (8, "32768K", "8-15,24-31"),
            (16, "98304K", "0-7,16-23"),
        ] {
            text.push((
                format!("/sys/devices/system/cpu/cpu{cpu}/cache/index3/size"),
                s(size),
            ));
            text.push((
                format!("/sys/devices/system/cpu/cpu{cpu}/cache/index3/shared_cpu_list"),
                s(list),
            ));
        }
        let x3d = Sys {
            text,
            bytes: vec![],
            dirs: vec![(
                s("/sys/devices/system/cpu"),
                vec![s("cpu0"), s("cpu8"), s("cpu16"), s("cpufreq")],
            )],
        };
        assert_eq!(preferred_cores(&x3d), Some(s("0-7,16-23")));

        let uniform = Sys {
            text: vec![
                (
                    s("/sys/devices/system/cpu/cpu0/cache/index3/size"),
                    s("32768K"),
                ),
                (
                    s("/sys/devices/system/cpu/cpu0/cache/index3/shared_cpu_list"),
                    s("0-15"),
                ),
            ],
            bytes: vec![],
            dirs: vec![(s("/sys/devices/system/cpu"), vec![s("cpu0")])],
        };
        assert_eq!(preferred_cores(&uniform), None);
    }

    fn touch(root: &Path, rel: &str) {
        let path = root.join(rel);
        std::fs::create_dir_all(path.parent().unwrap()).unwrap();
        std::fs::write(path, b"x").unwrap();
    }

    #[test]
    fn engines_are_recognised_from_their_files() {
        let cases: [(&[&str], Option<&str>); 12] = [
            (&["game/bin/win64/engine2.dll"], Some("source2")),
            (&["bin/engine.dll", "hl2.exe"], Some("source")),
            (&["UnityPlayer.dll", "Game.exe"], Some("unity")),
            (&["Game_Data/globalgamemanagers"], Some("unity")),
            (&["re_chunk_000.pak"], Some("re-engine")),
            (&["r6/cache/x", "archive/pc/content/x"], Some("redengine")),
            (&["Data/Skyrim.esm"], Some("creation")),
            (&["Game.exe", "Game.pck"], Some("godot")),
            (&["data.win"], Some("gamemaker")),
            (&["www/js/rpg_core.js"], Some("rpgmaker")),
            (&["FNA.dll"], Some("xna")),
            (&["readme.txt", "Game.exe"], None),
        ];
        let more: [(&[&str], Option<&str>); 4] = [
            (&["Train45.exe", "Train45.console.exe"], Some("godot")),
            (
                &[
                    "Game.exe",
                    "libgodotsteam.windows.template_release.x86_64.dll",
                ],
                Some("godot"),
            ),
            (&["bin/engine.so", "portal2_linux"], Some("source")),
            (&["Engine/Binaries/x", "Game.exe"], Some("unreal")),
        ];
        let cases = cases.into_iter().chain(more);
        for (files, expected) in cases {
            let tmp = tempfile::tempdir().unwrap();
            for f in files {
                touch(tmp.path(), f);
            }
            assert_eq!(engine(tmp.path(), true), expected, "{files:?}");
        }
    }

    #[test]
    fn unreal_versions_come_from_the_shipping_executable() {
        let tmp = tempfile::tempdir().unwrap();
        let exe = tmp
            .path()
            .join("MyGame/Binaries/Win64/MyGame-Win64-Shipping.exe");
        std::fs::create_dir_all(exe.parent().unwrap()).unwrap();
        let mut bytes = vec![0u8; (1 << 20) + 7]; // the marker straddles a read boundary
        bytes.extend_from_slice(b"++UE4+Release-4.27");
        std::fs::write(&exe, &bytes).unwrap();
        assert_eq!(engine(tmp.path(), true), Some("ue4"));
        assert_eq!(
            engine(tmp.path(), false),
            Some("unreal"),
            "no scan: version unknown"
        );

        std::fs::write(&exe, b"MZ ... ++UE5+Release-5.3 ...").unwrap();
        assert_eq!(engine(tmp.path(), true), Some("ue5"));
        std::fs::write(&exe, b"MZ nothing").unwrap();
        assert_eq!(engine(tmp.path(), true), Some("unreal"), "version unknown");
    }

    #[test]
    fn anti_cheat_is_found_at_the_top_or_one_level_down() {
        let tmp = tempfile::tempdir().unwrap();
        touch(tmp.path(), "Game.exe");
        assert_eq!(anti_cheat(tmp.path()), None);
        touch(tmp.path(), "Win64/EasyAntiCheat/Settings.json");
        assert_eq!(anti_cheat(tmp.path()), Some("EasyAntiCheat"));
        let tmp = tempfile::tempdir().unwrap();
        touch(tmp.path(), "BEService_x64.exe");
        assert_eq!(anti_cheat(tmp.path()), Some("BattlEye"));
    }
}
