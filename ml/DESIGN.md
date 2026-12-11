# Design: learned launch-option suggestions

Status: proposal, 2026-12-04. It follows the decisions in `RESEARCH.md`: the ProtonDB dump only,
three tiers, the model with evidence, a separate data package, and suggestions in the GUI.
Nothing here is built yet. Code references are to commit 9559398.

## Principles carried over from steamtrain

- **Nothing changes without a click.** A suggestion is read-only until the user accepts it. An
  accepted suggestion is a human choice, stored in `config.json` by a Core subcommand.
  Writing to Steam still happens only through `plan_changes` → `apply_changes`, so the existing
  guarantees keep holding: never overwrite a value a human set, never write while Steam runs,
  back up first.
- **Offline.** The Core gains no network code and no new crate. The data arrives as an
  installed file.
- **The data is not code.** The suggestion table is untrusted input that ends up in a command
  Steam runs through a shell, so it is validated as strictly as user input (§6).

## 1. Components

```
ml/ (offline, Python)          steamtrain-data (ODbL)          steamtrain: Core (MIT)          and its window (GPL)
 fetch → train → export  ──►   /usr/share/steamtrain/   ──►    suggest  --json  (read-only) ──► Suggestions panel
 monthly, in CI                suggestions.json                accept   --json  (config.json)    accept → apply
```

| Piece | Licence | Versioned by | New or changed |
|---|---|---|---|
| `ml/` pipeline | MIT (code) | the repo | `export.py` writes the data file (§2) |
| `steamtrain-data` package | **ODbL 1.0** (a derivative database of ProtonDB) | date, e.g. `2026.12.0`; independent of the Core | `packaging/nfpm-data.yaml`, monthly workflow |
| Core | MIT | Version workflow, as today | `src/suggest.rs`, `suggest` and `accept` subcommands, `accepted` config key, codes |
| GUI | GPL-3.0 | Version workflow, as today | a suggestions panel, `client.py`/`models.py`/`app.py` mirrors |

The data package depends on nothing and pins nothing. The Core reads any data file whose
`format` major it understands, and reports anything else as a finding (§4). The GUI already
pins the Core's exact version, and that stays as it is.

## 2. The data file (`suggestions.json`, format 1)

Read-only lookup with no model at runtime. Size estimate: about 10k games × up to 4 GPU keys ×
a few flags each, a few MB of JSON, parsed with the `serde_json` the Core already has.

```json
{
  "format": 1,
  "data_through": "2026-11-02",
  "built": "2026-12-04",
  "attribution": "Derived from ProtonDB reports (protondb.com), ODbL 1.0 / DbCL 1.0; ...",
  "flags": {
    "skip_launcher": {"kind": "fix", "position": "arg", "token": "--launcher-skip",
                      "conflicts": [], "gate": {}},
    "nvapi":         {"kind": "fix", "position": "env", "token": "PROTON_ENABLE_NVAPI=1",
                      "conflicts": ["disable_nvapi"], "gate": {"vendor": ["nvidia"]},
                      "proton_options": [["forcenvapi"], ["enablenvapi"]]},
    "arg_dx12":      {"kind": "fix", "position": "arg", "token": "-dx12",
                      "conflicts": ["arg_dx11", "arg_vulkan", "wined3d"],
                      "gate": {"api": ["d3d12"]}, "proton_options": []},
    "ntsync":        {"kind": "perf", "position": "env", "token": "PROTON_USE_NTSYNC=1",
                      "conflicts": ["no_esync_fsync"], "gate": {"min_kernel": "6.14"}}
  },
  "games": {
    "1091500": {
      "nvidia": [
        {"flag": "skip_launcher", "tier": "possible", "p": 0.19,
         "used": 41, "reports": 214, "since": "2024-11", "token": "--launcher-skip"},
        {"flag": "dll_overrides", "tier": "possible", "p": 0.31,
         "used": 64, "reports": 214, "since": "2024-11", "token": "WINEDLLOVERRIDES=winmm,version=n,b",
         "mod": "ASI loader / Cyber Engine Tweaks, mod loader (version.dll proxy)"}
      ],
      "steamdeck": []
    }
  },
  "proton_buckets": ["experimental", "ge10", "ge11"],
  "by_proton": {
    "1091500": {"nvidia": {"ge11": [
      {"flag": "skip_launcher", "tier": "likely", "p": 0.52,
       "used": 41, "reports": 214, "since": "2024-11", "token": "--launcher-skip"}
    ], "experimental": []}}
  },
  "cold_start": {
    "wined3d": {"tier": "possible", "leaves": [
      {"if": [{"feature": "vendor", "op": "==", "value": "intel"},
              {"feature": "kernel", "op": ">", "value": 6.105}], "p": 0.248}
    ]}
  }
}
```

