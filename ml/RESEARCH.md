# Research: learning which launch options a game needs

Status: research note, 2026-12-04. The table and the Core's reader are built (`DESIGN.md`
§8); no package ships them yet. Every number below comes from the
ProtonDB dump of 2026-11-01 (400,906 reports, 2019-10 to 2026-11), measured with the scripts
in this directory or with one-off audits; where a claim is judgement rather than measurement
it says so.

## Bottom line

- **It is a per-flag classification problem with a small combinatorial step at the end,**
  not one big model. The proposals fit together rather than compete. Each piece has its own place:
  - **Statistical model:** estimates P(flag needed | game, machine).
  - **Decision trees:** cover games with no reports, and are the only learned form that
    ports cleanly into the Rust Core.
  - **0/1 integer program:** picks the final set under conflict rules (one `-dxNN`; WineD3D
    excludes DXVK/VKD3D flags) and hardware gates. The program is so small that brute force
    solves it; no solver crate is needed.
- **The game itself is by far the strongest predictor.** Flags tied to a particular game are
  learnable from history: `--launcher-skip` AP 0.48, `VKD3D_CONFIG` 0.37, `-vulkan` 0.29.
  Flags that depend on the machine are not learnable from game history: `gamescope`
  0.04, `prime-run` 0.02.
- **The seven factors proposed:** GPU, CPU, OS and anti-cheat are in or derivable from the
  data. Engine needs a better source. Monitor is absent and should drive values and gates
  locally, not the learning. Proton version is mostly unrecorded. All seven are now detected
  on the user's machine and used when suggesting: the monitor fills gamescope's values, CPU
  and core layout fill `taskset`, and engine, anti-cheat, Proton version, GPU series and CPU
  class feed the cold-start rules and the anti-cheat block. Details in §3.
- **The hard part is the label, not the model.** "A working player typed this flag" is not
  "this game needs this flag" (§4).
- **What ships is a table. Scored once per GPU key it beat the proton-autotune rule only
  narrowly** (§6c, §6d): 0.441 vs 0.433 and 0.346 vs 0.341 in two test windows. **The Proton
  version was the missing context** (§6f): scoring the table per Proton bucket as well, which
  the Core can match because it knows each game's compat tool, and giving games with one or two
  reports a row, gives 0.363 vs 0.341 on the reference window and 0.387 vs 0.374 on the newest
  month, with blanket per-Proton habits (Wayland on GE, WineD3D on Experimental) left out on
  purpose. Its `likely` tier is right 52% of the time against all explicit reports, 75% against
  reports that set launch options, and 90% where the game failed out of the box and then worked
  (newest month). Training has been deterministic since 2026-12-05. Across runs before that,
  the margin over the rule held but moved: +32 to +39 on the reference window and +4 to +6 on
  the newest month (§6g).

## Decisions (Jean, 2026-12-04)

| Question | Decision |
|---|---|
| Data source | The monthly ProtonDB dump only; no scraping, logged-in or otherwise |
| What "ON" means | Tiered. Fix flags are actionable only above a precision bar, and otherwise OFF. Perf and habit flags (gamemode, mangohud, HDR, NTSYNC, …) are shown only as "popular on your hardware" |
| Delivery | Suggestions in the GUI with confidence per game. Accepting one writes an override through a new Core subcommand, and nothing changes without a click |
| First step | Fix the data (vocabulary, CPU class, three-way labels, precision-target thresholds), then measure against proton-autotune's rule at equal coverage |
| Tiers | Three: `likely` (pre-ticked), `possible` (unticked, with evidence), `popular` |
| What ships | The model's output as a table with evidence counts, in a separate ODbL `steamtrain-data` package |
| Trees in the Core | Only for flags whose gain over the table holds in a second test window. One did (`arg_dx11`), so none ship (§6d) |
| `possible` tier | Tightened: evidence needs ≥ 5 reports and ≥ 25% share, or the model's 0.25-precision bar |
| Mod-loader DLL overrides | Labelled "for mods" and never pre-ticked |

## 1. What the data actually contains

| Field | Coverage | Note |
|---|---|---|
| `launchOptions` (free text) | 64,748 reports, from 2022-02 | Optional answer. Its presence does not follow from the form path |
| `launchFlagsUsed` (old checkboxes) | 13,231 | Pre-2022 form |
| `systemInfo` | cpu, gpu, gpuDriver, kernel, os, ram; `xWindowManager` in 50% | **No display, monitor, resolution or HDR field** |
| `protonVersion` | 114,927, of which 87,852 just say `"Default"` | Exact version only for GE (`customProtonVersion`, 50k) |
| `isImpactedByAntiCheat` | 32,219 (2,449 yes) | Per-report anti-cheat signal, unused so far |
| `customizationsUsed` | 43,747 | configChange, protontricks, customProton, winetricks, protonfixes |
| `notes` (free text per question) | 351,551 | Mentions a flag in 2,584 reports with no launch options (+4% positives) |

Working reports since 2022, by how much the labels can be trusted:

| Class | Reports | Meaning for every fix flag |
|---|---|---|
| Has launch options | 52,049 | listed = 1, unlisted = 0 (trustworthy) |
| Said "no tinkering", or worked out of the box with no customisation | 135,531 | 0 (trustworthy) |
| Unknown (no options given, customised, or unanswered) | 67,842 | unknown |

Long tail: 29,734 games, median **2** working reports; 12,016 have ≥3, 3,928 ≥10, 829 ≥50.

