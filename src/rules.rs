//! Rules engine: SystemProfile + Game -> launch options string.
//!
//! The baseline is derived from the local machine (GPU vendor, session type,
//! installed tools, Proton vs native) rather than copied from community sites:
//! ProtonDB-style recommendations are submitted from *different* hardware, so
//! they belong in the per-appid `overrides` config, applied by the user's own
//! judgement. Built-in rules stay conservative - a wrong option can break a
//! game, and an option that helps elsewhere can hurt here.

use std::fmt;
use std::path::{Path, PathBuf};

use serde_json::{Map, Value};

use crate::steam::{Game, Runtime};
use crate::suggest::{self, Position};
use crate::sysinfo::SystemProfile;

/// Written into every generated config file. This is what a user reads when
/// they open it, so it is the documentation as much as the code is.
const DOC: &str = concat!(
    "Edit and save; next run picks it up. gpu_vendor: force nvidia/amd/intel ",
    "when autodetection fails ('' = autodetect); set it with `steamtrain setup`. ",
    "enable_* toggle built-in rules. ",
    "overrides: map of appid -> launch options used verbatim; the string ",
    "'{auto}' inside an override expands to the generated baseline. ",
    "exclude: list of appids this tool must never touch. ",
    "accepted (written by `steamtrain accept`): per-appid suggestions added ",
    "to the generated options. ",
    "Find per-game tips on protondb.com, but remember they come from other ",
    "people's hardware - put the ones you trust in overrides."
);

pub fn default_config_path() -> PathBuf {
    crate::home().join(".config/steamtrain/config.json")
}

/// Key order here is the key order of a freshly written config.json.
pub fn default_config() -> Map<String, Value> {
    let mut map = Map::new();
    map.insert("_doc".to_string(), Value::from(DOC));
    map.insert("gpu_vendor".to_string(), Value::from(""));
    map.insert("enable_gamemode".to_string(), Value::from(true));
    map.insert("enable_mangohud".to_string(), Value::from(false));
    map.insert("enable_nvapi".to_string(), Value::from(true));
    map.insert(
        "enable_shader_cache_skip_cleanup".to_string(),
        Value::from(true),
    );
    map.insert("enable_mesa_glthread".to_string(), Value::from(true));
    map.insert("enable_proton_wayland".to_string(), Value::from(false));
    map.insert("overrides".to_string(), Value::Object(Map::new()));
    map.insert("exclude".to_string(), Value::Array(Vec::new()));
    map
}

/// Config file exists but cannot be used.
#[derive(Debug)]
pub struct ConfigError(String);

impl fmt::Display for ConfigError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}", self.0)
    }
}

impl std::error::Error for ConfigError {}

/// Python truthiness, which is what the `enable_*` checks used. A user who
/// writes `"enable_gamemode": 1` gets the behaviour they expected.
fn truthy(value: &Value) -> bool {
    match value {
        Value::Bool(flag) => *flag,
        Value::Number(number) => number.as_f64().is_some_and(|value| value != 0.0),
        Value::String(text) => !text.is_empty(),
        Value::Array(items) => !items.is_empty(),
        Value::Object(map) => !map.is_empty(),
        Value::Null => false,
    }
}

/// Python's `str()` for the JSON types that can appear in `exclude`.
fn value_to_string(value: &Value) -> String {
    match value {
        Value::String(text) => text.clone(),
        Value::Bool(true) => "True".to_string(),
        Value::Bool(false) => "False".to_string(),
        Value::Null => "None".to_string(),
        other => other.to_string(),
    }
}

/// The merged configuration: defaults, with the file's keys laid over them.
///
/// The whole map is kept rather than a struct of known fields, because
/// `save_override` and `save_gpu_vendor` write the file back and must not drop
/// a key some future version - or the user - put there.
#[derive(Debug, Clone)]
pub struct Config {
    data: Map<String, Value>,
}

impl Config {
    pub fn from_map(data: Map<String, Value>) -> Self {
        Config { data }
    }

    /// Defaults with `value`'s keys laid over them. The shape `load_config`
    /// produces, and the convenient one for tests that care about one key.
    pub fn from_value(value: Value) -> Option<Self> {
        let object = value.as_object()?;
        let mut data = default_config();
        for (key, item) in object {
            data.insert(key.clone(), item.clone());
        }
        Some(Config { data })
    }

    pub fn defaults() -> Self {
        Config {
            data: default_config(),
        }
    }

    pub fn as_map(&self) -> &Map<String, Value> {
        &self.data
    }

