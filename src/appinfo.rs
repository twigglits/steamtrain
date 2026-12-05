//! Valve's per-game Proton settings from Steam's `appcache/appinfo.vdf`.
//!
//! The "SteamPlay 2.0 Manifests" app (891390) lists, under
//! `appinfo/extended/app_compat_configs/<appid>`, the Proton options Steam
//! passes to that game in `STEAM_COMPAT_CONFIG` (`config`, comma-separated)
//! and environment it sets (`environment`). The file is binary KeyValues and
//! undocumented, so this reader is defensive: any surprise means "unknown"
//! (`None`), never a guess. Read-only, and bytes throughout.

use std::collections::{BTreeMap, BTreeSet};

const MANIFESTS: u32 = 891390;
const MAX_DEPTH: usize = 32;

/// What Steam itself applies to one game when it runs under Proton.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct AppCompat {
    /// Proton options, e.g. `noesync`, `gamedrive`.
    pub options: BTreeSet<String>,
    /// Environment words, e.g. `SteamDeck=1`.
    pub environment: BTreeSet<String>,
}

enum Kv {
    Map(Vec<(Vec<u8>, Kv)>),
    Str(Vec<u8>),
    Other,
}

impl Kv {
    fn get(&self, key: &[u8]) -> Option<&Kv> {
        match self {
            Kv::Map(items) => items.iter().find(|(k, _)| k == key).map(|(_, v)| v),
            _ => None,
        }
    }

    fn text(&self) -> Option<String> {
        match self {
            Kv::Str(bytes) => Some(String::from_utf8_lossy(bytes).into_owned()),
            _ => None,
        }
    }
}

struct Reader<'a> {
    data: &'a [u8],
    at: usize,
    /// Keys are indices into this table from version 29 on, inline before.
    strings: Option<Vec<&'a [u8]>>,
}

impl<'a> Reader<'a> {
    fn take(&mut self, n: usize) -> Option<&'a [u8]> {
        let end = self.at.checked_add(n)?;
        let bytes = self.data.get(self.at..end)?;
        self.at = end;
        Some(bytes)
    }

    fn u8(&mut self) -> Option<u8> {
        self.take(1).map(|b| b[0])
    }

    fn u32(&mut self) -> Option<u32> {
        self.take(4)
            .map(|b| u32::from_le_bytes(b.try_into().unwrap()))
    }

    fn cstr(&mut self) -> Option<&'a [u8]> {
        let rest = self.data.get(self.at..)?;
        let len = rest.iter().position(|b| *b == 0)?;
        self.at += len + 1;
        Some(&rest[..len])
    }

    fn key(&mut self) -> Option<Vec<u8>> {
        if self.strings.is_some() {
            let index = self.u32()? as usize;
            return self.strings.as_ref()?.get(index).map(|k| k.to_vec());
        }
        self.cstr().map(<[u8]>::to_vec)
    }

    /// One map's body, up to and including its end marker.
    fn map(&mut self, depth: usize) -> Option<Kv> {
        if depth > MAX_DEPTH {
            return None;
        }
        let mut items = Vec::new();
        loop {
            let kind = self.u8()?;
            if kind == 0x08 || kind == 0x0b {
                return Some(Kv::Map(items));
            }
            let key = self.key()?;
            let value = match kind {
                0x00 => self.map(depth + 1)?,
                0x01 => Kv::Str(self.cstr()?.to_vec()),
                0x02..=0x04 | 0x06 => {
                    self.take(4)?;
                    Kv::Other
                }
                0x07 | 0x0a => {
                    self.take(8)?;
                    Kv::Other
                }
                0x05 => {
                    // UTF-16 string, ending in a zero code unit
                    loop {
                        if self.take(2)? == [0, 0] {
                            break;
                        }
                    }
                    Kv::Other
                }
                _ => return None,
            };
            items.push((key, value));
        }
    }
}

/// The string table of a version 29 file: a count, then NUL-terminated keys.
fn string_table(data: &[u8], offset: usize) -> Option<Vec<&[u8]>> {
    let mut reader = Reader {
        data,
        at: offset,
        strings: None,
    };
    let count = reader.u32()? as usize;
    // each key takes at least its NUL: a count beyond the bytes left is corrupt
    if count > data.len().saturating_sub(reader.at) {
        return None;
    }
    (0..count).map(|_| reader.cstr()).collect()
}

