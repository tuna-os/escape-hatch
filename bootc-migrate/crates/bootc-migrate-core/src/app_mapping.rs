//! Shared application replacement catalog for package-host reports and wootc.
//!
//! The reviewed JSON is published with the image catalog. Keeping parsing and
//! matching here makes package inventory collection independent from replacement
//! policy and gives consumers a versioned, typed contract.

use std::collections::HashSet;
use std::sync::LazyLock;

use serde::Deserialize;

use crate::source_host::PackageDb;

const BUNDLED: &str = include_str!("../../../catalog/apps.json");

/// Versioned application replacement catalog.
#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ApplicationCatalog {
    pub version: u32,
    /// Host applications with a listed answer but no Flatpak.
    #[serde(rename = "listedAnswers", default)]
    pub listed_answers: Vec<ListedAnswer>,
    /// Host applications with a Flatpak.
    pub applications: Vec<ApplicationMapping>,
}

/// Whether the Flatpak is the host application itself.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Relation {
    /// The Flatpak is the same program as the host application.
    Same,
    /// The Flatpak is another program or an unofficial client.
    Replacement,
}

/// What the catalog says about an application that has no Flatpak.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum ListedKind {
    /// Use the web version at `url`.
    Web,
    /// There is no equivalent.
    None,
}

/// One known host application that has a web version or no equivalent.
#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ListedAnswer {
    pub id: String,
    /// The name that a screen shows for the answer.
    #[serde(default)]
    pub name: Option<String>,
    pub kind: ListedKind,
    /// The https address of the web version; present only for `web`.
    #[serde(default)]
    pub url: Option<String>,
    pub note: String,
    #[serde(rename = "match")]
    pub matches: ApplicationMatches,
}

/// The answer of a lookup. `NotKnown` means the catalog does not list the
/// application; it is not the same as a listed answer of kind `none`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Answer<'a> {
    Flatpak(&'a ApplicationMapping),
    Listed(&'a ListedAnswer),
    NotKnown,
}

/// One known desktop application and its Flatpak replacement.
#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ApplicationMapping {
    pub id: String,
    /// The name of the Linux app, for a screen or the first-boot check.
    #[serde(default)]
    pub name: Option<String>,
    pub relation: Relation,
    pub flatpak: String,
    pub portability: Portability,
    pub note: String,
    #[serde(rename = "match")]
    pub matches: ApplicationMatches,
}

/// How much application state can move without a new sign-in.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Portability {
    Portable,
    Signin,
    None,
}

/// Names used by each source package inventory.
#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct ApplicationMatches {
    pub windows_display_name: Vec<String>,
    pub rpm: Vec<String>,
    pub deb: Vec<String>,
    pub pacman: Vec<String>,
    #[serde(default)]
    pub apk: Vec<String>,
    /// macOS bundle identifiers (`CFBundleIdentifier`), exact and unique
    /// without regard to ASCII case. The Mac exporter lists them in the
    /// moving box (`macos/apps.json`).
    #[serde(default)]
    pub macos_bundle_id: Vec<String>,
}

impl ApplicationMatches {
    fn packages(&self, db: PackageDb) -> &[String] {
        match db {
            PackageDb::Rpm => &self.rpm,
            PackageDb::Dpkg => &self.deb,
            PackageDb::Pacman => &self.pacman,
            PackageDb::Apk => &self.apk,
        }
    }
}

impl ApplicationCatalog {
    /// Parse and semantically validate a catalog.
    pub fn parse(raw: &str) -> Result<Self, String> {
        let catalog: Self = serde_json::from_str(raw).map_err(|e| e.to_string())?;
        catalog.validate()?;
        Ok(catalog)
    }

    /// Return the application whose package alias exactly matches `package`.
    pub fn find_package(&self, db: PackageDb, package: &str) -> Option<&ApplicationMapping> {
        self.applications
            .iter()
            .find(|app| app.matches.packages(db).iter().any(|name| name == package))
    }

    /// Return the application whose macOS bundle identifier equals `bundle_id`,
    /// without regard to ASCII case.
    pub fn find_macos_bundle_id(&self, bundle_id: &str) -> Option<&ApplicationMapping> {
        self.applications.iter().find(|app| {
            app.matches
                .macos_bundle_id
                .iter()
                .any(|id| id.eq_ignore_ascii_case(bundle_id))
        })
    }