- **GPU keys:** `nvidia`, `amd`, `intel` and `steamdeck`. The Deck is a population of its own,
  and its reports make up 35% of AMD working reports (47,720 of 135,762 since 2022-02). Today
  they share the `amd` table, which mixes a handheld's fixes (`SteamDeck=1`, gamescope) into
  desktop AMD suggestions.
- **Tier per entry:** `likely`, `possible` or `popular`. These are assigned offline (§3), so the
  Core does not re-derive thresholds.
- **Evidence (`used`, `reports`, `since`)** is the raw count among reports whose labels can be
  trusted, for this game and GPU key. The GUI shows it verbatim ("41 of 214 NVIDIA reports since
  Nov 2024"). It is what makes a suggestion checkable.
- **Value-bearing flags** carry the game's learned token, e.g.
  `WINEDLLOVERRIDES="dinput8=n,b"`. Tokens whose values depend on the monitor (gamescope
  `-W/-H/-r`) carry placeholders that the Core fills from local display detection (§8).
- **One context per GPU key, and per Proton bucket.** Each (game, GPU key) row is scored in the
  modal context of that key's reports from the last 180 days (`export.CONTEXT_DAYS`). The trees use
  kernel and Proton version as clocks, so the all-time mode scored every game as of years ago
  (`RESEARCH.md` §6d). That modal context is official Proton, so the `games` rows are official
  Proton's.
- **Which games get a row.** Any game with a working report gets `fix` entries
  (`export.MIN_APP_REPORTS` = 1); popular entries need 3 (`POPULAR_MIN_APP_REPORTS`), because
  below that they are only the vendor's habits. Games with one or two reports used to get no
  row and fell to cold start, which offers only `possible` fixes. Scored by the gate, their own
  rows are better: +3 and +4 suggestions right (RESEARCH.md §6f), for 1.5% more file.
- **Proton buckets (`by_proton`, added 2026-12-05).** The Proton a game runs under is the context
  that matters most, and the Core knows it per game (`RESEARCH.md` §6f). Every bucket used by at
  least 5% of recent reports (`export.PROTON_BUCKET_MIN_SHARE`) is scored as well: `experimental`
  and `ge<major>` (`features.proton_bucket`, `suggest::proton_bucket`; official has no bucket). A
  bucket row is written only where its `fix` entries differ from the default row's, and holds
  `fix` entries only. Popular (`perf`, `pref`) entries are habits, the gate does not score them,
  and per bucket they would triple the file, so the Core takes them from the default row. A flag
  a bucket would add to more than 5% of all rows (`export.BUCKET_HABIT_SHARE`) is that Proton's
  habit, not a fix for the game: Wayland on GE (38% of rows) and WineD3D on Experimental (14%),
  where real per-game additions stay under 2%. For such a flag the bucket row keeps the default
  row's entry, and the gate scores it that way. An empty list means no fix for that Proton. A game on a bucket the table lacks (an older GE major)
  gets the default row. The key is additive: a Core that predates it ignores it and reads the
  default rows, so the format stays 1.
- **`mod`:** a `dll_overrides` token made only of known proxy-hook DLLs (`dinput8`, `winmm`,
  `version`, `winhttp`, `dxgi`, …; `export.MOD_DLLS`) carries the hook it usually loads. Such
  an entry is never `likely`: it makes a mod load, it does not fix the game. `ddraw` and `d3d8`
  wrappers for old games are fixes and are not on the list.
- **Cold start:** the depth-4 trees from `rules.py`, kept as root-to-leaf condition lists
  whose leaf rate reaches the `possible` bar. The Core takes, per flag, the first leaf whose
  every condition holds here, so the vocabulary can change without a Core release. The Core
  knows `vendor`, `deck`, `kernel` (encoded major + minor/100, as in `features.kernel_mm`),
  `distro` (`features.distro_family`), `flatpak`, `cpu` and `series` (`src/detect.rs`, ported
  from `features.cpu_class` and `gpu_series`), and per game `variant` and `proton_major` (from
  its compat tool), `engine` (marker files) and `has_ac` (only when an anti-cheat is found).
  A leaf that tests anything else (`year`, `ac_status`, `comp`, `driver`), or a fact detection
  could not settle (an Unreal game of unknown major version), never matches. Cold-start output never exceeds the
  `possible` tier: on unseen games it beats the base rate only modestly (`RESEARCH.md` §6b).
- **The vocabulary lives in the data file,** including kind, position, conflicts and gates. A
  monthly refresh can add a flag without a Core release. Gates are a closed set of predicates
  the Core implements (`vendor`, `min_kernel`, `session`, `deck`, `proton_variant`, `api`). A
  flag whose gate names a predicate the Core does not know is reported as `gate-unknown` and
  never applied. `api` (`features.API_ONLY`) lists the Direct3D versions a flag is for; reports
  do not record a game's API, so only the Core checks it, against the game's binaries.
- **`proton_options`** (`features.PROTON_OPTIONS`) lists sets of Proton's own option names
  (`gamedrive`, `noesync`, …). When the game's Proton, or Steam for that game, applies every
  option of any one set, the flag is redundant.

## 3. Tiers (offline, in `ml/`)

| Tier | Rule (initial; tuned in phase 0) | GUI default |
|---|---|---|
| `likely` | `fix` flag, p ≥ τ at **≥ 0.5 precision** on the validation window | pre-ticked |
| `possible` | `fix` flag below that bar, with p ≥ τ at ≥ 0.25 precision, or evidence ≥ **5** reports and ≥ **25%** share (tightened 2026-12-04 from 3 and 15%); all cold-start output; any `mod` entry | unticked, with evidence |
| `popular` | `perf` and `pref` flags above their F1 threshold | unticked, labelled "popular on your hardware" |

Selection runs after tiering: hard gates first, then the conflict groups. Within a group the
highest p wins, and `likely` beats `possible`. That is the 0/1 program from `RESEARCH.md` §5,
small enough to enumerate.

## 4. Core (built, phase 1)

### `steamtrain suggest [--appid ID] [--data PATH] [--json]`

Read-only, and safe to run with Steam open. `src/suggest.rs`, `cli::cmd_suggest`.

1. Load the data file from `--data`, else `~/.local/share/steamtrain/suggestions.json`
   (`crate::home()`; for source installs), else `/usr/share/steamtrain/suggestions.json`. When
   both exist, the one with the newer `data_through` wins.
2. For each installed, non-excluded **Proton** game (the data is Proton reports): pick the GPU
   key from `SystemProfile` (the vendor, or `steamdeck` when the distro is SteamOS), then look
   the game up. A game absent from the table gets the cold-start leaves instead; a game in the
   table with no entries for this key gets nothing.
3. Re-check every token against the grammar (§6). A token that fails is dropped, never shown.
4. Block a suggestion, and say why in `blocked_by`, when:
   - a gate fails (`gate-vendor`, `gate-kernel`, `gate-session`, `gate-deck`,
     `gate-proton-variant`), or names a predicate this Core does not know (`gate-unknown`);
   - its token runs the game through a program that is not installed (`needs-program`). A
     wrapper's first word is a program (`prime-run`, `taskset`, `gamescope`, `gamemoderun`,
     `mangohud`), looked up on the host's `PATH` with the rest of the profile
     (`SystemProfile::has_program`). Steam starts the game through every wrapper in its launch
     options, so one that is missing stops the game from starting at all. This comes before the
     checks below, so it is also the reason given for a wrapper someone put in the launch
     options by hand. The host's `PATH` is where a native Steam finds the program; what a
     Flatpak Steam has inside its sandbox (the
     `org.freedesktop.Platform.VulkanLayer.MangoHud` extension) is not looked at, here or in
     the baseline;
   - its token has a placeholder local detection could not fill (`needs-local-value`). Display
     placeholders come from the monitor's EDID (native resolution at its highest refresh), and
     `{p_cores}` from the P-cores or the X3D V-cache die; the filled token is what is shown,
     checked and accepted;
   - the game's binaries show it lacks the graphics API the flag is for (`gate-api`). The Core
     reads the DLL names (`d3d11.dll`, `d3d12.dll`, ASCII or UTF-16) in the game's own
     executables and libraries, largest first, skipping installers, anti-cheat folders and
     API proxies (ReShade, DXVK, `d3dcompiler`), and counts a `D3D12/D3D12Core.dll` Agility
     SDK as D3D12. A game with no Windows binaries, or more than 1 GB of them still unresolved,
     is unknown and passes;
   - its environment words are all `PROTON_*` settings the game's Proton build never mentions
     (`proton-ignores`). The Core collects every `PROTON_*` name in the build, ASCII or UTF-16,
     from the `proton` script, `protonfixes`, and the Linux and Windows binaries (all but
     `files/share`), once per build per run. No Steam client or runtime file reads these names
     (checked 2026-12-04), so the set is complete. A token with any other word is never
     "ignored";
   - the game's Proton or Steam already applies it (`proton-applies`): Proton's
     `default_compat_config()` (an option at the function's top level applies to every game,
     one directly under `if appid in [...]` to those games; anything under a further condition,
     such as a driver check, is left out), its `if "X" not in self.compat_config:
     self.compat_config.add("Y")` defaults, and Steam's per-game `config` and `environment` from
     `appcache/appinfo.vdf` (`src/appinfo.rs`, binary KeyValues v27 to v29, read-only). An
     environment token counts only when every word is one of Steam's for the game;
   - it hooks a mod (`mod` label) into a game whose files show an anti-cheat (`anti-cheat`);
   - its token is already in the game's current launch options, or in what steamtrain would
     write now (`already-set`);
   - a better suggestion in its conflict group was chosen (`conflict`). Flags already in the
     launch options or accepted claim their group first, whatever their score, so `-dx12` is
     never suggested next to a `-dx11` the game already has.

   An accepted suggestion reports `accepted: true`. It is never blocked as `already-set` or
   `conflict`, but is by anything that makes it inapplicable here (§9 Q4).