    /// The raw `gpu_vendor` value, before normalisation. A falsy value reads as
    /// empty, which is what `str(raw or "")` did; the CLI trims and lowercases
    /// it, and warns when what is left is not a vendor it knows.
    pub fn gpu_vendor_raw(&self) -> String {
        match self.data.get("gpu_vendor") {
            Some(value) if truthy(value) => value_to_string(value),
            _ => String::new(),
        }
    }

    pub fn flag(&self, key: &str) -> bool {
        self.data.get(key).is_some_and(truthy)
    }

    /// Suggestions accepted for a game (`steamtrain accept`), as (flag,
    /// position, token). `load_config` has already refused a malformed or
    /// unsafe entry; anything that still fails the token grammar here (a
    /// config built in memory) is skipped, never composed.
    pub fn accepted_for(&self, appid: &str) -> Vec<Accepted> {
        let Some(Value::Array(items)) = self
            .data
            .get("accepted")
            .and_then(Value::as_object)
            .and_then(|map| map.get(appid))
        else {
            return Vec::new();
        };
        items.iter().filter_map(Accepted::from_value).collect()
    }

    /// True when any game has an accepted suggestion.
    pub fn has_accepted(&self) -> bool {
        self.data
            .get("accepted")
            .and_then(Value::as_object)
            .is_some_and(|map| {
                map.values()
                    .any(|v| v.as_array().is_some_and(|a| !a.is_empty()))
            })
    }

    pub fn override_for(&self, appid: &str) -> Option<&str> {
        self.data
            .get("overrides")?
            .as_object()?
            .get(appid)?
            .as_str()
    }

    /// Excluded appids, stringified: a config written with JSON numbers has to
    /// match appids, which are strings everywhere else.
    pub fn exclude(&self) -> Vec<String> {
        match self.data.get("exclude") {
            Some(Value::Array(items)) => items.iter().map(value_to_string).collect(),
            _ => Vec::new(),
        }
    }
}

/// One accepted suggestion, as config.json stores it.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Accepted {
    pub flag: String,
    pub position: Position,
    pub token: String,
    /// The game's build when this was accepted, if known: a later build means
    /// the game has updated since, and the user may want to check it again.
    pub build: Option<String>,
}

impl Accepted {
    fn from_value(value: &Value) -> Option<Accepted> {
        let position = Position::parse(value.get("position")?.as_str()?)?;
        let token = value.get("token")?.as_str()?;
        if !suggest::safe_token(position, token) || token.contains('{') {
            return None;
        }
        let build = match value.get("build") {
            None => None,
            Some(Value::String(b)) if !b.is_empty() && b.bytes().all(|c| c.is_ascii_digit()) => {
                Some(b.clone())
            }
            Some(_) => return None,
        };
        Some(Accepted {
            flag: value.get("flag")?.as_str()?.to_string(),
            position,
            token: token.to_string(),
            build,
        })
    }

    pub fn to_value(&self) -> Value {
        let mut map = Map::new();
        map.insert("flag".to_string(), Value::from(self.flag.as_str()));
        map.insert("position".to_string(), Value::from(self.position.as_str()));
        map.insert("token".to_string(), Value::from(self.token.as_str()));
        if let Some(build) = &self.build {
            map.insert("build".to_string(), Value::from(build.as_str()));
        }
        Value::Object(map)
    }
}

/// A malformed `accepted` is a hard error, like any corrupt config: these
/// tokens go into a command Steam runs through a shell.
fn check_accepted(path: &Path, data: &Map<String, Value>) -> Result<(), ConfigError> {
    let Some(accepted) = data.get("accepted") else {
        return Ok(());
    };
    let bad = |what: String| {
        Err(ConfigError(format!(
            "invalid config in {}: {what}. Fix the file, or remove the \
             'accepted' key to drop every accepted suggestion.",
            path.display()
        )))
    };
    let Some(games) = accepted.as_object() else {
        return bad(format!(
            "'accepted' must be an object, not {}",
            type_name(accepted)
        ));
    };
    for (appid, items) in games {
        let Some(items) = items.as_array() else {
            return bad(format!("accepted[{appid}] must be a list"));
        };
        for item in items {
            if Accepted::from_value(item).is_none() {
                return bad(format!(
                    "accepted[{appid}] has an entry that is not a safe \
                     {{flag, position, token[, build]}}: {item}"
                ));
            }
        }
    }
    Ok(())
}

fn type_name(value: &Value) -> &'static str {
    // Python's type(...).__name__, because the message was written for it.
    match value {
        Value::Null => "NoneType",
        Value::Bool(_) => "bool",
        Value::Number(number) => {
            if number.is_f64() {
                "float"
            } else {
                "int"
            }
        }
        Value::String(_) => "str",
        Value::Array(_) => "list",
        Value::Object(_) => "dict",
    }
}

