//! Closed vocabulary of machine-readable codes for the --json output mode.
//!
//! Clients switch on these constants. Every code may be accompanied by a
//! human-readable `message`, but the message is for display only: it is not
//! stable and must never be parsed. Adding a code here is additive; renaming
//! one is a wire-format break and needs a `jsonio::VERSION` bump.

/// Run-level guardrails: why a whole invocation declined to act. Each names the
/// condition ("steam-running"), never the consequence ("cannot-write").
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Guardrail {
    SteamRunning,
    NoSteamRoot,
    ConfigInvalid,
    NoSystemdSession,
    LegacyInstallShadowing,
    /// A `doctor` finding, never a refusal: an accepted suggestion that no
    /// longer applies on this machine. It is still written.
    AcceptedNotApplying,
}

impl Guardrail {
    pub fn as_str(&self) -> &'static str {
        match self {
            Guardrail::SteamRunning => "steam-running",
            Guardrail::NoSteamRoot => "no-steam-root",
            Guardrail::ConfigInvalid => "config-invalid",
            Guardrail::NoSystemdSession => "no-systemd-session",
            Guardrail::LegacyInstallShadowing => "legacy-install-shadowing",
            Guardrail::AcceptedNotApplying => "accepted-not-applying",
        }
    }
}

/// Change-level actions: what happened to one (user, appid) pair. These mirror
/// `apply::Change.action` exactly, plus `Excluded`, which the planner never
/// produces because excluded games are dropped before planning - the JSON layer
/// re-introduces them so a client can show the exclusion is being honoured.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum Action {
    Set,
    SkipUserSet,
    SkipUnchanged,
    Excluded,
}

impl Action {
    pub fn as_str(&self) -> &'static str {
        match self {
            Action::Set => "set",
            Action::SkipUserSet => "skip-user-set",
            Action::SkipUnchanged => "skip-unchanged",
            Action::Excluded => "excluded",
        }
    }

    /// Every action, in the order the `counts` object is keyed. A client reads
    /// counts for actions that did not occur as zero rather than as absent, so
    /// the full set is always emitted.
    pub const ALL: [Action; 4] = [
        Action::Set,
        Action::SkipUserSet,
        Action::SkipUnchanged,
        Action::Excluded,
    ];
}

/// Run outcomes, carried on the final `result` record.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Outcome {
    /// Ran to completion; see counts for what it did.
    Ok,
    /// A guardrail declined the write; exit status is still 0.
    Blocked,
    /// Something actually went wrong.
    Error,
}

impl Outcome {
    pub fn as_str(&self) -> &'static str {
        match self {
            Outcome::Ok => "ok",
            Outcome::Blocked => "blocked",
            Outcome::Error => "error",
        }
    }
}

/// Suggestion tiers, carried on `suggestion` records (ml/DESIGN.md §3). Assigned
/// offline by the data package; the Core never re-derives them.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub enum Tier {
    /// A fix the data is confident about; the window pre-ticks it.
    Likely,
    /// A fix with weaker evidence, or any cold-start guess; never pre-ticked.
    Possible,
    /// A performance or habit flag common on this hardware; never applied by itself.
    Popular,
}

impl Tier {
    pub fn as_str(&self) -> &'static str {
        match self {
            Tier::Likely => "likely",
            Tier::Possible => "possible",
            Tier::Popular => "popular",
        }
    }

    pub fn parse(text: &str) -> Option<Tier> {
        Tier::ALL.into_iter().find(|tier| tier.as_str() == text)
    }

    pub const ALL: [Tier; 3] = [Tier::Likely, Tier::Possible, Tier::Popular];
}

/// Why a suggestion the data makes does not apply on this machine. Each names
/// the condition, like a guardrail does.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum BlockedBy {
    /// The flag is for another GPU vendor (e.g. NVAPI on AMD).
    GateVendor,
    /// The running kernel is older than the flag needs (e.g. NTSYNC).
    GateKernel,
    /// The flag needs another session type (e.g. Wayland).
    GateSession,
    /// The flag is for, or never for, a Steam Deck.
    GateDeck,
    /// The flag only exists in another Proton build (e.g. DXVK_ASYNC in GE).
    GateProtonVariant,
    /// The game's binaries do not load the graphics API the flag is for (e.g.
    /// `-dx12` or `VKD3D_CONFIG` for a game with no Direct3D 12 renderer).
    GateApi,
    /// The game's Proton build, or Steam, already applies this to it.
    ProtonApplies,
    /// The game's Proton build does not read this setting at all.
    ProtonIgnores,
    /// The data names a gate this Core does not know; skipped to be safe.
    GateUnknown,
    /// The token is already in this game's launch options.
    AlreadySet,
    /// A better suggestion that excludes this one was chosen.
    Conflict,
    /// The token needs a value only local detection can fill (resolution, cores).
    NeedsLocalValue,
    /// The token runs the game through a program that is not installed (e.g.
    /// `mangohud` without MangoHud). Steam could not start the game through
    /// it, so unlike the other reasons this one also keeps an accepted token
    /// out of what `apply` writes.
    NeedsProgram,
    /// `accept` only: the data has no such flag, or no safe token for it here.
    UnknownFlag,
    /// A mod-loader DLL hook for a game whose files show an anti-cheat, which
    /// can treat an injected DLL as cheating.
    AntiCheat,
}