Records (additive, so no `jsonio::VERSION` bump). The flag's kind is `category`, because
`kind` is the record kind:

```json
{"v":1,"kind":"suggestion","appid":"1091500","flag":"skip_launcher","category":"fix",
 "tier":"possible","source":"table","position":"arg","token":"--launcher-skip","p":0.19,
 "evidence":{"used":41,"reports":214,"scope":"nvidia","since":"2024-11"},
 "mod":null,"accepted":false,"blocked_by":null,"requires":null}
{"v":1,"kind":"result","ok":true,"outcome":"ok",
 "data":{"status":"ok","through":"2026-11-02","path":"/usr/share/steamtrain/suggestions.json"},
 "gpu_key":"nvidia","counts":{"games":3,"likely":1,"possible":4,"popular":6,"accepted":1,"blocked":5}}
```

Each game's suggestions follow a `game` record (`appid`, `name`, `runtime`, `library`), as in
`scan`. `source` is `table`, `cold-start` (whose evidence counts are 0), or `accepted`: an
accepted flag the data no longer lists for the game, with `tier` and `p` null, still checked and
still written, sorted first. A `proton-ignores` record carries `works_with`, the installed Proton
builds (folder names) that read every `PROTON_*` setting in its token; it is null otherwise.
`game_updated` is true for an accepted flag whose recorded `build` differs from the game's
installed build: the game has updated since, and the user may want to check it again. It is not a
block, and false when either build is unknown. `requires` is null for an environment or argument
token and `{"program": "mangohud", "installed": false}` for a wrapper: the program it runs the
game through and whether that is installed, whatever `blocked_by` says. Each record also carries
the game's detected `engine`, `anti_cheat` and `graphics_apis` (each null when unknown; the API
scan runs only for a game with an `api`-gated candidate), and the result a `local` object:
`cpu_class`, `gpu_series`, `display` (`width`, `height`, `refresh`) and `preferred_cores`. New
codes in `codes.rs`:
`Tier` (`likely`, `possible`, `popular`), `BlockedBy` (the reasons above, plus `unknown-flag`
for `accept`) and `DataStatus` (`ok`, `missing`, `stale` when `data_through` is over 120 days
old, `unsupported` for an unknown `format` major, `invalid`). The data state is a field of the
result record, not a finding: findings carry `Guardrail` codes, and a missing data file is a
normal state, not a failure. `suggest` exits 0 in every data state.