fn read_json(path: &Path) -> Result<Map<String, Value>, ConfigError> {
    let text = std::fs::read_to_string(path).map_err(|err| {
        ConfigError(format!(
            "cannot read {}: {err}. Fix the file, or delete it to regenerate \
             defaults.",
            path.display()
        ))
    })?;
    let value: Value = serde_json::from_str(&text).map_err(|err| {
        ConfigError(format!(
            "invalid JSON in {}: {err}. Fix the file, or delete it to \
             regenerate defaults.",
            path.display()
        ))
    })?;
    match value {
        Value::Object(map) => Ok(map),
        other => Err(ConfigError(format!(
            "invalid config in {}: top level must be a JSON object, not {}. \
             Fix the file, or delete it to regenerate defaults.",
            path.display(),
            type_name(&other)
        ))),
    }
}

fn write_json(path: &Path, data: &Map<String, Value>) -> Result<(), ConfigError> {
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent)
            .map_err(|err| ConfigError(format!("cannot create {}: {err}", parent.display())))?;
    }
    let mut text = serde_json::to_string_pretty(&Value::Object(data.clone()))
        .map_err(|err| ConfigError(format!("cannot serialize config: {err}")))?;
    text.push('\n');
    std::fs::write(path, text)
        .map_err(|err| ConfigError(format!("cannot write {}: {err}", path.display())))
}

/// Load config, creating a documented default file on first run.
pub fn load_config(path: &Path) -> Result<Config, ConfigError> {
    if !path.is_file() {
        write_json(path, &default_config())?;
    }
    read_config(path)
}

/// Load config without writing anything: a missing file means the defaults.
/// For commands that only report, like `suggest` and `doctor`.
pub fn read_config(path: &Path) -> Result<Config, ConfigError> {
    if !path.exists() {
        return Ok(Config {
            data: default_config(),
        });
    }
    let mut data = default_config();
    for (key, value) in read_json(path)? {
        data.insert(key, value);
    }
    check_accepted(path, &data)?;
    Ok(Config { data })
}

/// The hardware baseline as (environment, wrappers), before `%command%`.
fn baseline_parts(
    game: &Game,
    profile: &SystemProfile,
    config: &Config,
) -> (Vec<String>, Vec<String>) {
    let mut env: Vec<&str> = Vec::new();
    let proton = game.runtime == Runtime::Proton;
    let nvidia = profile.gpu_vendor == "nvidia";
    let mesa = profile.gpu_vendor == "amd" || profile.gpu_vendor == "intel";

    if proton && nvidia && config.flag("enable_nvapi") {
        env.push("PROTON_ENABLE_NVAPI=1");
    }
    if proton && profile.session == "wayland" && config.flag("enable_proton_wayland") {
        env.push("PROTON_ENABLE_WAYLAND=1");
    }
    if nvidia && config.flag("enable_shader_cache_skip_cleanup") {
        env.push("__GL_SHADER_DISK_CACHE_SKIP_CLEANUP=1");
    }
    if !proton && mesa && config.flag("enable_mesa_glthread") {
        env.push("mesa_glthread=true");
    }

    let mut wrappers: Vec<&str> = Vec::new();
    if profile.has_gamemode && config.flag("enable_gamemode") {
        wrappers.push("gamemoderun");
    }
    if profile.has_mangohud && config.flag("enable_mangohud") {
        wrappers.push("mangohud");
    }
    let owned = |items: Vec<&str>| items.into_iter().map(str::to_string).collect();
    (owned(env), owned(wrappers))
}

/// The variable names a canonical env token assigns.
fn env_names(token: &str) -> Vec<String> {
    shlex::split(token)
        .unwrap_or_default()
        .iter()
        .filter_map(|word| word.split_once('=').map(|(name, _)| name.to_string()))
        .collect()
}

