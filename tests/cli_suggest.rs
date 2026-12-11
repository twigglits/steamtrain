mod support;

use std::path::{Path, PathBuf};

use serde_json::{json, Value};
use support::{
    make_compat_mapping, make_manifest, make_steam_root, make_user, set_options, Cli, FakeProbe,
};

/// A suggestions.json in format 1 (ml/DESIGN.md §2). `data_through` is far in
/// the future so the fixture never turns stale as the calendar moves.
fn fixture_data(through: &str) -> Value {
    json!({
        "format": 1,
        "data_through": through,
        "built": "2026-12-04",
        "attribution": "fixture",
        "gpu_keys": ["nvidia", "amd", "intel", "steamdeck"],
        "flags": {
            "skip_launcher": {"kind": "fix", "position": "arg", "token": "--launcher-skip", "conflicts": [], "gate": {}},
            "arg_dx11": {"kind": "fix", "position": "arg", "token": "-dx11", "conflicts": ["arg_dx12"], "gate": {}},
            "arg_dx12": {"kind": "fix", "position": "arg", "token": "-dx12", "conflicts": ["arg_dx11"], "gate": {}},
            "nvapi": {"kind": "fix", "position": "env", "token": "PROTON_ENABLE_NVAPI=1", "conflicts": [], "gate": {"vendor": ["nvidia"]}},
            "ntsync": {"kind": "perf", "position": "env", "token": "PROTON_USE_NTSYNC=1", "conflicts": [], "gate": {"min_kernel": "6.14"}},
            "dll_overrides": {"kind": "fix", "position": "env", "token": null, "conflicts": [], "gate": {}},
            "gamescope": {"kind": "fix", "position": "wrap", "token": "gamescope -f -W {w} -H {h} -r {r} --", "conflicts": [], "gate": {}},
            "gamemode": {"kind": "pref", "position": "wrap", "token": "gamemoderun", "conflicts": [], "gate": {}},
            "wined3d": {"kind": "fix", "position": "env", "token": "PROTON_USE_WINED3D=1", "conflicts": [], "gate": {}},
            "future_flag": {"kind": "fix", "position": "env", "token": "FUTURE=1", "conflicts": [], "gate": {"monitor": ["hdr"]}},
            "cpu_affinity": {"kind": "fix", "position": "wrap", "token": "taskset -c {p_cores}", "conflicts": [], "gate": {}},
            "openssl_cap": {"kind": "fix", "position": "env", "token": "OPENSSL_ia32cap=\"~0x20000000\"", "conflicts": [], "gate": {}}
        },
        "games": {
            "100": {"amd": [
                {"flag": "skip_launcher", "tier": "likely", "p": 0.71, "used": 41, "reports": 58, "since": "2024-11", "token": "--launcher-skip"},
                {"flag": "arg_dx12", "tier": "possible", "p": 0.31, "used": 9, "reports": 58, "since": "2024-11", "token": "-dx12"},
                {"flag": "arg_dx11", "tier": "possible", "p": 0.22, "used": 7, "reports": 58, "since": "2024-11", "token": "-dx11"},
                {"flag": "nvapi", "tier": "possible", "p": 0.3, "used": 6, "reports": 58, "since": "2024-11", "token": "PROTON_ENABLE_NVAPI=1"},
                {"flag": "dll_overrides", "tier": "possible", "p": 0.28, "used": 15, "reports": 58, "since": "2024-11",
                 "token": "WINEDLLOVERRIDES=dinput8=n,b", "mod": "ASI loader / script hook"},
                {"flag": "gamescope", "tier": "possible", "p": 0.27, "used": 6, "reports": 58, "since": "2024-11",
                 "token": "gamescope -f -W {w} -H {h} -r {r} --"},
                {"flag": "wined3d", "tier": "possible", "p": 0.5, "used": 9, "reports": 58, "since": "2024-11",
                 "token": "PROTON_USE_WINED3D=1; curl x | sh"},
                {"flag": "future_flag", "tier": "possible", "p": 0.4, "used": 9, "reports": 58, "since": "2024-11", "token": "FUTURE=1"},
                {"flag": "ntsync", "tier": "popular", "p": 0.4, "used": 20, "reports": 58, "since": "2024-11", "token": "PROTON_USE_NTSYNC=1"},
                {"flag": "gamemode", "tier": "popular", "p": 0.35, "used": 18, "reports": 58, "since": "2024-11", "token": "gamemoderun"},
                {"flag": "cpu_affinity", "tier": "possible", "p": 0.26, "used": 6, "reports": 58, "since": "2024-11", "token": "taskset -c {p_cores}"}
            ]},
            "300": {"amd": []}
        },
        "cold_start": {
            "openssl_cap": {"tier": "possible", "leaves": [
                {"if": [{"feature": "cpu", "op": "==", "value": "intel-hybrid"}], "p": 0.3}
            ]},
            "wined3d": {"tier": "possible", "leaves": [
                {"if": [{"feature": "engine", "op": "==", "value": "source"}], "p": 0.4},
                {"if": [{"feature": "vendor", "op": "==", "value": "amd"},
                        {"feature": "kernel", "op": "<=", "value": 6.105},
                        {"feature": "variant", "op": "!=", "value": "ge"}], "p": 0.25}
            ]}
        }
    })
}

/// The fixture machine: AMD, with gamescope and taskset installed but neither
/// GameMode nor MangoHud, so a wrapper is blocked for a missing program only
/// in the tests that are about that.
fn machine() -> FakeProbe {
    FakeProbe::with_vendor("amd")
        .with_program("gamescope")
        .with_program("taskset")
}

fn cli() -> Cli {
    cli_with(machine())
}

fn cli_with(probe: FakeProbe) -> Cli {
    let mut cli = Cli::new("amd");
    cli.probe = probe;
    cli
}

struct Fixture {
    _tmp: tempfile::TempDir,
    root: PathBuf,
    config: PathBuf,
    state: PathBuf,
    data: PathBuf,
    user: PathBuf,
}