### `steamtrain doctor` and accepted suggestions

Besides the install check, `doctor` evaluates accepted suggestions as `suggest` does (with
`--steam-root`, `--config` and `--data`). Each accepted flag that no longer applies is a finding
with code `accepted-not-applying`, `fixable: false`, and `appid`, `flag` and `blocked_by`
fields, and doctor exits 2. Accepted flags are kept and still written (the user's choice of
2026-12-05, §9 Q4); the finding says how to remove one. The exception is a wrapper whose
program is not installed, which is kept but left out of what is written (see Composing accepted
flags); its finding says so, and names the program to install. `--fix` runs the repair only when an
install finding is present. A corrupt `config.json` is a `config-invalid` finding.
`--install-only` skips the accepted check. The GUI's startup check uses it, and falls back to
plain `doctor` for a Core that predates the flag, since that Core may be the shadowing install
the check exists to find.

### `steamtrain accept APPID FLAG... [--remove] [--data PATH] [--json]`

Writes `accepted` in `config.json` through `rules::save_accepted`, a merge that keeps key
order, like `save_gpu_vendor`. It is the Core's write, never the GUI's, and never touches
Steam: `apply` writes the result.

```json
"accepted": {"1091500": [{"flag": "skip_launcher", "position": "arg", "token": "--launcher-skip",
                           "build": "26986021"}]}
```