    /// Return the longest case-insensitive whole-word match for a Windows display name.
    ///
    /// Longest-match selection is deterministic when aliases overlap, unlike the
    /// associative-array iteration used by wootc's legacy detector.
    pub fn find_windows_display_name(&self, display_name: &str) -> Option<&ApplicationMapping> {
        self.applications
            .iter()
            .flat_map(|app| {
                app.matches
                    .windows_display_name
                    .iter()
                    .filter(move |alias| contains_word_ascii_case_insensitive(display_name, alias))
                    .map(move |alias| (alias.len(), app))
            })
            .max_by_key(|(length, _)| *length)
            .map(|(_, app)| app)
    }

    /// Look up a package name. Aliases are unique across both lists.
    pub fn lookup_package(&self, db: PackageDb, package: &str) -> Answer<'_> {
        if let Some(app) = self.find_package(db, package) {
            return Answer::Flatpak(app);
        }
        match self
            .listed_answers
            .iter()
            .find(|item| item.matches.packages(db).iter().any(|name| name == package))
        {
            Some(item) => Answer::Listed(item),
            None => Answer::NotKnown,
        }
    }

    /// Look up a macOS bundle identifier, without regard to ASCII case.
    pub fn lookup_macos_bundle_id(&self, bundle_id: &str) -> Answer<'_> {
        if let Some(app) = self.find_macos_bundle_id(bundle_id) {
            return Answer::Flatpak(app);
        }
        match self.listed_answers.iter().find(|item| {
            item.matches
                .macos_bundle_id
                .iter()
                .any(|id| id.eq_ignore_ascii_case(bundle_id))
        }) {
            Some(item) => Answer::Listed(item),
            None => Answer::NotKnown,
        }
    }

    /// Look up a Windows display name. The longest matching alias across
    /// applications and listed answers wins.
    pub fn lookup_windows_display_name(&self, display_name: &str) -> Answer<'_> {
        let matching = |matches: &ApplicationMatches| {
            matches
                .windows_display_name
                .iter()
                .filter(|alias| contains_word_ascii_case_insensitive(display_name, alias))
                .map(|alias| alias.len())
                .max()
        };
        let flatpak = self
            .applications
            .iter()
            .filter_map(|app| matching(&app.matches).map(|len| (len, Answer::Flatpak(app))));
        let listed = self
            .listed_answers
            .iter()
            .filter_map(|item| matching(&item.matches).map(|len| (len, Answer::Listed(item))));
        flatpak
            .chain(listed)
            .max_by_key(|(length, _)| *length)
            .map_or(Answer::NotKnown, |(_, answer)| answer)
    }

    fn validate(&self) -> Result<(), String> {
        if self.version != 1 {
            return Err(format!(
                "unsupported application catalog version {}",
                self.version
            ));
        }
        if self.applications.is_empty() || self.applications.len() > 512 {
            return Err("invalid application count".into());
        }
        if self.listed_answers.len() > 512 {
            return Err("invalid listed answer count".into());
        }

        let mut seen = Seen::default();
        for app in &self.applications {
            seen.id(&app.id)?;
            validate_name(&app.id, app.name.as_deref())?;
            if !valid_flatpak_id(&app.flatpak) {
                return Err(format!("invalid Flatpak id `{}`", app.flatpak));
            }
            validate_note(&app.id, &app.note)?;
            seen.matches(&app.id, &app.matches)?;
        }
        for item in &self.listed_answers {
            seen.id(&item.id)?;
            validate_name(&item.id, item.name.as_deref())?;
            match (item.kind, item.url.as_deref()) {
                (ListedKind::Web, Some(url)) if valid_https_url(url) => {}
                (ListedKind::Web, _) => {
                    return Err(format!("`{}` needs an https address", item.id));
                }
                (ListedKind::None, None) => {}
                (ListedKind::None, Some(_)) => {
                    return Err(format!(
                        "`{}` has no equivalent and must not have an address",
                        item.id
                    ));
                }
            }
            validate_note(&item.id, &item.note)?;
            seen.matches(&item.id, &item.matches)?;
        }
        Ok(())
    }
}

