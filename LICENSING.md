# Licensing

steamtrain is two programs under two different licences, shipped together in
one package, plus an optional data package under a third. This is deliberate,
and worth understanding before you vendor, fork, or repackage it.

| Part | Source | Licence |
| --- | --- | --- |
| Core (`/usr/bin/steamtrain`: CLI and rule engine) | `src/`, `Cargo.toml`, `install.sh`, `uninstall.sh`, `scripts/` | **MIT** |
| Settings window (`/usr/bin/steamtrain-gui`) | `steamtrain_gui/` | **GPL-3.0-or-later** |
| `steamtrain-data` package (suggestion table) | built monthly by `ml/` from ProtonDB's report export | **ODbL 1.0** |

The `steamtrain` package holds the first two, so as a whole it is
`MIT AND GPL-3.0-or-later`, and it installs both licence texts in
`/usr/share/doc/steamtrain`: `LICENSE` for the Core and `LICENSE.gui` for the
window. Up to 0.7.1 they were two packages, `steamtrain` and `steamtrain-gui`.

## Why they differ

The GUI links PyQt6, which is offered under GPLv3 or a commercial licence.
Distributing a GPL-linked application means the combined work is distributed
under the GPL, so the settings window is GPL-3.0-or-later.

PySide6 would have been preferable — it is LGPL, and would have let the whole
project stay permissive. It was rejected on availability: PySide6 is not in
Ubuntu 24.04 LTS, which is the single largest desktop Linux target and is
supported until 2029. PyQt6 is present in the stock repositories of every
distribution steamtrain targets.

## What this means in practice

- **The Core stays MIT and dependency-light.** It depends on five crates from
  a committed allowlist — `clap`, `serde`, `serde_json`, `shlex` and `ureq`,
  each `MIT OR Apache-2.0` — and CI fails the build if a sixth appears. You can
  vendor, embed, or relicense it exactly as before.
- **Static linking makes the transitive tree a licensing question, not just a
  supply-chain one.** The shipped binary contains its dependencies rather than
  loading them, so their terms travel with it. Every crate in the tree is
  permissive (MIT, Apache-2.0, ISC, BSD-3-Clause, Unicode-3.0,
  CDLA-Permissive-2.0); none is copyleft. Check with `cargo metadata` before
  adding anything, and keep it that way — a single GPL crate anywhere in the
  graph would relicense the Core.
- **No GPL code may be linked into the Core.** The GUI reaches the Core by
  executing `/usr/bin/steamtrain`, never by importing it — and now cannot, the
  two being different languages. CI enforces that too. The boundary is a
  licensing boundary as much as an architectural one, and sharing a package
  does not move it: they are still two programs.
- **The package installs both, so it brings the GPL window and Qt with it.**
  Keeping those out of a CLI install was the reason for two packages; it was
  given up for one download and no pair to keep in step. The Core alone is
  still published with every release, as the tarball: the same static binary,
  with the MIT licence and nothing else.

MIT-licensed code is GPL-compatible, so shipping the Core in one package with
the GPL-licensed window is lawful. The Core is still built from permissively
licensed code only, so its source and its binary stay MIT wherever they are
shipped.

## The suggestion data

`steamtrain-data` holds one file, `/usr/share/steamtrain/suggestions.json`,
built each month by the Data workflow from ProtonDB's report export. Those
reports are published under the Open Database License 1.0, with their contents
under the Database Contents License 1.0, so the table is a derivative database
and carries the ODbL with it:

- **Attribution.** The file's `attribution` field and the package's
  `/usr/share/doc/steamtrain-data/copyright` credit ProtonDB, Wikidata (CC0) and
  AreWeAntiCheatYet (MIT, whose notice is reproduced there).
- **The database is offered.** Each `data-*` release attaches the table as a
  plain JSON file as well as inside the packages, and `ml/` holds the scripts
  that build it.
- **Share-alike.** A database derived from the table and made public must also
  be under the ODbL.

The ODbL covers the data, not the programs that read it. The Core and the GUI
only open the file, the way a text editor opens a document, so they stay MIT
and GPL-3.0. Neither package depends on the data package. The scripts in `ml/`
are under the repository's MIT licence; what they produce from ProtonDB's
reports is under the ODbL.

## Replacing the GUI

Migrating the GUI off PyQt6 and relicensing it — to PySide6 if that ever
becomes universally available, or to a non-Qt toolkit — would let the whole
project be permissively licensed. The architecture keeps that door open, and
the Core being Rust does not narrow it: the GUI is a separate package that
talks to the Core over a versioned process protocol, so it can be replaced
wholesale, in any language, without touching anything else.

Full texts: [`LICENSE`](LICENSE) (MIT) and
[`packaging/LICENSE.gui`](packaging/LICENSE.gui) (GPL-3.0).