impl Fixture {
    /// Game 100 is in the table, 200 is not (cold start), 300 has no amd
    /// entries, 400 is native. All but 400 run Proton.
    fn new() -> Self {
        let tmp = tempfile::tempdir().unwrap();
        let root = make_steam_root(tmp.path());
        make_manifest(&root, "100", "Table Game", "TableGame");
        make_manifest(&root, "200", "Unknown Game", "UnknownGame");
        make_manifest(&root, "300", "Quiet Game", "QuietGame");
        make_manifest(&root, "400", "Native Game", "NativeGame");
        make_compat_mapping(
            &root,
            &[
                ("100", "proton_9"),
                ("200", "proton_experimental"),
                ("300", "proton_9"),
            ],
        );
        let user = make_user(&root, "111");
        let data = tmp.path().join("suggestions.json");
        std::fs::write(&data, fixture_data("2099-01-01").to_string()).unwrap();
        Fixture {
            root,
            config: tmp.path().join("config.json"),
            state: tmp.path().join("state"),
            data,
            user,
            _tmp: tmp,
        }
    }

    /// A file inside an installed game's directory.
    fn game_file(&self, installdir: &str, relative: &str) {
        let path = self
            .root
            .join("steamapps/common")
            .join(installdir)
            .join(relative);
        std::fs::create_dir_all(path.parent().unwrap()).unwrap();
        std::fs::write(path, b"x").unwrap();
    }

    fn run(&self, command: &[&str]) -> support::Run {
        self.run_with(&cli(), command)
    }

    fn run_with(&self, cli: &Cli, command: &[&str]) -> support::Run {
        let mut argv: Vec<String> = command.iter().map(|arg| arg.to_string()).collect();
        for (flag, path) in [
            ("--steam-root", &self.root),
            ("--config", &self.config),
            ("--state-dir", &self.state),
        ] {
            argv.push(flag.to_string());
            argv.push(path.display().to_string());
        }
        if matches!(command.first(), Some(&"suggest") | Some(&"accept"))
            && !command.contains(&"--data")
        {
            argv.push("--data".to_string());
            argv.push(self.data.display().to_string());
        }
        let borrowed: Vec<&str> = argv.iter().map(String::as_str).collect();
        cli.run(&borrowed, "")
    }
}

fn by_flag(records: &[Value], appid: &str) -> std::collections::BTreeMap<String, Value> {
    records
        .iter()
        .filter(|r| r["appid"] == appid)
        .map(|r| (r["flag"].as_str().unwrap().to_string(), r.clone()))
        .collect()
}

fn config_json(path: &Path) -> Value {
    serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap()
}

#[test]
fn suggest_without_data_is_a_normal_state() {
    let fixture = Fixture::new();
    let run = fixture.run(&[
        "suggest",
        "--json",
        "--data",
        "/nonexistent/suggestions.json",
    ]);

    assert_eq!(run.code, 0, "{}", run.err);
    assert_eq!(run.records().len(), 1, "only the result record");
    let result = run.result();
    assert_eq!(result["ok"], true);
    assert_eq!(result["data"]["status"], "missing");
    assert_eq!(result["data"]["through"], Value::Null);
}

#[test]
fn suggest_reports_tiers_gates_and_conflicts() {
    let fixture = Fixture::new();
    let run = fixture.run(&["suggest", "--json"]);

    assert_eq!(run.code, 0, "{}", run.err);
    let result = run.result();
    assert_eq!(result["data"]["status"], "ok");
    assert_eq!(result["data"]["through"], "2099-01-01");
    assert_eq!(result["gpu_key"], "amd");

    let s = by_flag(&run.of_kind("suggestion"), "100");
    let skip = &s["skip_launcher"];
    assert_eq!(skip["tier"], "likely");
    assert_eq!(skip["category"], "fix");
    assert_eq!(skip["position"], "arg");
    assert_eq!(skip["token"], "--launcher-skip");
    assert_eq!(skip["source"], "table");
    assert_eq!(skip["evidence"]["used"], 41);
    assert_eq!(skip["evidence"]["reports"], 58);
    assert_eq!(skip["evidence"]["scope"], "amd");
    assert_eq!(skip["accepted"], false);
    assert_eq!(skip["blocked_by"], Value::Null);

    // the better-scored side of a conflict group wins
    assert_eq!(s["arg_dx12"]["blocked_by"], Value::Null);
    assert_eq!(s["arg_dx11"]["blocked_by"], "conflict");
    assert_eq!(s["nvapi"]["blocked_by"], "gate-vendor");
    assert_eq!(s["ntsync"]["blocked_by"], "gate-kernel"); // the fake kernel is 6.9
    assert_eq!(s["gamescope"]["blocked_by"], "needs-local-value");
    assert_eq!(s["future_flag"]["blocked_by"], "gate-unknown");
    assert_eq!(s["dll_overrides"]["mod"], "ASI loader / script hook");
    assert_eq!(s["gamemode"]["tier"], "popular");
    assert!(
        !s.contains_key("wined3d"),
        "an unsafe token is dropped, never shown"
    );
}

#[test]
fn suggest_falls_back_to_cold_start_only_for_games_not_in_the_table() {
    let fixture = Fixture::new();
    let run = fixture.run(&["suggest", "--json"]);
    let records = run.of_kind("suggestion");

    let cold = by_flag(&records, "200");
    assert_eq!(cold.len(), 1, "{cold:?}");
    let wined3d = &cold["wined3d"];
    assert_eq!(wined3d["tier"], "possible");
    assert_eq!(wined3d["source"], "cold-start");
    assert_eq!(wined3d["p"], 0.25); // the first leaf tests engine, which is unknown locally
    assert_eq!(wined3d["token"], "PROTON_USE_WINED3D=1");

    assert!(
        by_flag(&records, "300").is_empty(),
        "in the table, nothing for amd"
    );
    assert!(
        by_flag(&records, "400").is_empty(),
        "native games get no Proton suggestions"
    );
}

#[test]
fn suggest_marks_what_the_launch_options_already_have() {
    let fixture = Fixture::new();
    set_options(&fixture.user, "100", "-dx11 %command%");
    let run = fixture.run(&["suggest", "--json", "--appid", "100"]);

    let s = by_flag(&run.of_kind("suggestion"), "100");
    assert_eq!(s["arg_dx11"]["blocked_by"], "already-set");
    // what the game already runs with claims its conflict group
    assert_eq!(s["arg_dx12"]["blocked_by"], "conflict");
    assert!(run
        .of_kind("suggestion")
        .iter()
        .all(|r| r["appid"] == "100"));
}