/// Identifiers and aliases already used, across applications and listed answers.
#[derive(Default)]
struct Seen<'a> {
    ids: HashSet<&'a str>,
    windows: HashSet<&'a str>,
    rpm: HashSet<&'a str>,
    deb: HashSet<&'a str>,
    pacman: HashSet<&'a str>,
    apk: HashSet<&'a str>,
    macos: HashSet<String>,
}

impl<'a> Seen<'a> {
    fn id(&mut self, id: &'a str) -> Result<(), String> {
        if id.is_empty()
            || !id
                .bytes()
                .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b"-+".contains(&b))
            || !self.ids.insert(id)
        {
            return Err(format!("invalid or duplicate application id `{id}`"));
        }
        Ok(())
    }

    fn matches(&mut self, id: &str, m: &'a ApplicationMatches) -> Result<(), String> {
        if m.windows_display_name.is_empty()
            && m.rpm.is_empty()
            && m.deb.is_empty()
            && m.pacman.is_empty()
            && m.apk.is_empty()
            && m.macos_bundle_id.is_empty()
        {
            return Err(format!("application `{id}` has no match aliases"));
        }
        validate_aliases(
            "windowsDisplayName",
            id,
            &m.windows_display_name,
            &mut self.windows,
            true,
        )?;
        validate_aliases("rpm", id, &m.rpm, &mut self.rpm, false)?;
        validate_aliases("deb", id, &m.deb, &mut self.deb, false)?;
        validate_aliases("pacman", id, &m.pacman, &mut self.pacman, false)?;
        validate_aliases("apk", id, &m.apk, &mut self.apk, false)?;
        for alias in &m.macos_bundle_id {
            if !valid_bundle_id(alias) || !self.macos.insert(alias.to_ascii_lowercase()) {
                return Err(format!(
                    "invalid or duplicate macosBundleId alias `{alias}` for `{id}`"
                ));
            }
        }
        Ok(())
    }
}

/// A name is optional. When present it is not blank, is at most 128 bytes
/// and has no control character.
fn validate_name(id: &str, name: Option<&str>) -> Result<(), String> {
    match name {
        Some(name)
            if name.trim().is_empty() || name.len() > 128 || name.chars().any(char::is_control) =>
        {
            Err(format!("invalid name for `{id}`"))
        }
        _ => Ok(()),
    }
}

fn validate_note(id: &str, note: &str) -> Result<(), String> {
    if note.trim().is_empty() || note.len() > 512 || note.chars().any(char::is_control) {
        return Err(format!("invalid note for `{id}`"));
    }
    Ok(())
}

/// An `https://` address with a DNS-style host, an optional decimal port and
/// no userinfo, whitespace or control characters. IP literals (IPv4 and IPv6)
/// and single-label hosts are refused.
fn valid_https_url(url: &str) -> bool {
    let Some(rest) = url.strip_prefix("https://") else {
        return false;
    };
    if url.len() > 512 || url.chars().any(|c| c.is_control() || c.is_whitespace()) {
        return false;
    }
    let authority = rest.split(['/', '?', '#']).next().unwrap_or_default();
    let (host, port) = match authority.split_once(':') {
        Some((host, port)) => (host, Some(port)),
        None => (authority, None),
    };
    port.is_none_or(valid_port) && valid_host(host)
}

/// A port is 1 to 5 ASCII digits, from 1 to 65535.
fn valid_port(port: &str) -> bool {
    (1..=5).contains(&port.len())
        && port.bytes().all(|b| b.is_ascii_digit())
        && port.parse::<u16>().is_ok_and(|n| n != 0)
}

/// A DNS name of at least two labels whose last label starts with a letter.
/// The last-label rule refuses every form of IPv4 literal, including dotted
/// quads, short forms such as `127.1`, and decimal or hex numbers, because
/// browsers read those as addresses.
fn valid_host(host: &str) -> bool {
    let labels: Vec<&str> = host.split('.').collect();
    host.len() <= 253
        && labels.len() >= 2
        && labels
            .last()
            .is_some_and(|tld| tld.starts_with(|c: char| c.is_ascii_alphabetic()))
        && labels.iter().all(|label| {
            (1..=63).contains(&label.len())
                && !label.starts_with('-')
                && !label.ends_with('-')
                && label.chars().all(|c| c.is_ascii_alphanumeric() || c == '-')
        })
}