/// Steam runs launch options through a shell, so the order is fixed:
/// environment, then wrappers (in `suggest::WRAPPERS` order), then
/// `%command%`, then game arguments. An accepted assignment replaces the
/// baseline's assignment of the same variable rather than repeating it, and
/// an accepted wrapper is written only while its program is installed.
fn compose(game: &Game, profile: &SystemProfile, config: &Config) -> String {
    let (mut env, mut wrappers) = baseline_parts(game, profile, config);
    let mut args: Vec<String> = Vec::new();
    for accepted in config.accepted_for(&game.appid) {
        let target = match accepted.position {
            Position::Env => {
                let names = env_names(&accepted.token);
                env.retain(|part| !env_names(part).iter().any(|n| names.contains(n)));
                &mut env
            }
            Position::Wrap => {
                // Steam starts the game through every wrapper, so one whose
                // program is missing would stop the game from starting. It
                // stays accepted and is left out until the program is
                // installed, as the baseline leaves out its own wrappers.
                let installed = suggest::wrapper_program(&accepted.token)
                    .is_some_and(|program| profile.has_program(program));
                if !installed {
                    continue;
                }
                &mut wrappers
            }
            Position::Arg => &mut args,
        };
        if !target.contains(&accepted.token) {
            target.push(accepted.token);
        }
    }
    let rank = |w: &String| suggest::wrapper_rank(w).unwrap_or(suggest::WRAPPERS.len());
    wrappers.sort_by_key(rank); // stable: unknown wrappers keep their order, last

    let mut parts = env;
    parts.extend(wrappers);
    parts.push("%command%".to_string());
    parts.extend(args);
    parts.join(" ")
}

/// The generated launch options for a game - the hardware baseline plus any
/// accepted suggestions. This is what `{auto}` expands to.
pub fn baseline(game: &Game, profile: &SystemProfile, config: &Config) -> String {
    compose(game, profile, config)
}

/// Launch options for one game, or None if the game is excluded.
pub fn build_options(game: &Game, profile: &SystemProfile, config: &Config) -> Option<String> {
    if config.exclude().contains(&game.appid) {
        return None;
    }
    let base = compose(game, profile, config);
    match config.override_for(&game.appid) {
        Some(value) => Some(value.replace("{auto}", &base)),
        None => Some(base),
    }
}

/// Merge overrides[appid]=value into the config file, preserving everything else.
pub fn save_override(path: &Path, appid: &str, value: &str) -> Result<(), ConfigError> {
    load_config(path)?; // create the documented default file if it is not there yet
    let mut data = read_json(path)?;
    let entry = data
        .entry("overrides".to_string())
        .or_insert_with(|| Value::Object(Map::new()));
    if !entry.is_object() {
        *entry = Value::Object(Map::new());
    }
    entry
        .as_object_mut()
        .expect("coerced to an object above")
        .insert(appid.to_string(), Value::from(value));
    write_json(path, &data)
}

/// Replace accepted[appid] in the config file with `items`, preserving
/// everything else. An empty list removes the game's key.
pub fn save_accepted(path: &Path, appid: &str, items: &[Accepted]) -> Result<(), ConfigError> {
    load_config(path)?; // also refuses a file whose `accepted` is already corrupt
    let mut data = read_json(path)?;
    let entry = data
        .entry("accepted".to_string())
        .or_insert_with(|| Value::Object(Map::new()));
    let map = entry
        .as_object_mut()
        .expect("load_config checked that accepted is an object");
    if items.is_empty() {
        map.remove(appid);
    } else {
        map.insert(
            appid.to_string(),
            Value::Array(items.iter().map(Accepted::to_value).collect()),
        );
    }
    write_json(path, &data)
}

/// Merge gpu_vendor=vendor into the config file, preserving everything else.
pub fn save_gpu_vendor(path: &Path, vendor: &str) -> Result<(), ConfigError> {
    load_config(path)?;
    let mut data = read_json(path)?;
    data.insert("gpu_vendor".to_string(), Value::from(vendor));
    write_json(path, &data)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_default_config_keys_are_in_a_fixed_order() {
        let config = default_config();
        let keys: Vec<&str> = config.keys().map(String::as_str).collect();
        assert_eq!(
            keys,
            vec![
                "_doc",
                "gpu_vendor",
                "enable_gamemode",
                "enable_mangohud",
                "enable_nvapi",
                "enable_shader_cache_skip_cleanup",
                "enable_mesa_glthread",
                "enable_proton_wayland",
                "overrides",
                "exclude",
            ]
        );
    }

    #[test]
    fn flags_follow_python_truthiness() {
        let config = Config::from_value(serde_json::json!({
            "enable_gamemode": 1,
            "enable_mangohud": 0,
            "enable_nvapi": "",
        }))
        .unwrap();
        assert!(config.flag("enable_gamemode"));
        assert!(!config.flag("enable_mangohud"));
        assert!(!config.flag("enable_nvapi"));
        assert!(!config.flag("no_such_key"));
    }

    #[test]
    fn a_falsy_gpu_vendor_reads_as_unset() {
        let config = Config::from_value(serde_json::json!({ "gpu_vendor": null })).unwrap();
        assert_eq!(config.gpu_vendor_raw(), "");
    }
}