- `build` is the game's `buildid` from its app manifest when the flag was accepted, digits only,
  and absent when unknown (any other value is a config error). Accepting the flag again stores
  the current build, which is how the user confirms it after an update (§9 Q2).

- The token and its position are stored, not just the flag name. A later data refresh cannot
  change what a user accepted, and accepted flags survive a game dropping out of the table.
- The token comes from this GPU key's table entry, then another key's, then the vocabulary
  default. A flag is refused when the data has no safe token for it (`unknown-flag`), a gate
  fails here, its program is not installed (`needs-program`), or the token needs a local value. Refusal is all or nothing: the result has
  `ok: false` and `refused: [{"flag", "reason"}]`, exit 1, and nothing is written.
- Two requested flags in one conflict group are refused (`conflict`). A flag that conflicts
  with an already-accepted one replaces it, and the result lists it in `replaced`.
- `--remove` needs no data file. The result lists `removed` and the remaining `accepted`.
- With no usable data, the result has `ok: false` and the `data` state, exit 1.

### Composing accepted flags

`rules::build_options` composes **structurally, not by concatenation.** Steam runs launch
options through a shell, so the order is fixed:

1. Environment: the baseline's assignments, then accepted ones. An accepted assignment replaces
   the baseline's assignment of the same variable rather than repeating it.
2. Wrappers, sorted into `suggest::WRAPPERS` order (`prime-run`, `taskset`, `gamescope`,
   `gamemoderun`, `mangohud`), so `gamemoderun` from the baseline and an accepted `prime-run`
   come out as `prime-run gamemoderun`. An accepted wrapper is written only while its program is
   installed, as the baseline's own `gamemoderun` and `mangohud` are: `mangohud %command%`
   without MangoHud is a game that does not start. It stays in `accepted`, so the next apply
   after the program is installed writes it again.
3. `%command%`, then accepted game arguments.

`{auto}` in an `overrides` entry expands to that composed value. An override without `{auto}`
still wins outright, as today. `load_config` refuses a malformed `accepted` or an unsafe token
in it (`config-invalid`), like any corrupt config, and `accepted_for` skips anything that fails
the grammar in a config built in memory.

Apply behaviour follows: the composed value changes, `state.json` shows the old value was
steamtrain's, and `plan_changes` produces `Action::Set` as today. If the user set the game's
options by hand, it stays `SkipUserSet`. The GUI then says "you set this game's options
yourself; add `--launcher-skip` there" instead of failing silently.

## 5. GUI (built, phase 2)

- A **Suggestions** tab next to the launch-options table. It loads with `steamtrain suggest`
  the first time it is opened, and again on **Check again**. It is not loaded on the scheduled
  timer: `suggest` reads every Proton build's files and takes about a second, and the 30-minute
  timer only applies.
- One row per suggestion: game, launch option, kind (*Likely needed*, *Possible fix*, *Popular
  on your hardware*, "for mods"), evidence, and status (available, accepted, or why it does not
  apply, with "works with GE-Proton…" for `proton-ignores`). Rows that do not apply are hidden
  behind a filter checkbox. Accepted rows always show, and the summary calls out accepted
  options that no longer apply.
- A line shows what local detection found (GPU key and series, CPU class, display mode) and
  the data state and date.
- A legend under it explains the helper programs: one line for each program the listed options
  run the game through, from their `requires` (the word in the launch options, the program
  behind it, what it does, and whether it is installed; when it is not, what to install). It
  shows while those rows are hidden, since a missing program is the one reason a user can act
  on. A row whose program is missing reads "Needs MangoHud, which is not installed", and an
  accepted one "Accepted, but not written". Names and package hints are `models.HELPERS`; a
  program it does not list goes by its own name.