/// The reviewed catalog bundled into the binary for offline consumers.
pub fn bundled() -> &'static ApplicationCatalog {
    static CATALOG: LazyLock<ApplicationCatalog> = LazyLock::new(|| {
        ApplicationCatalog::parse(BUNDLED).expect("bundled application catalog must be valid")
    });
    &CATALOG
}

/// Whether `needle` is in `haystack` with no ASCII letter or digit directly
/// before or after it.
fn contains_word_ascii_case_insensitive(haystack: &str, needle: &str) -> bool {
    let bytes = haystack.as_bytes();
    let boundary = |at: Option<&u8>| at.is_none_or(|b| !b.is_ascii_alphanumeric());
    !needle.is_empty()
        && bytes
            .windows(needle.len())
            .enumerate()
            .any(|(start, candidate)| {
                candidate.eq_ignore_ascii_case(needle.as_bytes())
                    && boundary(start.checked_sub(1).and_then(|before| bytes.get(before)))
                    && boundary(bytes.get(start + needle.len()))
            })
}

fn valid_flatpak_id(id: &str) -> bool {
    id.len() <= 255
        && id.split('.').count() >= 3
        && id.split('.').all(|part| {
            !part.is_empty()
                && part
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
        })
}

/// A reverse-DNS bundle identifier: at least two dot-separated parts of
/// ASCII letters, digits and `-`.
fn valid_bundle_id(id: &str) -> bool {
    id.len() <= 255
        && id.split('.').count() >= 2
        && id.split('.').all(|part| {
            !part.is_empty() && part.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-')
        })
}