Vocabulary: 22% of non-empty launch strings (13,550) match none of the 26 flags in
`features.FLAGS`. Missing flags with real volume: `PROTON_NO_D3D11`, `SDL_VIDEODRIVER`,
`VKD3D_DISABLE_EXTENSIONS`, `DXVK_FRAME_RATE`, `PROTON_FORCE_LARGE_ADDRESS_AWARE`,
`PROTON_SET_GAME_DRIVE`, `WINE_FULLSCREEN_FSR`, `OPENSSL_ia32cap`, `taskset`,
`DXVK_FILTER_DEVICE_NAME`, `PROTON_EAC_RUNTIME`/`PROTON_BATTLEYE_RUNTIME`, `-windowed`.
Two regex bugs: `arg_vulkan` misses Unity's `-force-vulkan` (89), and `steamdeck_env` is
case-sensitive, so it misses `STEAMDECK=1` (178). The legacy map also drops
`largeAddressAware`, `gameDrive` and `disableD3d11`.

## 2. Scraping protondb.com vs the public dump

**A login unlocks nothing useful for this.** ProtonDB login is Steam OpenID. A signed-in user
can submit reports, see their own library with ratings, and save devices. Other people's
reports are served as static `/data/...` JSON with no user token, so everyone gets the same
bytes.

**The anonymous site JSON does carry more than the dump.** So the earlier claim in
`README.md` ("a scrape would add nothing") is wrong in detail. The per-app endpoint
(`/data/reports/{all-devices|pc|steam-deck}/app/<hash>.json`, 40 reports per page, the hash
derived from `/data/counts.json`) adds:
- report id
- contributor id and `reportTally`
- Steam ownership, playtime and Linux playtime
- device type
- about 62k old-format reports from before 2019-10. The site counts 462,668 reports against
  400,906 in the dump.

Prior art credits contributor data with about +0.05 F1 on verdict prediction, because it lets a
model learn each reporter's strictness and habits.

**Still, the recommendation is not to scrape.** The reasons, in order of weight:
1. `robots.txt` (checked 2026-12-04) allows general crawlers but explicitly disallows
   `anthropic-ai`, `Claude-Web`, `GPTBot`, `ChatGPT-User` and `CCBot`. Building a training set
   by crawling the site goes against what ProtonDB has said it wants, even if the crawler
   sends a different user agent.
2. The site discourages bulk reads. Report URLs are hashed, and the client throttles itself
   ("Too many requests", "Requests made too quickly"). The dump is the sanctioned bulk route,
   under an explicit licence (ODbL 1.0 + DbCL).
3. The extra fields are the personal ones: contributor ids, Steam playtime and ownership. The
   dump is named `piiremoved` for a reason, and a scraped copy would carry what it strips.
4. The pre-2019 reports predate the `launchOptions` question (2022-02), so they add no labels.
   The dump also lags the site by up to about 5 weeks (monthly; the last file is 2026-11-02),
   which matters little for a model retrained monthly.

The respectful way to get contributor-level signal is to ask the dump maintainer to add a
pseudonymous, per-dump-stable contributor key and `reportTally`.

**Better sources than scraping, now verified:**
- **Valve's per-game configs, already on disk.** Steam's `appcache/appinfo.vdf` (binary VDF),
  in the "SteamPlay 2.0 Manifests" entry, has `app_compat_configs`: about 75 apps with the
  options and environment Valve applies itself, Cyberpunk 2077 among them. `app_mappings` lists
  about 34 forced Proton versions. Reading it locally gives the "Proton already does this,
  add nothing" filter for free. The format is undocumented, so it needs a defensive parser.
- **SteamDB FileDetectionRuleSets** (MIT): the open regexes SteamDB uses to detect engine,
  anti-cheat and SDKs from file names. Run locally, they cover factors 5 and 6 for every
  installed game. SteamDB's own per-game results are closed, and its FAQ forbids scraping.
- **PCGamingWiki** has engine and graphics API per game, but anonymous Cargo queries have been
  refused since about 2026-08 (a bot password is required), `api.php` sits behind a Cloudflare
  challenge, and the content is CC BY-NC-SA, whose non-commercial term is awkward next to
  MIT/ODbL. It is usable for offline research with an account, not for anything shipped.
- **umu-protonfixes** scripts are BSD-2-Clause, but its `umu-database.csv` is GPL-3.0 and
  must not be embedded in the MIT Core.
- **Deck Verified** results
  (`store.steampowered.com/saleaction/ajaxgetdeckappcompatibilityreport?nAppID=`) carry tokens
  such as `LauncherInteractionIssues` and `UnsupportedAntiCheatConfiguration`. The endpoint is
  undocumented and per-app only.

