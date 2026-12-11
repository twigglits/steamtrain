<!-- bmad:context -->
<!-- Verified 2026-12-04 against 9559398. Managed by bmad-project-context; edits inside this block are replaced on refresh. Keep anything you want preserved outside the markers. -->

## steamtrain

Sets hardware-appropriate Steam launch options on Linux. A static Rust CLI, the Core (`src/`), does all detection, planning and writing; the PyQt6 settings window (`steamtrain_gui/`) is a client that runs the Core with `--json`. One package per format (`packaging/nfpm.yaml`) ships both. BMad planning lives in `_bmad-output/` (gitignored; active initiative `initiative-steamtrain`), but its PRD and architecture predate the Rust Core and the one-window redesign — where they disagree with the code or `README.md`, trust the code.

## Policy

- Never run `steamtrain apply`, `revert`, `setup`, `accept` or `doctor --fix`, or launch the GUI, on this machine unless asked — they change the real Steam config, `config.json` and user systemd. `scan`, `status`, `suggest`, `apply --dry-run`, `doctor` and the test suites are safe.
- Never hand-edit the version in `Cargo.toml`, `Cargo.lock` or `steamtrain_gui/__init__.py`; the Version workflow bumps all three, and the GUI refuses to start on any Core/GUI mismatch.
- Data releases are `data-YYYY.M.N` tags from `.github/workflows/data.yml`, created with `--latest=false`: keep them off `v*` (which `next-version.sh` and Release match) and off "latest" (the README's install links).
- PRs are squash-merged, so the PR title is the commit subject `scripts/next-version.sh` reads: start it with a lowercase Conventional Commit type (`feat:`, `fix:`, `perf:`, `revert:`, or `type!:`) or no release is cut.
- A new Core crate goes on `ALLOWED_CRATES` in `scripts/check-boundaries.py` and must be permissively licensed; that check sees names, not licences (Core MIT, GUI GPL-3.0, per `LICENSING.md`).

## Where things are

- Core↔GUI protocol: envelope and `VERSION` in `src/jsonio.rs`, vocabulary and `Action::ALL` in `src/codes.rs`; the GUI side is `steamtrain_gui/client.py` and `models.py`.
- Every write to Steam goes through `apply_changes` in `src/apply.rs`.
- `suggest` reads, never writes, Steam's binary `appcache/appinfo.vdf` (`src/appinfo.rs`) and each Proton build's files (`detect::proton_defaults`, `proton_names`); a format surprise there is "unknown", never a block.
- Learned suggestions: the Core reader is `src/suggest.rs` (token grammar, gates, cold start, selection); the offline pipeline that builds its data file is `ml/` (`ml/DESIGN.md` is the contract, `ml/RESEARCH.md` the measurements). Keep `suggest::safe_token` and `ml/features.py:safe_token` the same grammar (the Core alone also accepts wrapper templates filled with local numbers), `src/detect.rs` encoders identical to `features.cpu_class`/`gpu_series`, and `suggest::proton_bucket` naming the same buckets as `features.proton_bucket` (`experimental`, `ge<major>`, none for official).

## Running and verifying

- Run the GUI suite against a fresh build: `cargo build && QT_QPA_PLATFORM=offscreen STEAMTRAIN_BIN=$PWD/target/debug/steamtrain python3 -m unittest discover -s tests -v`. Without `STEAMTRAIN_BIN` it silently tests a stale `target/debug` or `/usr/bin/steamtrain`.
- Read the skip count, not "OK": a missing Core binary skips 12 tests and missing PyQt6 skips 36, and the run still passes.
- Floors: Rust 1.85, Python 3.11, Qt 6.4. Local toolchains are newer, and only the Qt floor is tested in CI; use no API past these.
- `real_steam_files_round_trip` in `tests/vdf.rs` reads your real `~/.steam` files and is a no-op in CI; a failure there is a real-data VDF case, not flakiness.

## Conventions that differ from defaults

- The GUI never writes `config.json`, `state.json` or `localconfig.vdf`; add a Core subcommand (like `setup --gpu-vendor`) and call it through `client.py`. The GUI's only file is QSettings `~/.config/steamtrain/steamtrain.conf`.
- Under `--json`, stdout carries only `Emitter` records and every exit path ends in exactly one `Emitter::result()`; diagnostics go to stderr. The GUI appends `--json` to every subcommand it runs.
- A new code, record kind or field is mirrored in `client.py` (`KIND_*`), `models.py` (`STATUS_TEXT`, `STATUS_TOOLTIP`) and `app.py` (finding codes). Renaming or removing one bumps `jsonio::VERSION`, `PROTOCOL_VERSION` in `client.py` and the `"v":1` in `scripts/verify-package.sh` together.
- Branch on `kind`, `outcome`, `guardrail`, `action` or `code`, never on `message`; read outcomes from the `result` record, not the exit code (a blocked apply exits 0, doctor with findings exits 2).
- Only `plan_changes` and `plan_revert` may produce `Action::Set`: `apply_changes` rechecks that Steam is closed but not that a value was set by a human.
- Treat VDF as bytes, never `String`; write only `localconfig.vdf`, through a temp file in its own directory and a rename.
- In `src/`: spawn processes only through the `CommandRunner` in `proc.rs` and build paths only from `crate::home()` — tests swap both for fakes, so bypassing them reaches the real system.
- In `steamtrain_gui/`: stdlib and PyQt6 only, as flat `*.py` files (a subpackage, data file or dependency also needs `packaging/nfpm.yaml`); keep `client.py` and `system.py` free of Qt imports.
- Add no tray icon, autostart entry, daemon, systemd unit or timer, or scheduling toggle — steamtrain runs only while its window is open; periodic work is a `QTimer` owned by `MainWindow` and stopped in `closeEvent`.
- A corrupt `config.json` or `state.json` is a hard error, never a fallback to defaults, which would silently drop the user's `exclude` list.

## Known pitfalls

- `docs/superpowers/` and the untracked `steamtrain/__pycache__/` are leftovers of the removed Python Core (advisor, systemd timer); never treat them as current code or spec.
- The GUI's startup `doctor` call must work against an older Core, which may be the very install it detects: new flags there need a fallback (see `app.doctor_findings`). `install.sh --migrate` runs whatever `steamtrain` is installed, so it uses no new flags at all.
- Keep `StartupWMClass=steamtrain` in `packaging/steamtrain.desktop` — it is the Qt desktop-file name, and the package name `steamtrain-gui` broke the window icon (b14283d).
- Renaming a release artifact breaks the install commands in `README.md`; update them in the same change.

<!-- /bmad:context -->

## Packaging

- Keep `replaces` and `provides` (and the deb's `conflicts`) on `steamtrain-gui` in `packaging/nfpm.yaml`: installs up to 0.7.1 have that separate package, pinned to the Core's exact version, and without them the upgrade to the one package is refused.
- The Core binary must stay free of runtime dependencies although its package depends on PyQt6: the release tarball ships it alone, as the CLI-only install.