fn validate_aliases<'a>(
    kind: &str,
    app_id: &str,
    aliases: &'a [String],
    seen: &mut HashSet<&'a str>,
    require_lowercase: bool,
) -> Result<(), String> {
    for alias in aliases {
        if alias.trim() != alias
            || alias.is_empty()
            || alias.len() > 128
            || alias.chars().any(char::is_control)
            || (!require_lowercase && alias.chars().any(char::is_whitespace))
            || (require_lowercase && alias.bytes().any(|b| b.is_ascii_uppercase()))
            || !seen.insert(alias)
        {
            return Err(format!(
                "invalid or duplicate {kind} alias `{alias}` for `{app_id}`"
            ));
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bundled_catalog_matches_packages_from_each_supported_database() {
        let catalog = bundled();
        for (db, package, expected_id, expected_flatpak) in [
            (PackageDb::Rpm, "obs-studio", "obs", "com.obsproject.Studio"),
            (
                PackageDb::Dpkg,
                "handbrake-gtk",
                "handbrake",
                "fr.handbrake.ghb",
            ),
            (
                PackageDb::Pacman,
                "libreoffice-fresh",
                "libreoffice",
                "org.libreoffice.LibreOffice",
            ),
        ] {
            let app = catalog
                .find_package(db, package)
                .unwrap_or_else(|| panic!("no mapping for {db} package {package}"));
            assert_eq!(app.id, expected_id);
            assert_eq!(app.flatpak, expected_flatpak);
        }
        assert!(
            catalog
                .find_package(PackageDb::Rpm, "unmapped-package")
                .is_none()
        );
    }

    #[test]
    fn windows_matching_is_case_insensitive_and_prefers_the_longest_alias() {
        let catalog = ApplicationCatalog::parse(
            r#"{
              "version": 1,
              "listedAnswers": [],
              "applications": [
                {"id":"code","relation":"same","flatpak":"org.example.Code","portability":"none","note":"Short match.",
                 "match":{"windowsDisplayName":["code"],"rpm":[],"deb":[],"pacman":[]}},
                {"id":"vscode","relation":"same","flatpak":"org.example.VSCode","portability":"portable","note":"Specific match.",
                 "match":{"windowsDisplayName":["visual studio code"],"rpm":[],"deb":[],"pacman":[]}}
              ]
            }"#,
        )
        .unwrap();
        let app = catalog
            .find_windows_display_name("Microsoft Visual Studio Code (User)")
            .unwrap();
        assert_eq!(app.id, "vscode");
    }

    #[test]
    fn windows_matching_needs_whole_words() {
        let catalog = bundled();
        for (display_name, expected_id) in [
            ("TeamSpeak", None),
            ("Adobe Photoshop Elements", None),
            ("Logitech Options", None),
            ("2Zoom", None),
            ("Microsoft Teams", Some("teams")),
            ("Element", Some("element")),
            ("Git", Some("git")),
            ("Git_2.47", Some("git")),
            ("7-Zip 23.01 (x64)", Some("7zip")),
            ("Notepad++ (64-bit x64)", Some("notepad++")),
            ("Steamworks for Steam", Some("steam")),
            ("éSteam", Some("steam")),
        ] {
            assert_eq!(
                catalog
                    .find_windows_display_name(display_name)
                    .map(|app| app.id.as_str()),
                expected_id,
                "{display_name}"
            );
        }
    }

    #[test]
    fn rejects_invalid_catalog_contracts() {
        for (label, raw, needle) in [
            (
                "version",
                r#"{"version":2,"listedAnswers":[],"applications":[{"id":"a","relation":"same","flatpak":"org.example.A","portability":"none","note":"x","match":{"windowsDisplayName":[],"rpm":[],"deb":[],"pacman":[]}}]}"#,
                "unsupported application catalog version",
            ),
            (
                "duplicate package alias",
                r#"{"version":1,"listedAnswers":[],"applications":[{"id":"a","relation":"same","flatpak":"org.example.A","portability":"none","note":"x","match":{"windowsDisplayName":[],"rpm":["same"],"deb":[],"pacman":[]}},{"id":"b","relation":"same","flatpak":"org.example.B","portability":"none","note":"x","match":{"windowsDisplayName":[],"rpm":["same"],"deb":[],"pacman":[]}}]}"#,
                "duplicate rpm alias",
            ),
            (
                "unmatchable application",
                r#"{"version":1,"listedAnswers":[],"applications":[{"id":"a","relation":"same","flatpak":"org.example.A","portability":"none","note":"x","match":{"windowsDisplayName":[],"rpm":[],"deb":[],"pacman":[]}}]}"#,
                "has no match aliases",
            ),
            (
                "duplicate apk alias",
                r#"{"version":1,"listedAnswers":[],"applications":[{"id":"a","relation":"same","flatpak":"org.example.A","portability":"none","note":"x","match":{"windowsDisplayName":[],"rpm":[],"deb":[],"pacman":[],"apk":["same"]}},{"id":"b","relation":"same","flatpak":"org.example.B","portability":"none","note":"x","match":{"windowsDisplayName":[],"rpm":[],"deb":[],"pacman":[],"apk":["same"]}}]}"#,
                "duplicate apk alias",
            ),
            (
                "untrimmed apk alias",
                r#"{"version":1,"listedAnswers":[],"applications":[{"id":"a","relation":"same","flatpak":"org.example.A","portability":"none","note":"x","match":{"windowsDisplayName":[],"rpm":[],"deb":[],"pacman":[],"apk":[" firefox"]}}]}"#,
                "invalid or duplicate apk alias",
            ),
            (
                "unknown field",
                r#"{"version":1,"extra":true,"listedAnswers":[],"applications":[]}"#,
                "unknown field",
            ),
        ] {
            let error = ApplicationCatalog::parse(raw).unwrap_err();
            assert!(error.contains(needle), "{label}: {error}");
        }
    }

    #[test]
    fn bundled_catalog_matches_macos_bundle_ids() {
        let catalog = bundled();
        for (bundle_id, expected_id) in [
            ("org.mozilla.firefox", "firefox"),
            ("com.google.Chrome", "chrome"),
            ("COM.MICROSOFT.VSCODE", "vscode"),
            ("org.videolan.vlc", "vlc"),
            ("com.microsoft.teams2", "teams"),
        ] {
            assert_eq!(
                catalog
                    .find_macos_bundle_id(bundle_id)
                    .map(|app| app.id.as_str()),
                Some(expected_id),
                "{bundle_id}"
            );
        }
        assert!(catalog.find_macos_bundle_id("com.apple.Safari").is_none());
        assert!(catalog.find_macos_bundle_id("org.mozilla").is_none());
    }

    #[test]
    fn macos_bundle_ids_are_validated() {
        let app = |id: &str, bundle: &str| {
            format!(
                r#"{{"id":"{id}","relation":"same","flatpak":"org.example.App","portability":"none","note":"x","match":{{"windowsDisplayName":[],"rpm":[],"deb":[],"pacman":[],"macosBundleId":["{bundle}"]}}}}"#
            )
        };
        let only = ApplicationCatalog::parse(&format!(
            r#"{{"version":1,"listedAnswers":[],"applications":[{}]}}"#,
            app("a", "org.example.app")
        ))
        .expect("a macOS-only application is matchable");
        assert_eq!(
            only.find_macos_bundle_id("org.example.app")
                .map(|app| app.id.as_str()),
            Some("a")
        );
        for (label, applications, needle) in [
            (
                "not reverse DNS",
                app("a", "firefox"),
                "invalid or duplicate macosBundleId",
            ),
            (
                "space",
                app("a", "org.example.my app"),
                "invalid or duplicate macosBundleId",
            ),
            (
                "duplicate in another case",
                format!(
                    "{},{}",
                    app("a", "org.example.App"),
                    app("b", "ORG.EXAMPLE.APP")
                ),
                "invalid or duplicate macosBundleId",
            ),
        ] {
            let error = ApplicationCatalog::parse(&format!(
                r#"{{"version":1,"listedAnswers":[],"applications":[{applications}]}}"#
            ))
            .unwrap_err();
            assert!(error.contains(needle), "{label}: {error}");
        }
    }

    #[test]
    fn apk_aliases_make_an_application_matchable() {
        let catalog = ApplicationCatalog::parse(
            r#"{
              "version": 1,
              "listedAnswers": [],
              "applications": [
                {"id":"firefox","relation":"same","flatpak":"org.mozilla.firefox","portability":"signin","note":"Profile moves.",
                 "match":{"windowsDisplayName":[],"rpm":[],"deb":[],"pacman":[],"apk":["firefox","firefox-esr"]}}
              ]
            }"#,
        )
        .expect("an apk-only application is matchable");
        assert_eq!(
            catalog
                .find_package(PackageDb::Apk, "firefox-esr")
                .map(|app| app.id.as_str()),
            Some("firefox")
        );
        assert!(catalog.find_package(PackageDb::Pacman, "firefox").is_none());
    }

    const MIXED: &str = r#"{
      "version": 1,
      "listedAnswers": [
        {"id":"whatsapp","kind":"web","url":"https://web.whatsapp.com/","note":"Web version.",
         "match":{"windowsDisplayName":["whatsapp desktop"],"rpm":[],"deb":["whatsapp-pkg"],"pacman":[],"macosBundleId":["net.whatsapp.WhatsApp"]}},
        {"id":"photoshop","kind":"none","note":"No equivalent.",
         "match":{"windowsDisplayName":["adobe photoshop"],"rpm":[],"deb":[],"pacman":[],"macosBundleId":["com.adobe.Photoshop"]}}
      ],
      "applications": [
        {"id":"adobe","relation":"replacement","flatpak":"org.example.Adobe","portability":"none","note":"Other program.",
         "match":{"windowsDisplayName":["adobe"],"rpm":["adobe-pkg"],"deb":[],"pacman":[]}}
      ]
    }"#;

    #[test]
    fn lookups_return_flatpak_listed_or_not_known() {
        let catalog = ApplicationCatalog::parse(MIXED).unwrap();
        assert_eq!(catalog.applications[0].relation, Relation::Replacement);
        let id = |answer: Answer| match answer {
            Answer::Flatpak(app) => format!("flatpak:{}", app.id),
            Answer::Listed(item) => format!("{:?}:{}", item.kind, item.id),
            Answer::NotKnown => "not-known".to_string(),
        };
        assert_eq!(
            id(catalog.lookup_package(PackageDb::Rpm, "adobe-pkg")),
            "flatpak:adobe"
        );
        assert_eq!(
            id(catalog.lookup_package(PackageDb::Dpkg, "whatsapp-pkg")),
            "Web:whatsapp"
        );
        assert_eq!(
            id(catalog.lookup_package(PackageDb::Rpm, "nothing")),
            "not-known"
        );
        assert_eq!(
            id(catalog.lookup_macos_bundle_id("COM.ADOBE.PHOTOSHOP")),
            "None:photoshop"
        );
        assert_eq!(
            id(catalog.lookup_macos_bundle_id("com.example.other")),
            "not-known"
        );
        // The longest alias wins across both lists, in either direction.
        assert_eq!(
            id(catalog.lookup_windows_display_name("Adobe Photoshop 2025")),
            "None:photoshop"
        );
        assert_eq!(
            id(catalog.lookup_windows_display_name("Adobe Acrobat")),
            "flatpak:adobe"
        );
        assert_eq!(
            id(catalog.lookup_windows_display_name("WhatsApp Desktop")),
            "Web:whatsapp"
        );
        assert_eq!(
            id(catalog.lookup_windows_display_name("Unlisted")),
            "not-known"
        );
    }

    #[test]
    fn listed_answers_may_be_absent_in_a_version_1_catalog() {
        let raw = r#"{"version":1,"applications":[{"id":"a","relation":"same","flatpak":"org.example.A","portability":"none","note":"x","match":{"windowsDisplayName":["a"],"rpm":[],"deb":[],"pacman":[]}}]}"#;
        assert!(
            ApplicationCatalog::parse(raw)
                .unwrap()
                .listed_answers
                .is_empty()
        );
    }

    #[test]
    fn accepts_well_formed_https_addresses() {
        for url in [
            "https://example.org",
            "https://example.org/",
            "https://web.whatsapp.com/path?q=1#frag",
            "https://example.org:443/",
            "https://example.org:8443/app",
            "https://example.org:65535",
            "https://xn--bcher-kva.example/",
        ] {
            assert!(valid_https_url(url), "{url} should be valid");
        }
    }

    #[test]
    fn rejects_malformed_https_addresses() {
        for url in [
            "http://example.org/",
            "https://",
            "https://?x",
            "https://#x",
            "https://:443/",
            "https://user@example.org/",
            "https://exa mple.org/",
            "https://-bad.example/",
            "https://example..org/",
            "https://example.org:/",
            "https://example.org:65536/",
            "https://example.org:0/",
            "https://example.org:443x/",
            "https://example.org:80:80/",
            "https://example.org:+443/",
            "https://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.example/",
            "https://[::1]:443/",
            "https://127.0.0.1/",
            "https://127.0.0.1:8443/",
            "https://0.0.0.0",
            "https://255.255.255.255/",
            "https://127.1/",
            "https://2130706433/",
            "https://0x7f.0.0.1/",
            "https://0x7f000001/",
            "https://example.123/",
            "https://localhost/",
        ] {
            assert!(!valid_https_url(url), "{url} should be invalid");
        }
    }

    #[test]
    fn rejects_invalid_relation_and_listed_answers() {
        let with_listed = |listed: &str| {
            format!(
                r#"{{"version":1,"listedAnswers":[{listed}],"applications":[{{"id":"a","relation":"same","flatpak":"org.example.A","portability":"none","note":"x","match":{{"windowsDisplayName":["aaa"],"rpm":["a-pkg"],"deb":[],"pacman":[],"macosBundleId":["org.example.a"]}}}}]}}"#
            )
        };
        let item = |id: &str, kind: &str, url: &str, alias: &str| {
            format!(
                r#"{{"id":"{id}","kind":"{kind}",{url}"note":"x","match":{{"windowsDisplayName":[],"rpm":[{alias}],"deb":[],"pacman":[]}}}}"#
            )
        };
        let web = r#""url":"https://example.org/","#;
        for (label, raw, needle) in [
            (
                "missing relation",
                r#"{"version":1,"listedAnswers":[],"applications":[{"id":"a","flatpak":"org.example.A","portability":"none","note":"x","match":{"windowsDisplayName":["a"],"rpm":[],"deb":[],"pacman":[]}}]}"#.to_string(),
                "relation",
            ),
            (
                "unknown relation",
                r#"{"version":1,"listedAnswers":[],"applications":[{"id":"a","relation":"clone","flatpak":"org.example.A","portability":"none","note":"x","match":{"windowsDisplayName":["a"],"rpm":[],"deb":[],"pacman":[]}}]}"#.to_string(),
                "unknown variant",
            ),
            (
                "web without address",
                with_listed(&item("w", "web", "", r#""w-pkg""#)),
                "needs an https address",
            ),
            (
                "web with http address",
                with_listed(&item("w", "web", r#""url":"http://example.org/","#, r#""w-pkg""#)),
                "needs an https address",
            ),
            (
                "web with malformed port",
                with_listed(&item("w", "web", r#""url":"https://example.org:bogus/","#, r#""w-pkg""#)),
                "needs an https address",
            ),
            (
                "none with address",
                with_listed(&item("n", "none", web, r#""n-pkg""#)),
                "must not have an address",
            ),
            (
                "unknown kind",
                with_listed(&item("n", "flatpak", "", r#""n-pkg""#)),
                "unknown variant",
            ),
            (
                "id shared with an application",
                with_listed(&item("a", "none", "", r#""n-pkg""#)),
                "duplicate application id",
            ),
            (
                "alias shared with an application",
                with_listed(&item("n", "none", "", r#""a-pkg""#)),
                "duplicate rpm alias",
            ),
            (
                "bundle id shared with an application",
                with_listed(
                    r#"{"id":"n","kind":"none","note":"x","match":{"windowsDisplayName":[],"rpm":[],"deb":[],"pacman":[],"macosBundleId":["ORG.EXAMPLE.A"]}}"#,
                ),
                "duplicate macosBundleId",
            ),
            (
                "Windows alias shared with an application",
                with_listed(
                    r#"{"id":"n","kind":"none","note":"x","match":{"windowsDisplayName":["aaa"],"rpm":[],"deb":[],"pacman":[]}}"#,
                ),
                "duplicate windowsDisplayName",
            ),
            (
                "no aliases",
                with_listed(&item("n", "none", "", "")),
                "has no match aliases",
            ),
        ] {
            let error = ApplicationCatalog::parse(&raw).unwrap_err();
            assert!(error.contains(needle), "{label}: {error}");
        }
        ApplicationCatalog::parse(&with_listed(&item("w", "web", web, r#""w-pkg""#))).unwrap();
    }

    #[test]
    fn every_bundled_entry_has_a_name() {
        let catalog = bundled();
        let names = catalog
            .applications
            .iter()
            .map(|app| (&app.id, &app.name))
            .chain(
                catalog
                    .listed_answers
                    .iter()
                    .map(|item| (&item.id, &item.name)),
            );
        for (id, name) in names {
            assert!(
                name.as_deref().is_some_and(|name| !name.trim().is_empty()),
                "`{id}` has no name"
            );
        }
    }

    #[test]
    fn a_blank_or_control_name_is_refused_and_an_absent_name_is_accepted() {
        let catalog = |name: &str| {
            format!(
                r#"{{"version":1,"applications":[{{"id":"a",{name}"relation":"same","flatpak":"org.example.App","portability":"portable","note":"n","match":{{"windowsDisplayName":["a"],"rpm":[],"deb":[],"pacman":[]}}}}]}}"#
            )
        };
        ApplicationCatalog::parse(&catalog("")).unwrap();
        ApplicationCatalog::parse(&catalog(r#""name":"App","#)).unwrap();
        for bad in [r#""name":"","#, r#""name":"  ","#, r#""name":"A\u0007","#] {
            let error = ApplicationCatalog::parse(&catalog(bad)).unwrap_err();
            assert!(error.contains("invalid name"), "{bad}: {error}");
        }
    }

    #[test]
    fn bundled_listed_answers_are_typed_and_not_known_stays_distinct() {
        let catalog = bundled();
        for item in &catalog.listed_answers {
            assert_eq!(
                item.kind == ListedKind::Web,
                item.url.is_some(),
                "{}",
                item.id
            );
        }
        assert!(
            catalog
                .applications
                .iter()
                .all(|app| matches!(app.relation, Relation::Same | Relation::Replacement))
        );
        assert_eq!(
            catalog.lookup_windows_display_name("Microsoft Edge"),
            Answer::Flatpak(catalog.find_windows_display_name("Microsoft Edge").unwrap())
        );
        assert_eq!(
            catalog.lookup_package(PackageDb::Rpm, "unmapped-package"),
            Answer::NotKnown
        );
    }
}