/// Valve's per-game settings, by appid, from the bytes of `appinfo.vdf`.
/// `None` when the format is unknown or the file is damaged.
pub fn compat_configs(data: &[u8]) -> Option<BTreeMap<String, AppCompat>> {
    let mut reader = Reader {
        data,
        at: 0,
        strings: None,
    };
    let magic = reader.u32()?;
    reader.u32()?; // universe
                   // bytes between an entry's size field and its KeyValues
    let header = match magic {
        0x0756_4427 => 40,
        0x0756_4428 => 60,
        0x0756_4429 => {
            let offset = i64::from_le_bytes(reader.take(8)?.try_into().unwrap());
            reader.strings = Some(string_table(data, usize::try_from(offset).ok()?)?);
            60
        }
        _ => return None,
    };
    let tree = loop {
        let appid = reader.u32()?;
        if appid == 0 {
            return Some(BTreeMap::new()); // no manifests entry: Steam applies nothing
        }
        let size = reader.u32()? as usize;
        let end = reader.at.checked_add(size)?;
        if end > data.len() || size < header {
            return None;
        }
        if appid == MANIFESTS {
            reader.take(header)?;
            break reader.map(0)?;
        }
        reader.at = end;
    };
    let Some(Kv::Map(apps)) = tree
        .get(b"appinfo")
        .and_then(|a| a.get(b"extended"))
        .and_then(|e| e.get(b"app_compat_configs"))
    else {
        return Some(BTreeMap::new());
    };
    let mut out = BTreeMap::new();
    for (key, entry) in apps {
        let appid = String::from_utf8_lossy(key).into_owned();
        if appid.is_empty() || !appid.bytes().all(|b| b.is_ascii_digit()) {
            continue;
        }
        let options = entry
            .get(b"config")
            .and_then(Kv::text)
            .map(|c| {
                c.split(',')
                    .map(str::trim)
                    .filter(|o| !o.is_empty())
                    .map(str::to_string)
                    .collect()
            })
            .unwrap_or_default();
        let environment = entry
            .get(b"environment")
            .and_then(Kv::text)
            .map(|e| e.split_ascii_whitespace().map(str::to_string).collect())
            .unwrap_or_default();
        out.insert(
            appid,
            AppCompat {
                options,
                environment,
            },
        );
    }
    Some(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A KeyValues body with inline keys (v28) or table indices (v29).
    struct Kvb {
        out: Vec<u8>,
        table: Option<Vec<Vec<u8>>>,
    }

    impl Kvb {
        fn key(&mut self, key: &str) {
            match &mut self.table {
                Some(table) => {
                    let index = table
                        .iter()
                        .position(|k| k == key.as_bytes())
                        .unwrap_or_else(|| {
                            table.push(key.as_bytes().to_vec());
                            table.len() - 1
                        });
                    self.out.extend((index as u32).to_le_bytes());
                }
                None => {
                    self.out.extend(key.as_bytes());
                    self.out.push(0);
                }
            }
        }
        fn open(&mut self, key: &str) {
            self.out.push(0x00);
            self.key(key);
        }
        fn string(&mut self, key: &str, value: &str) {
            self.out.push(0x01);
            self.key(key);
            self.out.extend(value.as_bytes());
            self.out.push(0);
        }
        fn int(&mut self, key: &str, value: u32) {
            self.out.push(0x02);
            self.key(key);
            self.out.extend(value.to_le_bytes());
        }
        fn close(&mut self) {
            self.out.push(0x08);
        }
    }

    fn manifests(kv: &mut Kvb) {
        kv.open("appinfo");
        kv.int("appid", MANIFESTS);
        kv.open("extended");
        kv.open("app_compat_configs");
        kv.open("2310");
        kv.int("appid", 2310);
        kv.string("config", "oldglstr");
        kv.string("comment", "QUAKE");
        kv.close();
        kv.open("1234");
        kv.string("config", "noesync, nofsync,cmdlineappend:-changedir");
        kv.string("environment", "SteamDeck=1");
        kv.close();
        kv.close();
        kv.close();
        kv.close();
        kv.close(); // the body's own end
    }

    fn file(version: u32) -> Vec<u8> {
        let table = (version == 0x29).then(Vec::new);
        let entry = |appid: u32, body: &[u8]| {
            let mut e = Vec::new();
            e.extend(appid.to_le_bytes());
            e.extend(((60 + body.len()) as u32).to_le_bytes());
            e.extend([0u8; 60]);
            e.extend(body);
            e
        };
        let mut other = Kvb {
            out: Vec::new(),
            table: table.clone(),
        };
        other.open("appinfo");
        other.string("name", "Some Game");
        other.close();
        other.close();
        let mut kv = Kvb {
            out: Vec::new(),
            table: other.table.take(),
        };
        manifests(&mut kv);
        let mut out = Vec::new();
        out.extend((0x0756_4400 | version).to_le_bytes());
        out.extend(1u32.to_le_bytes());
        let body_start = out.len() + if version == 0x29 { 8 } else { 0 };
        let mut body = Vec::new();
        body.extend(entry(70, &other.out));
        body.extend(entry(MANIFESTS, &kv.out));
        body.extend(0u32.to_le_bytes());
        if let Some(table) = kv.table {
            out.extend(((body_start + body.len()) as i64).to_le_bytes());
            out.extend(body);
            out.extend((table.len() as u32).to_le_bytes());
            for key in table {
                out.extend(key);
                out.push(0);
            }
        } else {
            out.extend(body);
        }
        out
    }

    #[test]
    fn reads_valves_per_game_settings_in_both_layouts() {
        for version in [0x28, 0x29] {
            let configs = compat_configs(&file(version)).unwrap_or_else(|| panic!("v{version:x}"));
            assert_eq!(configs.len(), 2);
            let quake = &configs["2310"];
            assert_eq!(quake.options, BTreeSet::from(["oldglstr".to_string()]));
            assert!(quake.environment.is_empty());
            let other = &configs["1234"];
            let want: BTreeSet<String> = ["noesync", "nofsync", "cmdlineappend:-changedir"]
                .iter()
                .map(|s| s.to_string())
                .collect();
            assert_eq!(other.options, want);
            assert_eq!(
                other.environment,
                BTreeSet::from(["SteamDeck=1".to_string()])
            );
        }
    }

    #[test]
    fn damage_or_an_unknown_format_means_unknown() {
        let good = file(0x29);
        assert_eq!(compat_configs(&good[..good.len() / 2]), None, "truncated");
        let mut bad = good.clone();
        bad[0] = 0x30;
        assert_eq!(compat_configs(&bad), None, "unknown magic");
        assert_eq!(compat_configs(&[]), None);
        // a file with no manifests entry: Steam applies nothing
        let mut empty = Vec::new();
        empty.extend(0x0756_4428u32.to_le_bytes());
        empty.extend(1u32.to_le_bytes());
        empty.extend(0u32.to_le_bytes());
        assert_eq!(compat_configs(&empty), Some(BTreeMap::new()));
    }
}