- **Accept selected** sends one `steamtrain accept APPID FLAG...` per game, for the selected
  rows that apply and are not yet accepted. Then it runs `apply --dry-run`, so the launch-options
  tab shows the result, and checks suggestions again. **Remove selected** sends `--remove` for
  accepted rows. Nothing reaches Steam until the user applies.
- Nothing is pre-ticked. The design's per-row badge in the game table is not built.
- Every run goes through the one `CoreRunner`, one command at a time. The window handles each
  result by the command that started it, and starts queued runs only after that.
- Mirrors: `KIND_SUGGESTION`, tiers, sources and data states in `client.py`; tier, blocked and
  data text in `models.py`; `ACCEPTED_NOT_APPLYING` in `app.py`. The GUI branches on `tier`,
  `source`, `accepted` and `blocked_by`, never on text.

## 6. Safety: the table is untrusted input

Learned tokens come from crowd free text, and a launch-options string is executed by a shell.
A troll report, or a coordinated set of them, could push `; curl … | sh` into the most common
token for a game. Defences, at both ends:

1. **Export (Python, `features.safe_token`):** every token must be inert in a shell and in
   canonical form, i.e. it must survive `shlex.split` and re-render to exactly itself:
   - env: words of `NAME=value`, `NAME` matching `[A-Za-z_][A-Za-z0-9_]*`, the value free of
     `` $ ` " ' \ `` `%` and newlines (nothing a shell expands inside double quotes, and no `%`
     for Steam to substitute). A value outside `[\w.,:/+=@-]+` must be in double quotes;
   - args: `--?[A-Za-z][\w.-]*(=[\w.,:/+-]*)?` words, joined by single spaces;
   - wrappers: exactly one of the templates in `features.RENDER` (`prime-run`, `gamemoderun`,
     `mangohud`, `taskset -c {p_cores}`, `gamescope -f -W {w} -H {h} -r {r} --`). Wrappers are
     never learned. The Core also accepts a template filled by local detection, each
     placeholder replaced by at most 5 digits (`{w}`, `{h}`, `{r}`) or a kernel CPU list
     (`{p_cores}`); the data file never contains filled templates.

   A game's learned token needs ≥ 3 reports voting for that exact canonical token; otherwise
   the flag's default is used, or the entry is dropped. Export fails if any token is unsafe.
2. **Core (Rust, `suggest::safe_token`):** the same grammar, checked again on load and again
   on every `accepted` entry in `config.json`. `shlex` (already a dependency) splits the token.
   Wrappers come only from `suggest::WRAPPERS` in code, never from the data file. An entry with
   a rejected token is dropped silently, never repaired; a rejected `accepted` entry is a
   config error.
3. **The user sees the exact token before accepting,** and `apply --dry-run` shows the whole
   string.

## 7. Packaging, CI and licensing (built, phase 3)

- `packaging/nfpm-data.yaml` builds `steamtrain-data`: `/usr/share/steamtrain/suggestions.json`
  and `/usr/share/doc/steamtrain-data/copyright` (`packaging/steamtrain-data.copyright`: the ODbL
  and DbCL notice, and the ProtonDB, Wikidata (CC0) and AreWeAntiCheatYet (MIT, reproduced)
  credits). Architecture `all`/`noarch`, both 0644, and no dependency either way: the Core
  reports missing data, and a Core too old for the format reports it unsupported.
- **Versions** are the export's month and a counter: ProtonDB's `reports_nov1_2026` builds
  `2026.11.0`, tagged `data-2026.11.0`. There is no leading zero, because nfpm reads versions as
  semver. Data tags never match `v*`, so `next-version.sh`, the Version workflow and the Release
  workflow never see them, and a data release is created with `--latest=false`, so the README's
  links to the latest code release keep pointing at code.
- **The monthly workflow** (`.github/workflows/data.yml`; cron on the 5th, plus manual dispatch):
  1. `fetch.py` downloads the newest export. A scheduled run stops if that month already has a
     data release. A manual run counts the version up instead (e.g. after a pipeline fix).
  2. **The gate** (`ml/gate.py`, the user's choice of 2026-12-05) scores two windows with
     `train.py --eval-only` and `export.py --evaluate`. Each builds the table as of the window's
     start and compares it with proton-autotune's rule at equal coverage:
     - *reference*: a fixed window (valid from 2025-10-01, test 2026-01-01 to 2026-06-01). Its
       data no longer changes, so a loss there means the code got worse.
     - *newest*: the newest 31 days of reports (`--test-last-days 31`, validating on the 92
       days before). A loss there means the data or player habits moved.

     The release fails only when the table loses on every comparable window. A loss on one is
     a `::warning::`. A window with under 100 suggestions per side is inconclusive and left out,
     and with no comparable window the release fails. The table of both windows goes into the
     release notes.

     Locally, on the `reports_nov1_2026` export, before Proton buckets: *reference* 515 correct
     against the rule's 508 of 1,488 suggestions each (0.346 vs 0.341); *newest* (from
     2026-10-02) 118 against 117 of 313 (0.377 vs 0.374). With Proton buckets and rows for
     games with one or two reports (§2), and with deterministic training: *reference* 540
     (0.363), *newest* 121 (0.387). The per-report model, which ships nothing, scored 0.376 and
     0.415; most of its margin was the Proton version (RESEARCH.md §6f). Before training was
     deterministic, runs on different machines moved these by a few hits (RESEARCH.md §6g).
  3. `train.py`, `rules.py` and `export.py` on all data. `export.py` fails on any token outside
     the grammar.
  4. The Core loads the table with `suggest --data` against an empty Steam root and must report
     data status `ok`. It re-checks every token, so this also catches drift between
     `features.safe_token` and `suggest::safe_token`.
  5. nfpm builds the deb and rpm, `scripts/verify-data-package.sh` installs, checks and removes
     them in Debian 13 and Fedora containers, and the release gets both packages, the plain
     `suggestions-<version>.json` (the ODbL's offer of the database) and `SHA256SUMS`. Only
     `main` releases. A manual run on another branch uploads the result as a workflow artifact.
- **PR CI** builds the data package from a placeholder file and runs
  `verify-data-package.sh` in each install-smoke image, so a broken package spec fails before
  the monthly run. `shellcheck` covers the script.
- `LICENSING.md` has the third row and a section on what the ODbL asks: attribution, the
  database offered, and share-alike. The MIT Core and GPL GUI only read the file.
- `README.md` install commands list the optional `steamtrain-data_*_all.deb` /
  `steamtrain-data-*.noarch.rpm` and link to the data releases.
- `scripts/check-boundaries.py`: no change.

## 8. Phases

| Phase | Scope | Exit criterion |
|---|---|---|
| **0. ml/** | `export.py`; tiers per §3; the token grammar; a `steamdeck` GPU key; and **evaluate what ships.** The table uses one modal context per GPU key, while the +7% in `RESEARCH.md` §6b was measured with each test report's own context. Export a table as of `TEST_START` from data before that date and score the table itself against the baseline | The shipped-table form still beats proton-autotune at equal coverage; no token fails the grammar |
| **1. Core** | `suggest.rs` (loader, gates, cold-start interpreter, selection), `suggest` and `accept`, the `accepted` config key, structured composition, codes, tests with a fixture data file and the existing fakes (`CommandRunner`, `crate::home()`) | `cargo test`; `apply --dry-run` shows accepted flags composed correctly for env, wrap and arg positions |
| **2. GUI** | Suggestions panel, accept flow, mirrors, offscreen tests | GUI suite with `STEAMTRAIN_BIN`, skip count checked. **Built 2026-12-05** (§5) |
| **3. Packaging** | `nfpm-data.yaml`, monthly workflow with its gate, LICENSING.md, README | A data release that installs alongside 0.6.x. **Built 2026-12-05** (§7); the packages pass the container checks locally, and the first data release needs the workflow on `main` |
| **4. Precision** | Read `app_compat_configs` from `appcache/appinfo.vdf` (binary VDF, read-only) so `blocked_by: proton-applies`; local engine, anti-cheat and graphics-API detection (SteamDB's MIT FileDetectionRuleSets plus a PE string scan) as gates for `-dxNN`/`VKD3D_CONFIG`; display mode from `/sys/class/drm` + EDID for gamescope values; the game's chosen Proton from `config.vdf` `CompatToolMapping` (read-only) for GE-only flags | Each one measured as a change in blocked false positives |

**Phase 0 status (2026-12-04): built, exit criterion met narrowly.** It comprises `export.py`,
the `steamdeck` key, both thresholds, the token grammar (`features.safe_token`, `learn_token`),
the `mod` label, and `--evaluate` with movable splits (`--valid-start`, `--test-start`,
`--test-end`). Scoring the context from the last 180 days instead of all history fixed a
table that lagged the rule in the earlier window (`RESEARCH.md` §6d). At equal coverage the
table now beats proton-autotune in both test windows: 0.441 vs 0.433 (Jun–Nov 2026) and 0.346
vs 0.341 (Jan–Jun 2026). The per-report model remains ahead (0.469 and 0.377).

**Boosters in the Core: not shipped.** Round 3 chose trees for five flags if a second window
confirmed their gain. It confirmed one: `arg_dx11` (+6 and +10 hits over the table).
`dll_overrides` reversed (+11, then −6), `no_esync_fsync` went +2 then −1, and `wayland` and
`vkd3d_config` are too rare in the earlier window to measure. One flag, worth about half a point
of precision, does not pay for a LightGBM evaluator in the Core. Revisit when a flag gains in
two windows running.

**Phase 4, local detection (2026-12-04): built.** Out of the phase 4 scope, `src/detect.rs`
now has:
- the monitor's native mode, filling gamescope's values;
- the core layout, filling `taskset`;
- CPU class, and GPU series with a `pci.ids` fallback;
- engine and anti-cheat from the install folder, and Proton major from the compat tool.

It also has graphics-API detection (`gate-api`), what Proton or Steam already apply
(`proton-applies`), and which settings the game's Proton never reads (`proton-ignores`, beyond
the phase 4 plan). On official Proton 11 the last blocks 25% of `possible` and 21% of
`popular` entries: settings such as `PROTON_ENABLE_WAYLAND`, `PROTON_USE_NTSYNC`,
`PROTON_ENABLE_HDR` and `PROTON_FSR4_UPGRADE` that reporters used with GE or other builds, and
`PROTON_ENABLE_NVAPI`, which no installed build reads (NVAPI is on by default). No `likely`
entry is affected (`RESEARCH.md` §6e). Reports cannot score this block. 15 to 20% of reports
that name an exact build and have launch options set a setting that build never reads, and
still count it as used. So an evaluation against reports would mark every correct block as a
lost hit. The block's correctness comes from the build's own code instead.

**Phase 1 status (2026-12-04): built.** `src/suggest.rs`, `suggest` and `accept`, the `accepted`
key, structural composition, the codes, `KIND_SUGGESTION` and the tier, blocked and data-state
text in `client.py` and `models.py`. Tests: `tests/cli_suggest.rs` (14, on a fixture data file),
composition and validation in `tests/rules.rs`, unit tests for the grammar, dates and variants,
and `SuggestRoundTripTest` in the GUI suite, which also checks that `models.py` has words for
every code in `codes.rs`.

## 9. Open questions

1. **Steam Deck:** steamtrain targets desktops, but SteamOS is Linux and Deck reports are about
   20% of the data. *Decided 2026-12-05: later.* The `steamdeck` key stays in the data, but
   Deck support is not claimed until it has been tried on a Deck.
2. **Re-suggesting after a game updates:** *decided 2026-12-05: flag after an update.* `accept`
   records the game's build (`buildid`), and `suggest` marks an accepted flag `game_updated` once
   the installed build differs. The GUI shows "Accepted; the game has updated since" and lets the
   user accept it again, which records the new build. Nothing is removed automatically. A flag
   the data stops listing is marked too (source `accepted`).
3. **The baseline gate in CI:** *decided 2026-12-05: two windows.* A fixed reference window and
   the newest month; the release fails only when the table loses on both (§7).
4. **Accepted flags that stop applying:** *decided 2026-12-05: keep and flag.* An accepted flag
   that no longer applies (a new GPU, another Proton build, Proton or Steam now doing it) is
   still written. `suggest` reports it as accepted and blocked, and `doctor` reports it as
   `accepted-not-applying`. The user removes it. One case is not written (2026-12-11): a
   wrapper whose program is not installed (`needs-program`). The other reasons leave an option
   that does nothing; this one leaves a game that does not start. It is still kept, reported the
   same way, and written again once the program is installed.
5. **Switching Proton builds:** *decided 2026-12-05: a hint only.* A `proton-ignores`
   suggestion names the installed builds that would read it (`works_with`). steamtrain never
   writes `config.vdf` to change a game's compat tool.
6. **Shipping the trees:** *decided 2026-12-05: not now.* The per-report model would add about
   9 and 19 correct suggestions per gate window (130 vs 121, 559 vs 540). That needs 13,600
   trees (46 MB), a tree evaluator in the Core, and every input reproduced exactly as in training.
   The table ships, and the monthly gate tracks its margin; revisit if it stays thin.
7. **Per-Proton habits:** *decided 2026-12-05: keep the rule.* A flag a Proton bucket would add
   to more than 5% of rows (Wayland on GE, WineD3D on Experimental) keeps the default row's
   entry (§2).
