# steamtrain-ml: learning launch options from ProtonDB

Offline research pipeline. Nothing here ships in the `steamtrain` or `steamtrain-gui`
packages; `nfpm` packs neither this directory nor its output.

```sh
uv run ml/fetch.py             # download the public datasets into ~/.cache/steamtrain-ml
uv run ml/train.py             # tune, evaluate forward in time, refit, export models + metrics  (~10 min)
uv run ml/rules.py             # cold-start decision-tree rules for games with no reports
uv run ml/export.py --evaluate # score the table as shipped, built as of TEST_START, vs proton-autotune
uv run ml/train.py --eval-only --out /tmp/w2 --valid-start 2025-10-01 --test-start 2026-01-01 --test-end 2026-06-01
uv run ml/export.py --evaluate --out /tmp/w2 --valid-start 2025-10-01 --test-start 2026-01-01 --test-end 2026-06-01
                               # ...the same comparison on an earlier window
uv run ml/export.py            # build ml/out/suggestions.json, the steamtrain-data table (DESIGN.md §2)
uv run ml/train.py --eval-only --out /tmp/newest --test-last-days 31
uv run ml/export.py --evaluate --out /tmp/newest --test-last-days 31
                               # ...on the newest month of reports, as the monthly release gate does
python3 ml/gate.py reference=/tmp/w2/table_eval.json newest=/tmp/newest/table_eval.json
                               # the gate: fails only if the table loses to proton-autotune on both
uv run ml/predict.py 553850    # recommend for one game on this machine (read-only)
uv run ml/predict.py 553850 --vendor amd --comp gnome --variant ge   # ...or a hypothetical one
```

The Data workflow (`.github/workflows/data.yml`) runs these monthly and releases the table as
the `steamtrain-data` package; DESIGN.md §7 has the steps and the gate.

**Reproducible runs.** The same inputs give the same table on any machine. LightGBM runs in
deterministic mode with a fixed seed (`train.GBM`), so thread count doesn't matter: CI has 4
cores and a desktop 16. Each script's `exclude-newer` pins its dependencies to what was
released before that date. Bump it in every script at once, on purpose, and re-run both gate
windows when you do: a new LightGBM moves the numbers. Wikidata and AreWeAntiCheatYet are
fetched fresh by `fetch.py`, so runs on different days can still differ slightly
(RESEARCH.md §6g).

## Data acquisition: the dump, not scraping