impl BlockedBy {
    pub fn as_str(&self) -> &'static str {
        match self {
            BlockedBy::GateVendor => "gate-vendor",
            BlockedBy::GateKernel => "gate-kernel",
            BlockedBy::GateSession => "gate-session",
            BlockedBy::GateDeck => "gate-deck",
            BlockedBy::GateProtonVariant => "gate-proton-variant",
            BlockedBy::GateApi => "gate-api",
            BlockedBy::ProtonApplies => "proton-applies",
            BlockedBy::ProtonIgnores => "proton-ignores",
            BlockedBy::GateUnknown => "gate-unknown",
            BlockedBy::AlreadySet => "already-set",
            BlockedBy::Conflict => "conflict",
            BlockedBy::NeedsLocalValue => "needs-local-value",
            BlockedBy::NeedsProgram => "needs-program",
            BlockedBy::UnknownFlag => "unknown-flag",
            BlockedBy::AntiCheat => "anti-cheat",
        }
    }
}

/// State of the suggestion data file, carried on the `suggest` result record.
/// None of these is a failure: suggestions are optional.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DataStatus {
    Ok,
    /// No steamtrain-data file is installed.
    Missing,
    /// Present, but its data is older than `suggest::STALE_DAYS`.
    Stale,
    /// Present, but in a format major this Core does not read.
    Unsupported,
    /// Present, but not valid JSON or not the documented shape.
    Invalid,
}

impl DataStatus {
    pub fn as_str(&self) -> &'static str {
        match self {
            DataStatus::Ok => "ok",
            DataStatus::Missing => "missing",
            DataStatus::Stale => "stale",
            DataStatus::Unsupported => "unsupported",
            DataStatus::Invalid => "invalid",
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn action_strings_match_the_wire_contract() {
        let strings: Vec<&str> = Action::ALL.iter().map(|a| a.as_str()).collect();
        assert_eq!(
            strings,
            vec!["set", "skip-user-set", "skip-unchanged", "excluded"]
        );
    }

    #[test]
    fn guardrail_strings_match_the_wire_contract() {
        assert_eq!(Guardrail::SteamRunning.as_str(), "steam-running");
        assert_eq!(Guardrail::NoSteamRoot.as_str(), "no-steam-root");
        assert_eq!(Guardrail::ConfigInvalid.as_str(), "config-invalid");
        assert_eq!(Guardrail::NoSystemdSession.as_str(), "no-systemd-session");
        assert_eq!(
            Guardrail::LegacyInstallShadowing.as_str(),
            "legacy-install-shadowing"
        );
    }

    #[test]
    fn suggestion_strings_match_the_wire_contract() {
        let tiers: Vec<&str> = Tier::ALL.iter().map(|t| t.as_str()).collect();
        assert_eq!(tiers, vec!["likely", "possible", "popular"]);
        assert_eq!(Tier::parse("possible"), Some(Tier::Possible));
        assert_eq!(Tier::parse("certain"), None);
        assert_eq!(BlockedBy::GateVendor.as_str(), "gate-vendor");
        assert_eq!(BlockedBy::AlreadySet.as_str(), "already-set");
        assert_eq!(BlockedBy::NeedsLocalValue.as_str(), "needs-local-value");
        assert_eq!(BlockedBy::NeedsProgram.as_str(), "needs-program");
        assert_eq!(DataStatus::Missing.as_str(), "missing");
        assert_eq!(DataStatus::Stale.as_str(), "stale");
    }

    #[test]
    fn outcome_strings_match_the_wire_contract() {
        assert_eq!(Outcome::Ok.as_str(), "ok");
        assert_eq!(Outcome::Blocked.as_str(), "blocked");
        assert_eq!(Outcome::Error.as_str(), "error");
    }
}