**Prior art to know about:**
- [proton-autotune](https://github.com/Miriweth/proton-autotune) (MIT, 2026-10) does almost
  exactly what steamtrain + ML would. Its rule: add an option when ≥3 recent working NVIDIA
  reports exist and ≥30% of them use it. It is a useful baseline to beat.
- [decky-proton-pulse](https://github.com/mdeguzis/decky-proton-pulse) scores reports against
  the user's hardware on a Steam Deck.

## 3. The seven proposed factors, one by one

| Factor | In ProtonDB? | Best source | Evidence |
|---|---|---|---|
| 1. GPU | Yes: model string and driver | dump; local `/sys`/`lspci` at apply time | Vendor gates NVAPI, hide-NVIDIA and RADV flags outright; series and driver stack (nvidia-prop / NVK / Mesa NN) are features |
| 2. CPU | Yes: model string | dump; `/proc/cpuinfo` locally | **Class matters, not vendor.** Per 1,000 reports with options, Intel hybrid (12th gen+): `WINE_CPU_TOPOLOGY` 19.9, `OPENSSL_ia32cap` 13.7, `taskset` 9.3; Intel ≤11th gen: 4.7 / 4.5 / 2.6; AMD X3D: 13.7 / 0.1 / 7.0. Today's features keep only the vendor |
| 3. Monitor | **No** | Local only: EDID in `/sys/class/drm/*/edid`, compositor | Only 5% of launch strings carry a resolution (2560×1440 823, 3440×1440 235). The monitor sets *values* (gamescope `-W/-H/-r`) and *gates* HDR; it rarely decides whether a fix is needed |
| 4. OS | Yes: distro, kernel, compositor (50%) | dump; local | Kernel gates NTSYNC (6.14+); compositor and session gate `PROTON_ENABLE_WAYLAND`; Deck and Flatpak are distinct populations |
| 5. Engine | No | Wikidata covers only **10% of games (30% of reports)** and mislabels middleware (Havok, PhysX) as engines | Local file detection on the installed game is reliable. A prototype here identified Unreal (`*-Shipping.exe`), Unity (`UnityPlayer.dll`, `*_Data/`) and Source (`*.vpk`) correctly. For training, a bulk per-appid source is still needed (§5) |
| 6. Anti-cheat | Partly: `isImpactedByAntiCheat` | AreWeAntiCheatYet covers only **2% of games (15% of reports)**; local detection of `EasyAntiCheat/` or `BattlEye/` | Mostly decides *whether the game can work at all* (kernel anti-cheat), which no launch option fixes. Better as a gate and warning than a predictor |
| 7. Proton version | Mostly unrecorded (77% "Default") | Report date implies which Proton was then the default; GE is exact | Also arguably an **output** ("use GE-Proton"), but forcing a compat tool means writing `config.vdf`, which the Core does not touch |

**How each factor reaches a suggestion now** (Core, `src/detect.rs` and `src/suggest.rs`).
Every local fact uses the same encoding as training. The CPU and GPU encoders match
`features.py` on every CPU string (2,574) and GPU string (40,653) in the dump, across 400,902
reports with no mismatch. A fact that cannot be settled is unknown, never guessed, so a rule
testing it does not fire.

| Factor | Learned from | Used at suggestion time |
|---|---|---|
| 1. GPU | Table key (vendor, or Steam Deck); series and driver in the trees | Vendor picks the table and gates vendor-only flags. Series (`rtx50`, `rx7000`, `igpu`, …) comes from the `nvidia-smi` name, or else the card's PCI id looked up in `pci.ids`, and feeds the cold-start rules |
| 2. CPU | Trees and cold-start rules (`cpu` class) | `/proc/cpuinfo` → class for the rules; P-cores (`/sys/devices/cpu_core/cpus`) or the larger-L3 die of an X3D part fill `taskset -c {p_cores}` |
| 3. Monitor | Not in the data | The EDID's native resolution, at the highest refresh any detailed timing offers (base block or CTA extension), fills gamescope's `-W -H -r`. Until a monitor is found, gamescope is shown blocked (`needs-local-value`) |
| 4. OS | Kernel, distro, session, Deck, Flatpak | Kernel and session gate flags; distro family, Deck and Flatpak feed the rules |
| 5. Engine | Wikidata (10% of games), trees and rules | Also the graphics API: `-dx11`, `-dx12` and `VKD3D_CONFIG` are blocked (`gate-api`) for a game whose binaries load no such Direct3D. Marker files in the install folder: Source and Source 2, Unity, Unreal (4 vs 5 from the build string in `*-Shipping.exe`, only for games without reports), UE3, RE Engine, REDengine, Creation, idTech, CryEngine, Godot, GameMaker, RPG Maker, Ren'Py, XNA/FNA. These feed the cold-start rules. On this machine all five installed games were identified correctly |
| 6. Anti-cheat | AreWeAntiCheatYet (2% of games) | EasyAntiCheat, BattlEye, GameGuard and XIGNCODE3 folders and files. A detected anti-cheat blocks mod-loader DLL hooks (`blocked_by: anti-cheat`) and sets `has_ac` for the rules. Absence is unknown, not "none" |
| 7. Proton version | Variant and major, where reported | The game's compat tool gives variant (gates GE-only flags) and major (`proton_9` → 9, `GE-Proton10-34` → 10) for the rules. The tool's own files show what it already applies to the game (`proton-applies`, with Steam's `appinfo.vdf`) and which `PROTON_*` settings it never reads (`proton-ignores`, §6e) |

Factors missing from the list that the data says matter:

- **The game itself.** It dominates everything else (§6).
- **Graphics API** (DX9/11/12/Vulkan/GL). It decides which flags are even meaningful:
  `VKD3D_CONFIG` is DX12-only, and `-dx11` needs a DX11 path. It can be detected locally: the
  Unreal executable here contains `d3d11`, `d3d12` and `vulkan-1` strings, which is exactly
  "which `-dxNN` choices exist".
- **Hybrid graphics** (laptop iGPU + dGPU): `prime-run`, `DXVK_FILTER_DEVICE_NAME`.
- **What Proton already does for this game** (§4).
- **Time.** Proton releases fix games, so flags expire.

## 4. The label problem

1. **Positive-unlabelled.** A working report that omits a flag is not evidence the flag is
   unneeded; reporters copy habits (`gamemoderun` is the most common "flag" at 23,651) and
   skip fixes. The classes in §1 separate real negatives from unknowns.
   *Measured:* dropping the 67.8k unknown rows versus counting them as negatives barely
   changes ranking quality (shrinkage baseline, forward-in-time test, macro AP 0.1286 vs
   0.1295). It does matter for calibrated probabilities and therefore thresholds.
2. **Automatic fixes erase the label.** Valve's `default_compat_config()` in the `proton`
   script applies options per appid. Read correctly, GE-Proton10-34 (Proton 10 based) lists
   123 games: 49 `gamedrive`, 5 `noesync`/`nofsync`, 2 `forcenvapi`, 1 `hidenvgpu`. Proton 11.0
   lists 76 and applies `gamedrive` to every game. Steam adds its own per-game options for 75
   games (`appinfo.vdf`). So Valve's list is **not** a gold set for crowd labels. It is a
   "Proton already does this, add nothing" filter, which the Core now applies
   (`proton-applies`). The `proton` script's git history dates each entry, which tells which
   reports predate the automation. umu-protonfixes, which GE-Proton applies automatically, does
   the same thing to GE reporters.
   *Correction (2026-12-04):* an earlier version of this item counted 138 games and 13
   `hidenvgpu`, and claimed Proton hides the NVIDIA GPU for GRID 2, Alan Wake, Shadow Warrior,
   THE FINALS and ARC Raiders. The regex that counted them ran past a driver check. Those games
   are on a list that disables NVAPI only when no NVIDIA driver is loaded, and Proton does not
   hide the GPU for them. So their `hide_nvidia` report counts (0 for the older games, top 2%
   for the newer) say nothing about labels being erased. The Core's parser leaves any option
   under a further condition out, and agrees with a corrected regex on Proton 11.0.
3. **Out-of-the-box failure is the closest thing to a causal signal.** 36,640 reports say
   "failed out of the box, works now". The decomposition
   P(needed) = P(fails out of the box | game, machine) × P(this flag is the fix | failed)
   puts the positive-unlabelled problem only in the second factor. *Measured:* the first factor
   is only moderately predictable from game × vendor history (AUC 0.63, or 0.66 on games seen
   in training, base rate 43%). Reporter strictness adds noise, which matches the one prior-art
   write-up on ProtonDB verdict prediction.

## 5. Recommended architecture

Judgement, built on the measurements above and on the existing pipeline (which already has
most of the pieces).

1. **Offline (Python, this directory):** per fix flag, hierarchical shrinkage
   game × vendor → game → engine → global. A lift-style score (rate for this game versus its
   engine or global baseline) cancels habit flags. Trees (LightGBM) add the context
   interactions.
2. **Cold start:** a depth-≤4 tree per flag over context only (CPU class, GPU series, kernel,
   compositor, engine, API, anti-cheat, year). They ship as data, walked by a small
   interpreter in the Core (`DESIGN.md` §2), rather than as generated code. Off-the-shelf
   model-to-code tools are dead ends anyway: m2cgen is unmaintained since 2022 and TL2cgen was
   archived in October 2026.
3. **Gates, hard-coded and never learned:** vendor-only flags, kernel ≥ 6.14 for NTSYNC,
   GE-only `DXVK_ASYNC`, the graphics API the game ships for `-dxNN` and `VKD3D_CONFIG`, an
   HDR-capable monitor for HDR, Wayland for `PROTON_ENABLE_WAYLAND`, and the "Proton already
   applies it" filter.
4. **Decision with asymmetric costs:** set flag f if p_f > C_FP/(C_FP + C_FN), using a
   conservative estimate (the posterior lower bound), and abstain otherwise. A wrong fix can
   break a working game, so C_FP ≫ C_FN, and doing nothing stays the default.
5. **Selection:** maximise Σ x_f · (p_f − τ_f) subject to the conflict groups and gates. The
   groups have 2–5 members, so enumeration takes microseconds. This is the 0/1 program, and
   no solver crate is needed (the Core's crate allowlist stays as is).
6. **Ship a table, not a model:** a JSON table of (appid, GPU key) → tiered flags with evidence,
   plus the cold-start trees, in a separate `steamtrain-data` package. It adds no crate and no
   ML runtime. The table is a derivative database of ProtonDB, so the package is ODbL; the MIT
   Core and GPL GUI only read it. Full design in `DESIGN.md`.
7. **Evaluation:** forward in time and grouped by game. Recall on "failed then fixed" reports;
   precision at a fixed abstention rate (risk–coverage curves); calibration. Valve's and
   protonfixes' lists serve as a sanity check on rank only, never as recall targets, because
   of point 2 in §4.

## 6. Baseline results from the existing pipeline

Run on 2026-12-04 with `train.py` and `rules.py` as they stand; 248,590 working reports
from 2022-02. Splits: train before 2026-03, valid until 2026-06, test 2026-06 to 2026-11
(25,404 reports). AP = average precision, where the base rate is the no-skill score.

| Model (macro over 20 fix+perf flags) | AUC | AP |
|---|---|---|
| Vendor base rate | 0.59 | 0.013 |
| Game × vendor shrinkage | 0.77 | 0.114 |
| LightGBM + shrinkage encodings | 0.85 | 0.140 |
| Cold-start rules (no game id), all test games | — | 0.064 |
| Cold-start rules, **games never seen in training** | — | **0.018** |

- **Context adds about 25% over game history alone** (AP 0.114 → 0.140). The gain is largest
  for flags tied to the machine: `PROTON_ENABLE_WAYLAND` 0.13 → 0.22, `gamemoderun`
  0.13 → 0.21, `PROTON_FSR4_UPGRADE` 0.07 → 0.19.
- **Without the game's history, the seven factors as currently measured predict almost
  nothing.** On unseen games the rules beat the vendor base rate only for
  `PROTON_ENABLE_WAYLAND` (0.115, driven by kernel and Proton version, i.e. time) and
  marginally `gamescope`. Two caveats: engine is 90% missing and the graphics API is absent,
  so this tests the factors as measured, not the factors themselves. And the rules' 0.485 on
  `--launcher-skip` comes from recognising specific games through their engine+year
  combination, not from generalising.
- **Feature importance:** the game encodings lead for almost every flag. Kernel is the top
  context feature (first for `wayland` and `ntsync`); it doubles as a clock for the
  unrecorded Proton version. GPU series matters for `wined3d` and `hybrid_gpu`. CPU vendor and
  engine never reach a flag's top 5.
- **Recency decay barely matters.** The half-life sweep picked "no decay" globally (valid AP
  0.1247 vs 0.1121 at 90 days); the decay and no-decay models score within 0.005 on test.
- **Set level, against the flags reporters actually used:** precision 0.23, recall 0.38
  (n = 6,329). On "failed out of the box, then worked": precision 0.27, recall 0.40
  (n = 2,183).
- **Thresholds are too permissive.** The F1-optimal threshold for `VKD3D_CONFIG` is 0.009.
  For Cyberpunk 2077 on this machine (RTX 5090, GNOME, 3440×1440 detected) the pipeline emits
  `VKD3D_CONFIG=dxr11 %command% --launcher-skip`. The launcher skip is right. `dxr11` is very
  likely a stale habit, because current VKD3D-Proton enables ray tracing by itself.

## 6b. Iteration 1: data fixes, tiers, baseline (2026-12-04)

Changes: 39-flag vocabulary (two regex fixes plus 13 new flags), CPU class, three-way labels
(51,867 pos / 135,527 neg / 61,196 unknowns left out), precision-target thresholds (0.5 on
valid) for the actionable tier, and the proton-autotune baseline. 34 flags have enough data
to model.

Per-flag AP is **not comparable with §6**. Leaving out the unknowns raises every flag's base
rate, so most of the apparent AP gain (`wayland` 0.22 → 0.28, `skip_launcher` 0.51 → 0.59)
is that shift. This matches the ablation in §4. The comparison that counts is inside one run:

| Test, Jun–Nov 2026, reports with explicit labels | Precision | Recall | ONs |
|---|---|---|---|
| proton-autotune rule (≥3 reports for game+vendor in 2 years, ≥30% use it) | 0.435 | 0.119 | 1,342 |
| Model at the **same number of ONs per flag** | **0.466** | **0.128** | 1,342 |

- **The model finds about 7% more correct fixes at equal coverage (625 vs 584 hits).** The gain
  sits in flags where context matters: `-dx11` 6 → 14, WineD3D 8 → 16, `PROTON_NO_ESYNC/FSYNC`
  2 → 8, `PROTON_ENABLE_WAYLAND` 3 → 11. On game-specific flags the simple rule is as
  good (`--launcher-skip` 162 vs 160, `VKD3D_CONFIG` 139 vs 138).
- **The model's actionable tier at its own threshold:** 9 fix flags reach the 0.5 bar and 15
  abstain (`nvapi`, `gamescope`, `wayland`, `no_esync_fsync`, `hybrid_gpu`, `vkd3d_config`, …).

  | Test population | Precision | Coverage |
  |---|---|---|
  | Reports with explicit labels | 0.46 (recall 0.08) | 4.4% of reports get any suggestion |
  | Reports that gave launch options | 0.62 | 10% |
  | Failed out of the box, then worked | 0.71 | — |

  All precision here is measured against what reporters wrote, so it is a lower bound.
- **Cold start on games never seen in training:** macro AP 0.034 vs 0.015 for the vendor base
  rate. Some flags carry real context signal there: `wayland` 0.228 (2.9× base rate), `gamescope`
  0.048, `hybrid_gpu` 0.034, `vkd3d_config` 0.062. The CPU-class flags have too few positives
  in five months of test data to confirm the effect in §3.
- **Cyberpunk 2077 on this machine** now gets no actionable flag. The stale
  `VKD3D_CONFIG=dxr11` is gone, but so is `--launcher-skip`, at p = 0.19 against a 0.43 bar. It
  helps everyone, but only about a fifth of players bother with it. Under a strict precision bar,
  fixes that are useful but optional vanish. That argues for a middle tier.

## 6c. Phase 0: the table as it would ship (2026-12-04)

`export.py` builds the `steamtrain-data` table (`DESIGN.md` §2). It covers each game with ≥3
working reports and each GPU key (`nvidia`, `amd`, `intel`, `steamdeck`, the Deck now separate
from desktop AMD), scored at the key's modal context, with tiers, evidence counts and
grammar-checked tokens. `--evaluate` builds the same table **as of 2026-06-01 from earlier
reports only**, then scores it on later reports. It simulates the Core: local gates from each
report's own context, then the conflict selection.

| At equal coverage vs proton-autotune (1,366 ONs, fix flags) | Precision | Recall |
|---|---|---|
| proton-autotune rule | 0.433 | 0.121 |
| Per-report model (`train.py`, each report's own context) | 0.469 | 0.131 |
| **The table as shipped** (modal context per GPU key) | **0.436** | **0.122** |

- **Shipped as a table, the model only ties the simple rule.** The per-report gain came from
  each reporter's own kernel, compositor, distro and Proton variant, which one modal context
  per GPU key throws away. The table still wins where game history alone separates games
  better than a 30% share: WineD3D 6 → 17 hits, esync/fsync 2 → 5, DLL overrides 85 → 90.
- **A linear context adjustment does not recover the gain; it makes things worse.** A per-flag
  logistic regression on `logit(p_table)` plus 54 locally detectable context features,
  fitted on the validation window, gave precision **0.335**. It helped the flags where context
  should matter (Wayland 3 → 8, `-dx11` 6 → 10) and hurt the large game-specific ones. The
  kernel band acts as a clock and does not transfer from the validation window to the test
  window.
- **Recovering the per-report gain means shipping the trees:** 34 boosters × 400 trees is 46 MB
  (20 MB gzipped), plus a Rust evaluator for LightGBM's text format. The table is 6.2 MB
  (0.5 MB gzipped).
- **Tiers, as shipped:**

  | Tier | Precision vs reporters | Coverage | Precision, reports with options | Precision, failed then fixed |
  |---|---|---|---|---|
  | `likely` | 0.469 | 3.1% of reports | 0.669 | 0.767 |
  | `likely` + `possible` | 0.227 | 20.5% (recall 0.248) | — | — |

  The `possible` tier is lenient (11,397 entries in the full export).
- **Safety:** the token grammar rejected no learned token in the final export. Learned tokens
  only ever vote within the flag's own word, so a poisoned report's extra commands are never
  picked up. The first run did reject two of steamtrain's own defaults (`SteamDeck=1`, an
  unquoted `OPENSSL_ia32cap=~…`); both were grammar bugs, now fixed. 1,187 entries are dropped
  because a value-bearing flag had no token with ≥3 votes.
- **Many DLL overrides are mod loaders, not fixes:** `dinput8`/`winmm`/`version` (ASI loaders,
  Cyber Engine Tweaks), `winhttp` (BepInEx), `d3d11` (ReShade). Cyberpunk's `possible`
  `WINEDLLOVERRIDES=winmm,version=n,b` (46 of 321 NVIDIA reports) is Cyber Engine Tweaks.

## 6d. Round 3: a second window, the context fix, tighter tiers (2026-12-04)

`train.py` and `export.py` take `--valid-start`, `--test-start` and `--test-end`, so the same
comparison runs on an earlier window: train before 2025-10-01, validate to 2026-01-01, test
2026-01-01 to 2026-06-01.

**The second window exposed a bug in the table, not in the model.** The table scored every
(game, GPU key) row at the key's modal context over *all* history. Kernel and Proton version
are clocks to the trees, so that context was years out of date. In the earlier window this
made the table *lose* to the rule (0.295 vs 0.341), with large losses on `steamdeck_env`,
`hide_nvidia` and `cpu_topology`. Taking the context from the last 180 days fixed it:

| Equal coverage vs proton-autotune, fix flags | Jun–Nov 2026 (1,366 ONs) | Jan–Jun 2026 (1,488 ONs) |
|---|---|---|
| proton-autotune rule | 0.433 | 0.341 |
| Table, all-time context | 0.436 | 0.295 |
| **Table, 180-day context (ships)** | **0.441** | **0.346** |
| Per-report model | 0.469 | 0.377 |

**The trees for five flags are not confirmed.** Hits over the table at equal coverage, with the
180-day context:

| Flag | Jun–Nov 2026 | Jan–Jun 2026 |
|---|---|---|
| `arg_dx11` | +6 | +10 |
| `dll_overrides` | +11 | −6 |
| `no_esync_fsync` | +2 | −1 |
| `wayland` | +5 | too rare (3 test reports) |
| `vkd3d_config` | +4 | too rare (4 test reports) |

The remaining gap moves between flags from one window to the next (`steamdeck_env` +1 then
+16, `nvapi` 0 then +7). It looks like per-report context the table cannot hold, not a fixed
set of flags that trees would fix. So no boosters ship.

**Tighter `possible`, and the `mod` label** (Jun–Nov window, table as of 2026-06-01):

| Tier | Before | After (≥ 5 reports, ≥ 25%, `mod` capped) | After + 180-day context |
|---|---|---|---|
| `likely` precision / coverage | 0.469 / 3.1% | 0.474 / 2.8% | 0.481 / 3.1% |
| `likely`+`possible` precision / recall | 0.227 / 0.248 | 0.248 / 0.217 | 0.257 / 0.257 |
| … in the earlier window | — | 0.235 / 0.135 | 0.248 / 0.173 |

`likely` on reports that failed out of the box and then worked: 0.759.

**The recent context makes a smaller table that covers more test reports.** In the Jun–Nov
evaluation, `possible` falls from 8,626 entries to 1,853 and `likely` from 500 to 320, yet
coverage of test reports rises (18.0% → 20.0%) along with precision and recall. Fix flags lose
probability across the long tail of rarely reported games, and keep it on the games people
play. The full export (data through 2026-11-02, 11,582 games): 352 `likely`, 2,031 `possible`
(1,890 by the model's bar, 141 by the evidence route), 54,509 `popular`, 330 labelled `mod`.
`popular` is mostly `gamemoderun` (25,434) and `mangohud` (17,260), which a user with them
installed already gets from the baseline, so `suggest` shows them as `already-set`.

## 6e. What the game's Proton already does or ignores (2026-12-04)

The table learns from reports made on many Proton builds. A user runs one. Checked against the
three builds on the development machine (Proton 11.0, Proton Experimental, GE-Proton10-34):

**Settings a build never reads.** Each build's `PROTON_*` names were collected from its script,
`protonfixes` and binaries, ASCII and UTF-16 (`detect::proton_names`, 0.6 s per build with a
warm cache). `grep` over the whole install agrees, and no Steam client or Steam Linux Runtime
file mentions the names in question.

| Setting | Proton 11.0 / Experimental | GE-Proton10-34 |
|---|---|---|
| `PROTON_ENABLE_NVAPI` | ignored (NVAPI on by default) | ignored |
| `PROTON_USE_NTSYNC` | ignored | ignored |
| `PROTON_ENABLE_WAYLAND`, `PROTON_ENABLE_HDR`, `PROTON_PREFER_SDL`, `PROTON_NO_ESYNC`, `PROTON_FSR4_UPGRADE`, `PROTON_DLSS_UPGRADE` | ignored | read |
| `PROTON_NO_FSYNC`, `PROTON_USE_WINED3D`, `PROTON_NO_D3D11`, `PROTON_SET_GAME_DRIVE`, `PROTON_FORCE_LARGE_ADDRESS_AWARE`, `PROTON_DISABLE_NVAPI`, `PROTON_HIDE_NVIDIA_GPU` | read | read |

Entries whose every word is an ignored setting (all games, all GPU keys):

| Build | likely | possible | popular |
|---|---|---|---|
| Proton 11.0 / Experimental | 0 of 352 | 510 of 2,031 (25.1%) | 11,360 of 54,509 (20.8%) |
| GE-Proton10-34 | 0 | 5 (0.2%) | 3,112 (5.7%) |

The largest are `fsr4_upgrade` (7,028), `ntsync` (3,112), `dlss_upgrade` (611), `hdr` (609) and
`wayland` (505). Reporters who used these ran GE, proton-cachyos or similar builds; on official
Proton 11 the same option does nothing. `suggest` now reports them as `proton-ignores`. On the
development machine that blocked five suggestions, among them the one `possible` suggestion for
STAR WARS: Galactic Racer (`PROTON_ENABLE_WAYLAND=1`, 7 of 33 reports). The table itself is
unchanged: the build is known only on the user's machine.

**Reporters set them anyway, so the labels carry them.** Reports that name an exact build:

| Reports | With launch options | Set a `PROTON_*` setting their own build never reads |
|---|---|---|
| GE-Proton10-34 (from 2026-03-18) | 1,337 | 205 (15.3%): `USE_NTSYNC` 134, `ENABLE_NVAPI` 91 |
| Proton Experimental, 2026-10-01 to 2026-11-02 | 183 | 36 (19.7%): `ENABLE_WAYLAND` 25, `USE_NTSYNC` 10 |

Official-Proton reports record no version, so they cannot be checked. Experimental changes
week to week, so its row is approximate. About one report in six that has launch options
counts a setting that did nothing as "used". A positive label means "typed it", not "it
acted". An evaluation against reports credits the table for copying those settings and
counts the block as a lost hit, so the block cannot be scored that way. Whether it is correct
follows from the build's own code, as measured above. This is part of why precision against
reports has a ceiling, and why the table beats proton-autotune only narrowly (§6d).

**Settings already applied.** Proton 11.0 also turns `forcelgadd` on for every game unless
`noforcelgadd` is set, so `PROTON_FORCE_LARGE_ADDRESS_AWARE=1` is redundant there. Steam's
`appinfo.vdf` adds options for 75 games and environment for 9. Some environment strings join
several assignments with `:`, so the Core matches only exact single words (`SteamDeck=1`).

**Graphics API.** On the five installed games, the binary scan finds D3D11 and D3D12 in the
two Unreal games and the Unity game, and nothing to read in the Source (Linux build) and
Godot games. That takes 0.3 to 2.5 s for the Unreal games, so the scan runs only for games
with an `api`-gated candidate.

## 6f. Which local facts recover the model's margin (2026-12-05)

The first gate run (DESIGN.md §7) showed the table ahead of the rule by 7 of 1,488 suggestions on
the reference window and by 1 of 313 on the newest month. The per-report model was ahead by much
more. The two differ only in context: the table scores each (game, GPU key) in that key's modal
recent context, while the model uses each report's own. To find which part of the context
matters, each test report was scored with the table's refit models in the modal context, except
for one group of columns taken from the report itself. Each group is something the Core can
detect on the user's machine. Hits at equal coverage with the rule:

| Context from the report | Newest month (313 each; rule 117) | Reference (1,488 each; rule 508) |
|---|---|---|
| none (the table as shipped) | 117 | 515 |
| **Proton (variant, major)** | **124** | **570** |
| kernel | 120 | 508 |
| compositor | 114 | 520 |
| distro | 115 | 521 |
| GPU (series, driver) | 117 | 531 |
| CPU class | 119 | 528 |
| Flatpak | 117 | 514 |
| Proton + kernel | 123 | 555 |
| Proton + kernel + GPU | 125 | 552 |
| all local facts | 130 | 560 |
| all, and games with under 3 reports | 134 | 561 |

The Proton version on its own recovers half the gap on the newest month and more than all of it
on the reference window. No other column comes close, and adding columns to it is not reliably
better. It is also the cheapest to ship. In recent reports official Proton (which records no
version) is 44–45% for every desktop key, Experimental 11%, and GE 10 and 11 about 8% each, so a
few buckets cover the population.

**Built:** `export.py` scores every bucket used by at least 5% of recent reports, and writes a
bucket's `fix` entries where they differ from the default row (DESIGN.md §2). The Core picks the
bucket from each game's compat tool. Scored as it ships, with each test report given its own
bucket's rows:

| Window | Default rows only | Proton buckets | Buckets, habits left out (ships) | Rule |
|---|---|---|---|---|
| Reference (test 2026-01-01 to 2026-06-01) | 515 (0.346) | 547 (0.368) | **541 (0.364)** | 508 (0.341) |
| Newest month (from 2026-10-02) | 118 (0.377) | 124 (0.396) | **120 (0.383)** | 117 (0.374) |

The gain is spread across flags. On the reference window: `-dx11` +11, NVAPI +7, `SteamDeck=1`
+6, WineD3D +5, gamescope +4, esync/fsync +3, against `VKD3D_CONFIG` compat −5. But scored
per bucket, two flags became blanket suggestions: `PROTON_ENABLE_WAYLAND=1` for nearly every
game under GE 10 and 11 (16–18% of GE reports set it, against 4.5% on official) and
`PROTON_USE_WINED3D=1` for 6,763 games under Experimental (2.4% of reports against 0.9%). These
are habits of that Proton's users, not fixes for a game, and WineD3D is a last resort. Per-game
additions stay under 2% of a bucket's rows, and these two reached 38% and 14%, so a flag a bucket
would add to more than 5% of rows keeps the default row's entry (`export.BUCKET_HABIT_SHARE`).
That costs 4 hits on the newest month (Wayland) and 6 on the reference window, and keeps the
bucket rows to about 4,400 instead of 43,000. The `likely` tier gets more precise in both windows
(0.491 vs 0.473 and 0.406 vs 0.396). `likely` + `possible` finds more (recall 0.259 vs 0.248, and
0.181 vs 0.173) at slightly lower precision (0.265 vs 0.282, and 0.245 vs 0.248).

**Games with one or two reports** had no row and fell to cold start. The "all, and games with
under 3 reports" row above suggested rows for them would help. Hits at equal coverage, by the
reports a game needs for a row:

| Reports needed | Newest month (rule 117) | Reference (rule 508) | Games in the newest table |
|---|---|---|---|
| 3 (before) | 120 | 541 | 10,432 |
| 2 | 121 | 543 | 14,410 |
| 1 | **123** | **545** | 25,590 |

With one report, popular entries more than double, because each extra game gets its vendor's
habits. Those carry no information about the game, so rows below 3 reports hold `fix` entries
only (`export.POPULAR_MIN_APP_REPORTS`), which is what cold start gave them before. The released
file grows from 7.5 to 7.6 MB (609 KB gzipped). Final, as it ships:

| Window | Rule | Table, once per GPU key | Final table | Per-report model (not shipped) |
|---|---|---|---|---|
| Reference | 508 (0.341) | 515 (0.346) | **545 (0.366)** | 561 (0.377) |
| Newest month | 117 (0.374) | 118 (0.377) | **123 (0.393)** | 134 (0.428) |

Test reports by bucket: on the newest month 2,931 default, 423 GE 11, 274 Experimental and 34
GE 10; on the reference window 20,317 default, 3,234 GE 10 and 1,954 Experimental. Shipping the
trees themselves instead would mean 13,600 trees (46 MB of LightGBM text, nearly all with
categorical splits) and a tree evaluator in the Core, for at most the "all local facts" row.

## 6g. Run-to-run variation, and deterministic training (2026-12-05)

The first Data workflow run on GitHub, a dry run on 4 cores, did not reproduce the local numbers
from 16 cores. Two causes:

- LightGBM was not set to be deterministic, so its multithreaded sums depended on the thread
  count.
- The tuning of half-lives and blend weights chooses between near-ties, which those small
  differences flip.

CI had also fetched Wikidata and AreWeAntiCheatYet a day later, which gave its windows 1,487 and
311 suggestions each instead of 1,488 and 313. Hits at equal coverage (~ marks a count
derived from a printed precision):

| Run | Reference: table | default rows only | per-report model | Newest: table | default rows only | per-report model |
|---|---|---|---|---|---|---|
| Rule | 508 | | | 117 | | |
| Local, 16 threads (§6f) | 545 | ~519 | 561 | 123 | ~119 | 134 |
| CI dry run, 4 threads | 547 | ~522 | ~570 | 122 | ~129 | ~135 |
| Deterministic, 16 or 4 threads | **540** | 512 | 559 | **121** | 120 | 130 |

`train.GBM` now sets `deterministic=True`, `force_col_wise=True` and `random_state=0`. Runs on
16 and on 4 threads write byte-identical `metrics.json` and `table_eval.json`. Each script pins
its dependency resolution with `exclude-newer` (ml/README.md).

What the spread shows:

- **The table beat the rule in every run:** by 32 to 39 on the reference window and by 4 to 6 on
  the newest month. The newest month's margin is about the size of the spread between runs, so
  one month says little on its own. The reference window is the steadier signal. That is why
  the gate stops a release only when the table loses on both windows.
- **Proton buckets** add 25 to 28 hits on the reference window in every run. On the newest
  month they add between −7 and +4. In both CI's dry run and the deterministic run, WineD3D on
  Experimental fell under the 5% habit share on the newest month and stayed in as a fix, yet
  one run lost 7 and the other gained 1. The newest month has only 731 test reports on a
  non-default Proton, against 5,188 in the reference window. The buckets stay.
- **Popular entries vary most between runs:** 54,509 locally before, 37,629 on CI and 26,568
  now. They don't affect the gate, which ranks by probability at equal coverage.

The deterministic release table has 10,215 games and is 5.0 MB (465 KB gzipped): 362 likely,
2,174 possible, 26,568 popular and 336 mod entries.

## 7. Changes proposed to the existing pipeline, in order

1. Fix the vocabulary: the two regex bugs, the missing flags in §1, the legacy map.
2. CPU class (Intel hybrid, Intel ≤11th gen, Ryzen, X3D, Deck APU) instead of CPU vendor.
3. Three-way labels (positive / real negative / unknown); unknown rows dropped or down-weighted.
4. The two-stage target (fails out of the box × which flag fixes it).
5. Valve's per-app configs as an "add nothing" filter, read locally from
   `appinfo.vdf`'s `app_compat_configs`; the `proton` script's git history dates when each
   entry began suppressing labels.
6. A local detector for engine, graphics API and anti-cheat in the Core (`steam.rs` already
   has each game's real `installdir`), using SteamDB's MIT FileDetectionRuleSets plus a PE
   string scan for the API. A bulk engine/API source for training is still open (§2).
7. Cost-weighted thresholds with abstention, replacing the F1-optimal thresholds.
8. proton-autotune's rule (≥3 recent working reports, ≥30% using the option) as the baseline
   every model must beat at equal precision.

## Sources

- ProtonDB dump: <https://github.com/bdefore/protondb-data> (ODbL 1.0 + DbCL 1.0)
- Valve Proton `default_compat_config()`: <https://github.com/ValveSoftware/Proton/blob/proton_10.0/proton>
- umu-protonfixes (BSD-2-Clause): <https://github.com/Open-Wine-Components/umu-protonfixes>
- PU learning: Elkan & Noto, KDD 2008; Bekker, Robberechts & Davis, 2019 (<https://arxiv.org/abs/1809.03207>)
- Label dependence in multi-label learning: Dembczyński et al., MLJ 2012
- Selective prediction / risk–coverage: Geifman & El-Yaniv 2017 (<https://arxiv.org/abs/1705.08500>)
- Closest prior art, ProtonDB verdict prediction: <https://getjump.me/posts/01-protondb-compatibility-ml-x-claude/>
- Peer-based misconfiguration diagnosis (same empirical-Bayes idea): PeerPressure, OSDI 2004