ProtonDB publishes every report as a monthly, PII-stripped dump under the Open Database
License (<https://github.com/bdefore/protondb-data>). `fetch.py` picks the newest dump
through the GitHub API, so a monthly re-run is the whole data pipeline. A login shows no
extra fields. The site's anonymous per-app JSON does add contributor ids, Steam playtime
and pre-2019 reports. Those are the personal fields the dump strips, and the pre-2019 reports
predate the launch-options question. ProtonDB's `robots.txt` disallows AI crawlers, so this
pipeline does not scrape (reasons in `RESEARCH.md` §2). Data the dump lacks — the monitor,
game engine and anti-cheat — is not on the website either; engine and anti-cheat come from
Wikidata and AreWeAntiCheatYet, and the monitor is detected locally.

## What it predicts

For each flag in `features.FLAGS`, the model gives the probability that a *working*
ProtonDB report for this game, on this hardware and software, uses that flag. Flags are
grouped by kind:

| Kind | Meaning | Examples |
|---|---|---|
| `fix` | Makes a game work | `PROTON_USE_WINED3D`, `PROTON_ENABLE_NVAPI`, `-dx11`, `WINEDLLOVERRIDES`, `--launcher-skip`, `OPENSSL_ia32cap`, `taskset` |
| `perf` | Performance | `PROTON_USE_NTSYNC`, `DXVK_ASYNC`, `RADV_PERFTEST`, `LD_PRELOAD=""` |
| `pref` | Habit or taste | `gamemoderun`, `mangohud`, HDR, frame caps, skip-intro |

Output is tiered. A `fix` flag is actionable only when its threshold reaches
`--target-precision` (default 0.5) on the validation window; a flag that cannot reach it is
never recommended (abstain). `perf` and `pref` flags are only ever shown as "popular on your
hardware", never applied.

Labels come from reports whose labels can be trusted (`features.label_class`). `fix` flags train on
reports that gave launch options, plus explicit "no tinkering" or worked-out-of-the-box
reports, which are negatives. `perf` and `pref` flags train on reports with launch options
only. Reports with neither are unknowns and are left out, not counted as negatives.

Free-text launch options are normalised into booleans. Options that carry values
(gamescope `-w/-h/-r`, HDR, frame caps) are learned only as present or absent. Their
values depend on the user's own monitor, which ProtonDB does not record, so steamtrain
must fill them in from local display detection.

## Inputs

| Variable | Source | Encoding |
|---|---|---|
| The game | ProtonDB app id | Hierarchical shrinkage: vendor prior → engine → game → game×vendor and game×compositor |
| GPU | ProtonDB `gpu`, `gpuDriver` | Vendor, series (rtx40, rx7000, igpu, …), driver stack (nvidia-prop, nvk, mesaNN) |
| CPU | ProtonDB `cpu` | Class: intel-hybrid (12th gen+), intel-legacy, amd-ryzen, amd-x3d, deck-apu |
| OS | ProtonDB `os`, `kernel`, `xWindowManager` | Distro family, kernel major.minor, compositor, Steam Deck, Flatpak Steam |
| Proton | ProtonDB `variant`, `customProtonVersion` | Variant (official, ge, experimental, native) and major version |
| Engine, release year | Wikidata P408, P577 via Steam app id P1733 | Engine family (ue4, ue5, unity, source, …), year |
| Anti-cheat | AreWeAntiCheatYet `games.json` | Present, and its status (Supported, Running, Broken, Denied) |
| Monitor | Not in any source | Not learned; detected locally at apply time |

Graphics API (DX9/11/12/Vulkan) is the most useful variable still missing. PCGamingWiki
has it, but its API sits behind a bot challenge. steamtrain could detect the API locally
from the game's files instead.

## Recency

Each report is weighted `0.5 ** (age / half_life)`. The weight applies to the per-game
statistics and to the trees' sample weights. Each flag gets its own half-life from
`--half-lives` (default 365, 730 and ∞ days; the first run's sweep down to 90 days found ∞
best overall), chosen on a validation window that
follows the training window in time. A flag leaves the global default only for at least 5%
more validation AP. The reason is that flags drift at different speeds: `DXVK_ASYNC`,
esync/fsync and `NTSYNC` change meaning with Proton and kernel releases, while `-vulkan` or
`--launcher-skip` for a given game stays true for years. Short-memory (180-day) versions of
the game encodings are always given to the trees as well, so they can weigh recent against
long-run evidence per context. Kernel and Proton major version are features too.

Evaluation never looks backwards:

```
train  <  2026-03-01  ≤  valid  <  2026-06-01  ≤  test
```

The half-life and per-flag thresholds are tuned on `valid` and scored once on `test`. The
final model is then refit on all data, with weights relative to the newest report.

## Models

1. **Vendor base rate.** Weak baseline.
2. **Game × vendor shrinkage.** Decay-weighted counts, backing off to the game, then the
   engine, then the vendor. Strong when a game has reports.
3. **Gradient-boosted trees (LightGBM), one per flag.** Context features plus the shrinkage
   encodings. Training encodings are computed out-of-fold by report, so a report never sees
   its own label but its game's other reports count, as at serving time.
4. **Blend.** Per flag, `α·trees + (1−α)·shrinkage`, with α chosen on validation.
5. **Cold-start rules** (`rules.py`). A depth-4 decision tree per flag over context alone (no
   game id), scored on test games that never appeared in training. Readable, and portable
   to the Rust Core as if/else.
6. **Hard gates** (`features.gate`). Technical preconditions that no data overrides:
   NTSYNC needs kernel 6.14+, `DXVK_ASYNC` only exists in GE-Proton, vendor-only flags.
7. **Constraint step.** A 0/1 program that picks the flag set maximising Σ(p_f − τ_f),
   subject to `features.CONFLICTS` (e.g. WineD3D excludes VKD3D/DXVK flags, one `-dxNN`
   argument) and `VENDOR_ONLY` gating. It is solved exhaustively over the few flags above
   their threshold.
8. **Baseline.** proton-autotune's rule: ≥3 working reports for the game and vendor in the
   last two years, and ≥30% of them using the option. `train.py` prints both, compared at
   equal coverage: per flag, the model gets as many ONs as the rule and the hits are counted.

## Output (`ml/out/`, gitignored)

- `models/<flag>.txt`: LightGBM boosters.
- `metrics.json`: half-life sweep, thresholds, per-flag and set-level test metrics, top features.
- `suggestions.json`: the table the `steamtrain-data` package ships (format 1, DESIGN.md §2). For
  each game with a working report (popular entries need 3+) and each GPU key (nvidia, amd, intel, steamdeck), scored in that
  key's typical context of the last 180 days: the tiered flags (likely / possible / popular),
  with probability, evidence counts, a token that passed the grammar in `features.safe_token`,
  and a `mod` label on mod-loader DLL overrides. Each Proton bucket used by 5%+ of recent reports
  (Experimental, GE majors) is scored too, and `by_proton` keeps its fix entries where they differ
  from official Proton's (RESEARCH.md §6f). It also carries the flag vocabulary with gates
  and conflicts, and the cold-start leaves. `steamtrain suggest --data ml/out/suggestions.json`
  reads it.
- `table_eval.json`: `export.py --evaluate`, the as-shipped table scored on later reports.
- `rules.json`, `rules.txt`: the cold-start trees, as root-to-leaf condition lists and as text.

## What the scores mean

The label is "a working report used this flag", which is not the same as "this flag is
needed". Many users set options out of habit, and a flag that would have helped is often
absent. So precision and recall against reporters' choices understate a good recommender,
and they reward copying habits. The `fixed subset` columns score only reports where the game
failed out of the box and then worked — the closest the data comes to "this option fixed it".

## Data licences

- **ProtonDB reports:** © ProtonDB contributors, Open Database License 1.0, with contents
  under the Database Contents License 1.0 (<https://github.com/bdefore/protondb-data>).
  Anything derived from them and distributed, such as `suggestions.json`, is a
  derivative database. It must carry this attribution and remain under the ODbL.
- **Wikidata:** CC0.
- **AreWeAntiCheatYet:** MIT.