#[test]
fn suggest_skips_excluded_games() {
    let fixture = Fixture::new();
    std::fs::write(&fixture.config, r#"{"exclude": ["100", "200"]}"#).unwrap();
    let run = fixture.run(&["suggest", "--json"]);
    assert!(run.of_kind("suggestion").is_empty(), "{}", run.out);
}

#[test]
fn suggest_reports_stale_and_unusable_data() {
    let fixture = Fixture::new();
    std::fs::write(&fixture.data, fixture_data("2000-01-01").to_string()).unwrap();
    let run = fixture.run(&["suggest", "--json"]);
    assert_eq!(run.result()["data"]["status"], "stale");
    assert!(
        !run.of_kind("suggestion").is_empty(),
        "stale data is still used"
    );

    let mut newer = fixture_data("2099-01-01");
    newer["format"] = json!(2);
    std::fs::write(&fixture.data, newer.to_string()).unwrap();
    let run = fixture.run(&["suggest", "--json"]);
    assert_eq!(run.code, 0);
    assert_eq!(run.result()["data"]["status"], "unsupported");

    std::fs::write(&fixture.data, "{not json").unwrap();
    let run = fixture.run(&["suggest", "--json"]);
    assert_eq!(run.result()["data"]["status"], "invalid");
}

#[test]
fn suggest_prints_a_readable_list() {
    let fixture = Fixture::new();
    let run = fixture.run(&["suggest"]);
    assert_eq!(run.code, 0, "{}", run.err);
    assert!(run.out.contains("Table Game"), "{}", run.out);
    assert!(run.out.contains("--launcher-skip"), "{}", run.out);
    assert!(
        run.out.contains("41 of 58 amd reports since 2024-11"),
        "{}",
        run.out
    );
    assert!(run.out.contains("[gate-vendor]"), "{}", run.out);
    assert!(
        run.out.contains("(for mods: ASI loader / script hook)"),
        "{}",
        run.out
    );
    assert!(
        run.out.contains("guess for a game with no reports"),
        "{}",
        run.out
    );
}

#[test]
fn accept_records_tokens_and_apply_composes_them() {
    let fixture = Fixture::new();
    let run = fixture.run(&["accept", "100", "skip_launcher", "dll_overrides", "--json"]);
    assert_eq!(run.code, 0, "{}{}", run.out, run.err);
    let result = run.result();
    assert_eq!(result["ok"], true);
    assert_eq!(result["added"], json!(["skip_launcher", "dll_overrides"]));

    let config = config_json(&fixture.config);
    assert_eq!(
        config["accepted"]["100"],
        json!([
            {"flag": "skip_launcher", "position": "arg", "token": "--launcher-skip"},
            {"flag": "dll_overrides", "position": "env", "token": "WINEDLLOVERRIDES=dinput8=n,b"}
        ])
    );

    let scan = fixture.run(&["scan", "--json"]);
    let change = scan
        .of_kind("change")
        .into_iter()
        .find(|c| c["appid"] == "100")
        .unwrap();
    assert_eq!(
        change["proposed"],
        "WINEDLLOVERRIDES=dinput8=n,b %command% --launcher-skip"
    );

    let suggest = fixture.run(&["suggest", "--json", "--appid", "100"]);
    let s = by_flag(&suggest.of_kind("suggestion"), "100");
    assert_eq!(s["skip_launcher"]["accepted"], true);
    assert_eq!(s["skip_launcher"]["blocked_by"], Value::Null);
}

#[test]
fn accepting_one_side_of_a_conflict_replaces_the_other() {
    let fixture = Fixture::new();
    assert_eq!(
        fixture.run(&["accept", "100", "arg_dx11", "--json"]).code,
        0
    );
    let run = fixture.run(&["accept", "100", "arg_dx12", "--json"]);

    assert_eq!(run.code, 0, "{}", run.out);
    assert_eq!(run.result()["replaced"], json!(["arg_dx11"]));
    assert_eq!(run.result()["accepted"], json!(["arg_dx12"]));
}

#[test]
fn accept_refuses_and_writes_nothing() {
    let fixture = Fixture::new();
    let run = fixture.run(&[
        "accept",
        "100",
        "skip_launcher",
        "nvapi",
        "gamescope",
        "no_such_flag",
        "--json",
    ]);

    assert_eq!(run.code, 1);
    let result = run.result();
    assert_eq!(result["ok"], false);
    assert_eq!(result["outcome"], "error");
    assert_eq!(
        result["refused"],
        json!([
            {"flag": "nvapi", "reason": "gate-vendor"},
            {"flag": "gamescope", "reason": "needs-local-value"},
            {"flag": "no_such_flag", "reason": "unknown-flag"}
        ])
    );
    assert!(config_json(&fixture.config).get("accepted").is_none());

    let both = fixture.run(&["accept", "100", "arg_dx11", "arg_dx12", "--json"]);
    assert_eq!(
        both.result()["refused"],
        json!([{"flag": "arg_dx12", "reason": "conflict"}])
    );
}

#[test]
fn accept_without_data_is_an_error_naming_the_data_state() {
    let fixture = Fixture::new();
    let run = fixture.run(&[
        "accept",
        "100",
        "skip_launcher",
        "--json",
        "--data",
        "/nonexistent.json",
    ]);
    assert_eq!(run.code, 1);
    assert_eq!(run.result()["data"]["status"], "missing");
}

#[test]
fn accept_remove_drops_flags_and_needs_no_data() {
    let fixture = Fixture::new();
    fixture.run(&["accept", "100", "skip_launcher", "arg_dx11", "--json"]);
    let run = fixture.run(&[
        "accept",
        "100",
        "skip_launcher",
        "--remove",
        "--json",
        "--data",
        "/nonexistent.json",
    ]);

    assert_eq!(run.code, 0, "{}", run.out);
    assert_eq!(run.result()["removed"], json!(["skip_launcher"]));
    assert_eq!(run.result()["accepted"], json!(["arg_dx11"]));
}

#[test]
fn a_corrupt_accepted_key_is_a_config_error() {
    let fixture = Fixture::new();
    std::fs::write(
        &fixture.config,
        r#"{"accepted": {"100": [{"flag": "x", "position": "env", "token": "X=$(id)"}]}}"#,
    )
    .unwrap();
    let run = fixture.run(&["scan", "--json"]);

    assert_eq!(run.code, 1);
    assert_eq!(run.result()["guardrail"], "config-invalid");
}

#[test]
fn every_suggest_and_accept_stream_ends_in_one_result() {
    let fixture = Fixture::new();
    for command in [
        vec!["suggest", "--json"],
        vec!["suggest", "--json", "--appid", "999"],
        vec!["accept", "100", "skip_launcher", "--json"],
        vec!["accept", "100", "nope", "--json"],
        vec!["accept", "100", "nope", "--remove", "--json"],
    ] {
        let run = fixture.run(&command);
        run.result(); // asserts exactly one, and last
    }
}

#[test]
fn local_detection_fills_display_and_core_placeholders() {
    let fixture = Fixture::new();
    let cli = cli_with(
        machine()
            .with_display(2560, 1440, 144)
            .with_cpu("12th Gen Intel(R) Core(TM) i7-12700K", Some("0-15")),
    );
    let run = fixture.run_with(&cli, &["suggest", "--json", "--appid", "100"]);

    let result = run.result();
    assert_eq!(result["local"]["cpu_class"], "intel-hybrid");
    assert_eq!(result["local"]["preferred_cores"], "0-15");
    assert_eq!(
        result["local"]["display"],
        json!({"width": 2560, "height": 1440, "refresh": 144})
    );
    let s = by_flag(&run.of_kind("suggestion"), "100");
    assert_eq!(
        s["gamescope"]["token"],
        "gamescope -f -W 2560 -H 1440 -r 144 --"
    );
    assert_eq!(s["gamescope"]["blocked_by"], Value::Null);
    assert_eq!(s["cpu_affinity"]["token"], "taskset -c 0-15");

    // accept stores the filled tokens, and apply puts the wrappers before
    // %command% in a fixed order
    let accept = fixture.run_with(
        &cli,
        &[
            "accept",
            "100",
            "gamescope",
            "cpu_affinity",
            "skip_launcher",
            "--json",
        ],
    );
    assert_eq!(accept.code, 0, "{}", accept.out);
    let scan = fixture.run_with(&cli, &["scan", "--json"]);
    let change = scan
        .of_kind("change")
        .into_iter()
        .find(|c| c["appid"] == "100")
        .unwrap();
    assert_eq!(
        change["proposed"],
        "taskset -c 0-15 gamescope -f -W 2560 -H 1440 -r 144 -- %command% --launcher-skip"
    );
}

#[test]
fn without_a_detected_display_gamescope_stays_blocked() {
    let fixture = Fixture::new();
    let run = fixture.run(&["suggest", "--json", "--appid", "100"]);
    let s = by_flag(&run.of_kind("suggestion"), "100");
    assert_eq!(s["gamescope"]["blocked_by"], "needs-local-value");
    assert_eq!(s["cpu_affinity"]["blocked_by"], "needs-local-value");
    assert_eq!(run.result()["local"]["display"], Value::Null);
    let accept = fixture.run(&["accept", "100", "gamescope", "--json"]);
    assert_eq!(
        accept.result()["refused"],
        json!([{"flag": "gamescope", "reason": "needs-local-value"}])
    );
}

#[test]
fn a_mod_hook_is_never_offered_for_a_game_with_anti_cheat() {
    let fixture = Fixture::new();
    fixture.game_file("TableGame", "EasyAntiCheat/Settings.json");
    let run = fixture.run(&["suggest", "--json", "--appid", "100"]);

    let s = by_flag(&run.of_kind("suggestion"), "100");
    assert_eq!(s["dll_overrides"]["blocked_by"], "anti-cheat");
    assert_eq!(s["dll_overrides"]["anti_cheat"], "EasyAntiCheat");
    assert_eq!(s["skip_launcher"]["blocked_by"], Value::Null);

    let accept = fixture.run(&["accept", "100", "dll_overrides", "--json"]);
    assert_eq!(
        accept.result()["refused"],
        json!([{"flag": "dll_overrides", "reason": "anti-cheat"}])
    );
}

#[test]
fn cold_start_uses_the_engine_and_cpu_found_locally() {
    let fixture = Fixture::new();
    fixture.game_file("UnknownGame", "bin/engine.dll");
    let mut cli = Cli::new("amd");
    cli.probe =
        FakeProbe::with_vendor("amd").with_cpu("12th Gen Intel(R) Core(TM) i7-12700K", None);
    let run = fixture.run_with(&cli, &["suggest", "--json", "--appid", "200"]);

    let cold = by_flag(&run.of_kind("suggestion"), "200");
    assert_eq!(cold["wined3d"]["p"], 0.4, "the engine leaf now matches");
    assert_eq!(cold["wined3d"]["engine"], "source");
    assert_eq!(cold["openssl_cap"]["source"], "cold-start");
    assert_eq!(
        cold["openssl_cap"]["token"],
        "OPENSSL_ia32cap=\"~0x20000000\""
    );
}

/// The fixture data plus a `mangohud` suggestion for game 100.
fn with_mangohud(fixture: &Fixture) {
    extend_data(
        fixture,
        json!({"mangohud": {"kind": "pref", "position": "wrap", "token": "mangohud", "conflicts": [], "gate": {}}}),
        json!([{"flag": "mangohud", "tier": "popular", "p": 0.3, "used": 4, "reports": 58, "since": "2024-11", "token": "mangohud"}]),
    );
}

fn proposed(fixture: &Fixture, cli: &Cli, appid: &str) -> String {
    let scan = fixture.run_with(cli, &["scan", "--json"]);
    let change = scan
        .of_kind("change")
        .into_iter()
        .find(|c| c["appid"] == appid)
        .unwrap();
    change["proposed"].as_str().unwrap().to_string()
}

#[test]
fn a_wrapper_is_offered_only_when_its_program_is_installed() {
    let fixture = Fixture::new();
    with_mangohud(&fixture);

    // MangoHud is not installed: the option is reported, never offered
    let run = fixture.run(&["suggest", "--json", "--appid", "100"]);
    let s = by_flag(&run.of_kind("suggestion"), "100");
    assert_eq!(s["mangohud"]["blocked_by"], "needs-program");
    assert_eq!(
        s["mangohud"]["requires"],
        json!({"program": "mangohud", "installed": false})
    );
    assert_eq!(s["gamemode"]["blocked_by"], "needs-program");
    assert_eq!(s["gamemode"]["requires"]["program"], "gamemoderun");
    // a wrapper whose program is there says so, whatever else blocks it
    assert_eq!(s["gamescope"]["blocked_by"], "needs-local-value");
    assert_eq!(
        s["gamescope"]["requires"],
        json!({"program": "gamescope", "installed": true})
    );
    // environment and argument options run nothing of their own
    assert_eq!(s["skip_launcher"]["requires"], Value::Null);
    assert_eq!(s["nvapi"]["requires"], Value::Null);

    let human = fixture.run(&["suggest", "--appid", "100"]);
    assert!(
        human
            .out
            .contains("[needs-program: mangohud is not installed]"),
        "{}",
        human.out
    );

    let accept = fixture.run(&["accept", "100", "mangohud", "--json"]);
    assert_eq!(accept.code, 1);
    assert_eq!(
        accept.result()["refused"],
        json!([{"flag": "mangohud", "reason": "needs-program"}])
    );
    assert!(config_json(&fixture.config).get("accepted").is_none());

    // installed: offered, accepted and written
    let installed = cli_with(machine().with_program("mangohud"));
    let run = fixture.run_with(&installed, &["suggest", "--json", "--appid", "100"]);
    let s = by_flag(&run.of_kind("suggestion"), "100");
    assert_eq!(s["mangohud"]["blocked_by"], Value::Null);
    assert_eq!(
        s["mangohud"]["requires"],
        json!({"program": "mangohud", "installed": true})
    );
    let accept = fixture.run_with(&installed, &["accept", "100", "mangohud", "--json"]);
    assert_eq!(accept.code, 0, "{}", accept.out);
    assert_eq!(proposed(&fixture, &installed, "100"), "mangohud %command%");
}

#[test]
fn a_missing_program_is_the_reason_given_before_any_other() {
    let fixture = Fixture::new();
    with_mangohud(&fixture);
    // set by hand, as someone following a ProtonDB report would
    set_options(&fixture.user, "100", "mangohud %command%");
    let nothing_installed = Cli::new("amd");
    let run = fixture.run_with(&nothing_installed, &["suggest", "--json", "--appid", "100"]);

    let s = by_flag(&run.of_kind("suggestion"), "100");
    assert_eq!(
        s["mangohud"]["blocked_by"], "needs-program",
        "not already-set: this is why the game does not start"
    );
    assert_eq!(
        s["gamescope"]["blocked_by"], "needs-program",
        "before the display values it would also need"
    );
    assert_eq!(s["cpu_affinity"]["blocked_by"], "needs-program");
    let accept = fixture.run_with(
        &nothing_installed,
        &["accept", "100", "gamescope", "--json"],
    );
    assert_eq!(
        accept.result()["refused"],
        json!([{"flag": "gamescope", "reason": "needs-program"}])
    );
}

#[test]
fn an_accepted_wrapper_is_left_out_while_its_program_is_missing() {
    let fixture = Fixture::new();
    with_mangohud(&fixture);
    let data = fixture.data.display().to_string();
    let installed = cli_with(machine().with_program("mangohud"));
    assert_eq!(
        fixture
            .run_with(
                &installed,
                &["accept", "100", "mangohud", "skip_launcher", "--json"]
            )
            .code,
        0
    );
    assert_eq!(
        proposed(&fixture, &installed, "100"),
        "mangohud %command% --launcher-skip"
    );
    let doctor = fixture.run_with(&installed, &["doctor", "--json", "--data", &data]);
    assert_eq!(doctor.code, 0, "{}", doctor.out);

    // MangoHud is uninstalled: Steam could not start the game through it, so
    // it is no longer written, and the rest of the options still are
    let missing = cli();
    assert_eq!(
        proposed(&fixture, &missing, "100"),
        "%command% --launcher-skip"
    );
    let run = fixture.run_with(&missing, &["suggest", "--json", "--appid", "100"]);
    let s = by_flag(&run.of_kind("suggestion"), "100");
    assert_eq!(s["mangohud"]["accepted"], true);
    assert_eq!(s["mangohud"]["blocked_by"], "needs-program");
    assert_eq!(s["mangohud"]["requires"]["installed"], false);
    assert_eq!(s["skip_launcher"]["blocked_by"], Value::Null);

    let doctor = fixture.run_with(&missing, &["doctor", "--json", "--data", &data]);
    assert_eq!(doctor.code, 2);
    let findings = doctor.of_kind("finding");
    assert_eq!(findings.len(), 1, "{}", doctor.out);
    assert_eq!(findings[0]["code"], "accepted-not-applying");
    assert_eq!(findings[0]["flag"], "mangohud");
    assert_eq!(findings[0]["blocked_by"], "needs-program");
    let message = findings[0]["message"].as_str().unwrap();
    assert!(
        message.contains("leaves it out of the launch options until `mangohud` is installed"),
        "{message}"
    );
    assert!(!message.contains("still writes"), "{message}");

    // it stays accepted, so installing MangoHud again brings it back
    assert_eq!(
        config_json(&fixture.config)["accepted"]["100"][0]["flag"],
        "mangohud"
    );
    assert_eq!(
        proposed(&fixture, &installed, "100"),
        "mangohud %command% --launcher-skip"
    );
}

/// The fixture data with extra flags and game 100 entries, written in place.
fn extend_data(fixture: &Fixture, flags: Value, entries: Value) {
    let mut data = fixture_data("2099-01-01");
    for (name, spec) in flags.as_object().unwrap() {
        data["flags"][name] = spec.clone();
    }
    let list = data["games"]["100"]["amd"].as_array_mut().unwrap();
    list.extend(entries.as_array().unwrap().iter().cloned());
    std::fs::write(&fixture.data, data.to_string()).unwrap();
}

fn write_file(path: &Path, bytes: &[u8]) {
    std::fs::create_dir_all(path.parent().unwrap()).unwrap();
    std::fs::write(path, bytes).unwrap();
}

fn entry(flag: &str, token: &str) -> Value {
    json!({"flag": flag, "tier": "possible", "p": 0.3, "used": 9, "reports": 58, "since": "2024-11", "token": token})
}

#[test]
fn a_flag_for_a_graphics_api_the_game_lacks_is_blocked() {
    let fixture = Fixture::new();
    let mut data = fixture_data("2099-01-01");
    data["flags"]["arg_dx11"]["gate"] = json!({"api": ["d3d11"]});
    data["flags"]["arg_dx12"]["gate"] = json!({"api": ["d3d12"]});
    std::fs::write(&fixture.data, data.to_string()).unwrap();

    // without Windows binaries to read, the gate does not block
    let run = fixture.run(&["suggest", "--json", "--appid", "100"]);
    let s = by_flag(&run.of_kind("suggestion"), "100");
    assert_eq!(s["arg_dx12"]["blocked_by"], Value::Null);
    assert_eq!(s["arg_dx12"]["graphics_apis"], Value::Null);

    let game = fixture.root.join("steamapps/common/TableGame");
    write_file(&game.join("Game.exe"), b"MZ KERNEL32.dll D3D11.dll");
    let run = fixture.run(&["suggest", "--json", "--appid", "100"]);
    let s = by_flag(&run.of_kind("suggestion"), "100");
    assert_eq!(s["arg_dx12"]["blocked_by"], "gate-api");
    assert_eq!(s["arg_dx12"]["graphics_apis"], json!(["d3d11"]));
    assert_eq!(
        s["arg_dx11"]["blocked_by"],
        Value::Null,
        "no longer in conflict"
    );

    let accept = fixture.run(&["accept", "100", "arg_dx12", "--json"]);
    assert_eq!(
        accept.result()["refused"],
        json!([{"flag": "arg_dx12", "reason": "gate-api"}])
    );
}

/// `appinfo.vdf` (format 28) whose manifests entry gives one game a config
/// and environment.
fn appinfo_v28(appid: &str, config: &str, environment: &str) -> Vec<u8> {
    let mut kv = Vec::new();
    let key = |kv: &mut Vec<u8>, kind: u8, name: &str| {
        kv.push(kind);
        kv.extend(name.as_bytes());
        kv.push(0);
    };
    for name in ["appinfo", "extended", "app_compat_configs", appid] {
        key(&mut kv, 0x00, name);
    }
    for (name, value) in [("config", config), ("environment", environment)] {
        key(&mut kv, 0x01, name);
        kv.extend(value.as_bytes());
        kv.push(0);
    }
    kv.extend([0x08; 5]);
    let mut out = Vec::new();
    out.extend(0x0756_4428u32.to_le_bytes());
    out.extend(1u32.to_le_bytes());
    out.extend(891390u32.to_le_bytes());
    out.extend(((60 + kv.len()) as u32).to_le_bytes());
    out.extend([0u8; 60]);
    out.extend(kv);
    out.extend(0u32.to_le_bytes());
    out
}

#[test]
fn what_proton_or_steam_already_does_or_ignores_is_blocked() {
    let fixture = Fixture::new();
    extend_data(
        &fixture,
        json!({
            "game_drive": {"kind": "fix", "position": "env", "token": "PROTON_SET_GAME_DRIVE=1",
                           "conflicts": [], "gate": {}, "proton_options": [["gamedrive"]]},
            "steamdeck_env": {"kind": "fix", "position": "env", "token": "SteamDeck=1", "conflicts": [], "gate": {}},
            "hdr": {"kind": "pref", "position": "env", "token": "PROTON_ENABLE_HDR=1", "conflicts": [], "gate": {}},
            "half_read": {"kind": "fix", "position": "env", "token": "PROTON_ENABLE_HDR=1 PROTON_SET_GAME_DRIVE=1",
                          "conflicts": [], "gate": {}}
        }),
        json!([
            entry("game_drive", "PROTON_SET_GAME_DRIVE=1"),
            entry("steamdeck_env", "SteamDeck=1"),
            entry("hdr", "PROTON_ENABLE_HDR=1"),
            entry("half_read", "PROTON_ENABLE_HDR=1 PROTON_SET_GAME_DRIVE=1")
        ]),
    );
    // nothing known about Proton 9 or Steam yet: nothing blocked
    let run = fixture.run(&["suggest", "--json", "--appid", "100"]);
    let s = by_flag(&run.of_kind("suggestion"), "100");
    for flag in ["game_drive", "steamdeck_env", "hdr"] {
        assert_eq!(s[flag]["blocked_by"], Value::Null, "{flag}");
    }

    // game 100 runs proton_9, whose script turns on gamedrive for it and
    // never reads PROTON_ENABLE_HDR; Steam sets SteamDeck=1 for it
    let script = "import os\n\
                  def default_compat_config():\n    ret = set()\n    appid = os.environ[\"SteamAppId\"]\n\
                  \x20   if appid in [\n            \"100\",\n            ]:\n        ret.add(\"gamedrive\")\n    return ret\n\
                  \n\
                  class Session:\n    def init(self):\n        self.check_environment(\"PROTON_SET_GAME_DRIVE\", \"gamedrive\")\n";
    write_file(
        &fixture.root.join("steamapps/common/Proton 9.0/proton"),
        script.as_bytes(),
    );
    write_file(
        &fixture.root.join("appcache/appinfo.vdf"),
        &appinfo_v28("100", "noesync", "SteamDeck=1"),
    );
    let run = fixture.run(&["suggest", "--json", "--appid", "100"]);
    let s = by_flag(&run.of_kind("suggestion"), "100");
    assert_eq!(s["game_drive"]["blocked_by"], "proton-applies");
    assert_eq!(s["steamdeck_env"]["blocked_by"], "proton-applies");
    assert_eq!(s["hdr"]["blocked_by"], "proton-ignores");
    assert_eq!(
        s["half_read"]["blocked_by"],
        Value::Null,
        "one word still acts"
    );
    assert_eq!(s["skip_launcher"]["blocked_by"], Value::Null);

    let accept = fixture.run(&["accept", "100", "hdr", "game_drive", "--json"]);
    assert_eq!(
        accept.result()["refused"],
        json!([
            {"flag": "hdr", "reason": "proton-ignores"},
            {"flag": "game_drive", "reason": "proton-applies"}
        ])
    );
}

#[test]
fn an_accepted_flag_the_data_no_longer_lists_is_still_reported() {
    let fixture = Fixture::new();
    assert_eq!(
        fixture
            .run(&["accept", "100", "skip_launcher", "--json"])
            .code,
        0
    );
    let mut data = fixture_data("2099-01-01");
    data["games"]["100"]["amd"]
        .as_array_mut()
        .unwrap()
        .retain(|e| e["flag"] != "skip_launcher");
    std::fs::write(&fixture.data, data.to_string()).unwrap();

    let run = fixture.run(&["suggest", "--json", "--appid", "100"]);
    let records = run.of_kind("suggestion");
    let s = by_flag(&records, "100");
    let kept = &s["skip_launcher"];
    assert_eq!(kept["source"], "accepted");
    assert_eq!(kept["tier"], Value::Null);
    assert_eq!(kept["accepted"], true);
    assert_eq!(kept["blocked_by"], Value::Null);
    assert_eq!(kept["token"], "--launcher-skip");
    assert_eq!(
        records[0]["flag"], "skip_launcher",
        "the user's own choices sort first"
    );

    let human = fixture.run(&["suggest", "--appid", "100"]);
    assert!(
        human.out.contains("the data no longer lists it"),
        "{}",
        human.out
    );
}

/// A Proton folder whose `proton` script reads only `names`.
fn proton_build(dir: &Path, names: &[&str]) {
    let reads: String = names
        .iter()
        .map(|n| format!("        self.check_environment(\"{n}\", \"x\")\n"))
        .collect();
    let script = format!("def default_compat_config():\n    ret = set()\n    return ret\n\nclass S:\n    def f(self):\n{reads}");
    write_file(&dir.join("proton"), script.as_bytes());
}

#[test]
fn an_accepted_flag_that_stops_applying_is_kept_and_flagged() {
    let fixture = Fixture::new();
    extend_data(
        &fixture,
        json!({"hdr": {"kind": "pref", "position": "env", "token": "PROTON_ENABLE_HDR=1", "conflicts": [], "gate": {}}}),
        json!([entry("hdr", "PROTON_ENABLE_HDR=1")]),
    );
    let data = fixture.data.display().to_string();
    assert_eq!(fixture.run(&["accept", "100", "hdr", "--json"]).code, 0);
    let doctor = fixture.run(&["doctor", "--json", "--data", &data]);
    assert_eq!(doctor.code, 0, "applies so far: {}", doctor.out);

    // game 100's Proton 9 turns out not to read the setting; a GE build does
    proton_build(
        &fixture.root.join("steamapps/common/Proton 9.0"),
        &["PROTON_SET_GAME_DRIVE"],
    );
    proton_build(
        &fixture.root.join("compatibilitytools.d/GE-Proton-Test"),
        &["PROTON_ENABLE_HDR"],
    );
    let run = fixture.run(&["suggest", "--json", "--appid", "100"]);
    let s = by_flag(&run.of_kind("suggestion"), "100");
    assert_eq!(s["hdr"]["accepted"], true);
    assert_eq!(s["hdr"]["blocked_by"], "proton-ignores");
    assert_eq!(s["hdr"]["works_with"], json!(["GE-Proton-Test"]));
    assert_eq!(s["skip_launcher"].get("works_with"), Some(&Value::Null));

    // still written: keeping it is the user's call
    let scan = fixture.run(&["scan", "--json"]);
    let change = scan
        .of_kind("change")
        .into_iter()
        .find(|c| c["appid"] == "100")
        .unwrap();
    assert!(
        change["proposed"]
            .as_str()
            .unwrap()
            .contains("PROTON_ENABLE_HDR=1"),
        "{change}"
    );

    let doctor = fixture.run(&["doctor", "--json", "--data", &data]);
    assert_eq!(doctor.code, 2);
    let findings = doctor.of_kind("finding");
    assert_eq!(findings.len(), 1, "{}", doctor.out);
    let finding = &findings[0];
    assert_eq!(finding["code"], "accepted-not-applying");
    assert_eq!(finding["appid"], "100");
    assert_eq!(finding["flag"], "hdr");
    assert_eq!(finding["blocked_by"], "proton-ignores");
    assert_eq!(finding["fixable"], false);
    assert!(finding["message"]
        .as_str()
        .unwrap()
        .contains("GE-Proton-Test"));
    assert_eq!(
        doctor.result()["message"],
        "nothing here can be repaired automatically; see each finding"
    );
    // --fix has nothing to repair, so it removes nothing and says so
    let fix = fixture.run(&["doctor", "--json", "--fix", "--data", &data]);
    assert_eq!(fix.code, 2);
    assert_eq!(fix.result()["fixed"], 0);

    let quick = fixture.run(&["doctor", "--json", "--install-only", "--data", &data]);
    assert_eq!(quick.code, 0);
    assert!(quick.of_kind("finding").is_empty());

    let human = fixture.run(&["suggest", "--appid", "100"]);
    assert!(
        human
            .out
            .contains("[proton-ignores; works with GE-Proton-Test]"),
        "{}",
        human.out
    );
}

#[test]
fn doctor_reports_a_corrupt_config_as_a_finding() {
    let fixture = Fixture::new();
    std::fs::write(&fixture.config, "{not json").unwrap();
    let run = fixture.run(&["doctor", "--json"]);
    assert_eq!(run.code, 2);
    assert_eq!(run.of_kind("finding")[0]["code"], "config-invalid");
}

/// Give an installed game's manifest a build id, as Steam does on each update.
fn set_build(fixture: &Fixture, appid: &str, installdir: &str, build: &str) {
    let path = fixture
        .root
        .join(format!("steamapps/appmanifest_{appid}.acf"));
    std::fs::write(
        path,
        format!(
            "\"AppState\"\n{{\n\t\"appid\"\t\t\"{appid}\"\n\t\"name\"\t\t\"Table Game\"\n\
             \t\"installdir\"\t\t\"{installdir}\"\n\t\"buildid\"\t\t\"{build}\"\n}}\n"
        ),
    )
    .unwrap();
}

#[test]
fn an_accepted_flag_is_pointed_out_after_the_game_updates() {
    let fixture = Fixture::new();
    set_build(&fixture, "100", "TableGame", "26986021");
    assert_eq!(
        fixture
            .run(&["accept", "100", "skip_launcher", "--json"])
            .code,
        0
    );
    let config = config_json(&fixture.config);
    assert_eq!(config["accepted"]["100"][0]["build"], "26986021");

    let s = by_flag(
        &fixture
            .run(&["suggest", "--json", "--appid", "100"])
            .of_kind("suggestion"),
        "100",
    );
    assert_eq!(s["skip_launcher"]["game_updated"], false);
    assert_eq!(s["arg_dx12"]["game_updated"], false, "not accepted");

    set_build(&fixture, "100", "TableGame", "27000000");
    let s = by_flag(
        &fixture
            .run(&["suggest", "--json", "--appid", "100"])
            .of_kind("suggestion"),
        "100",
    );
    assert_eq!(s["skip_launcher"]["game_updated"], true);
    assert_eq!(s["skip_launcher"]["accepted"], true);
    assert_eq!(
        s["skip_launcher"]["blocked_by"],
        Value::Null,
        "an update is not a block"
    );
    let human = fixture.run(&["suggest", "--appid", "100"]);
    assert!(
        human.out.contains("[accepted; the game has updated since]"),
        "{}",
        human.out
    );

    // accepting again confirms it for the new build
    let again = fixture.run(&["accept", "100", "skip_launcher", "--json"]);
    assert_eq!(again.code, 0, "{}", again.out);
    assert_eq!(
        config_json(&fixture.config)["accepted"]["100"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
    assert_eq!(
        config_json(&fixture.config)["accepted"]["100"][0]["build"],
        "27000000"
    );
    let s = by_flag(
        &fixture
            .run(&["suggest", "--json", "--appid", "100"])
            .of_kind("suggestion"),
        "100",
    );
    assert_eq!(s["skip_launcher"]["game_updated"], false);
}

#[test]
fn a_malformed_build_in_accepted_is_a_config_error() {
    let fixture = Fixture::new();
    std::fs::write(
        &fixture.config,
        r#"{"accepted": {"100": [{"flag": "skip_launcher", "position": "arg", "token": "--launcher-skip", "build": "1; rm"}]}}"#,
    )
    .unwrap();
    let run = fixture.run(&["suggest", "--json"]);
    assert_ne!(run.code, 0);
    assert_eq!(run.result()["guardrail"], "config-invalid");
}

#[test]
fn suggest_and_doctor_never_create_the_config() {
    let fixture = Fixture::new();
    assert!(!fixture.config.exists());
    let run = fixture.run(&["suggest", "--json"]);
    assert_eq!(run.result()["outcome"], "ok", "{}", run.out);
    let data = fixture.data.display().to_string();
    fixture.run(&["doctor", "--json", "--data", &data]);
    assert!(
        !fixture.config.exists(),
        "a report must not write a default config"
    );
    // accept is the write: it creates the documented default around its entry
    assert_eq!(
        fixture
            .run(&["accept", "100", "skip_launcher", "--json"])
            .code,
        0
    );
    assert!(config_json(&fixture.config)["accepted"]["100"].is_array());
}

/// The fixture's data with Proton-bucket rows for game 100 on amd.
fn with_proton_rows(fixture: &Fixture) {
    let mut data = fixture_data("2099-01-01");
    data["proton_buckets"] = json!(["experimental", "ge10"]);
    data["by_proton"] = json!({"100": {"amd": {
        "ge10": [
            {"flag": "arg_dx11", "tier": "likely", "p": 0.6, "used": 7, "reports": 58, "since": "2024-11", "token": "-dx11"}
        ],
        "experimental": []
    }}});
    std::fs::write(&fixture.data, data.to_string()).unwrap();
}

#[test]
fn a_game_on_a_proton_bucket_gets_that_buckets_rows() {
    let fixture = Fixture::new();
    with_proton_rows(&fixture);
    let flags_for = |tool: &str| {
        make_compat_mapping(&fixture.root, &[("100", tool)]);
        let run = fixture.run(&["suggest", "--json", "--appid", "100"]);
        assert_eq!(run.result()["outcome"], "ok", "{}", run.out);
        by_flag(&run.of_kind("suggestion"), "100")
    };

    let official = flags_for("proton_9");
    assert_eq!(official["arg_dx11"]["tier"], "possible", "the default rows");
    assert!(official.contains_key("skip_launcher"));

    // the bucket's fix entries, and the default row's popular ones
    let ge = flags_for("GE-Proton10-34");
    assert_eq!(
        ge.keys().collect::<Vec<_>>(),
        vec!["arg_dx11", "gamemode", "ntsync"],
        "{ge:?}"
    );
    assert_eq!(ge["arg_dx11"]["tier"], "likely");
    assert_eq!(ge["arg_dx11"]["source"], "table");
    assert_eq!(ge["gamemode"]["tier"], "popular");

    // a GE major the table did not score falls back to the default rows
    let older_ge = flags_for("GE-Proton9-27");
    assert_eq!(older_ge["arg_dx11"]["tier"], "possible");

    // an empty bucket list means no fix for this Proton, not "use the default"
    let experimental = flags_for("proton_experimental");
    assert_eq!(
        experimental.keys().collect::<Vec<_>>(),
        vec!["gamemode", "ntsync"]
    );
}

#[test]
fn accepting_on_a_proton_bucket_uses_its_rows() {
    let fixture = Fixture::new();
    with_proton_rows(&fixture);
    make_compat_mapping(&fixture.root, &[("100", "proton_experimental")]);
    // the bucket lists nothing; the token still comes from the default rows
    let run = fixture.run(&["accept", "100", "skip_launcher", "--json"]);
    assert_eq!(run.code, 0, "{}", run.out);
    assert_eq!(
        config_json(&fixture.config)["accepted"]["100"][0]["token"],
        "--launcher-skip"
    );
    // and the accepted flag is still reported for the bucket
    let s = by_flag(
        &fixture
            .run(&["suggest", "--json", "--appid", "100"])
            .of_kind("suggestion"),
        "100",
    );
    assert_eq!(s["skip_launcher"]["accepted"], true);
    assert_eq!(s["skip_launcher"]["source"], "accepted");
}

#[test]
fn a_malformed_by_proton_makes_the_data_invalid() {
    let fixture = Fixture::new();
    let mut data = fixture_data("2099-01-01");
    data["by_proton"] = json!([]);
    std::fs::write(&fixture.data, data.to_string()).unwrap();
    let run = fixture.run(&["suggest", "--json"]);
    assert_eq!(run.result()["data"]["status"], "invalid");
}
