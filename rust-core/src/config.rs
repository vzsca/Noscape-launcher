use std::{env, net::IpAddr, path::{Path, PathBuf}, str::FromStr};
use thiserror::Error;

#[derive(Debug, Error)]
pub enum ConfigError {
    #[error("{0} must be an integer")]
    InvalidInteger(&'static str),
    #[error("{0} must be between 1 and 65535")]
    InvalidPort(&'static str),
    #[error("NOSCAPE_HOST must be a loopback address until API authentication is implemented")]
    NonLoopbackHost,
    #[error("NOSCAPE_STATE_DB must not be empty")]
    EmptyDatabasePath,
}

fn expand_home_database_path(value: &str, home: Option<&Path>) -> String {
    if value == ":memory:" {
        return value.to_owned();
    }
    if value == "~" || value.starts_with("~/") || value.starts_with("~\\\\") {
        if let Some(home) = home {
            let suffix = Path::new(value).strip_prefix("~").unwrap_or_else(|_| Path::new(""));
            if suffix.as_os_str().is_empty() {
                return home.to_string_lossy().into_owned();
            }
            return home.join(suffix).to_string_lossy().into_owned();
        }
    }
    value.to_owned()
}

fn normalize_database_path(value: String) -> Result<String, ConfigError> {
    let path = value.trim();
    if path.is_empty() {
        return Err(ConfigError::EmptyDatabasePath);
    }
    let home = env::var_os("HOME")
        .or_else(|| env::var_os("USERPROFILE"))
        .map(PathBuf::from);
    Ok(expand_home_database_path(path, home.as_deref()))
}

fn parse_loopback_host(value: &str) -> Result<IpAddr, ConfigError> {
    let normalized = value.trim();
    if normalized.eq_ignore_ascii_case("localhost") {
        return Ok(IpAddr::from([127, 0, 0, 1]));
    }
    let host = IpAddr::from_str(normalized).map_err(|_| ConfigError::NonLoopbackHost)?;
    if host == IpAddr::from([127, 0, 0, 1]) || host == IpAddr::from_str("::1").expect("IPv6 loopback") {
        return Ok(host);
    }
    Err(ConfigError::NonLoopbackHost)
}

#[derive(Debug, Clone)]
pub struct Settings {
    pub host: IpAddr,
    pub port: u16,
    pub state_db: String,
    pub log_level: String,
    pub manifest_dir: PathBuf,
}

impl Settings {
    pub fn from_env() -> Result<Self, ConfigError> {
        let host_raw = env::var("NOSCAPE_HOST").unwrap_or_else(|_| "127.0.0.1".into());
        let host = parse_loopback_host(&host_raw)?;
        let port_raw = env::var("NOSCAPE_PORT").unwrap_or_else(|_| "8765".into());
        let port_num = port_raw.parse::<u32>().map_err(|_| ConfigError::InvalidInteger("NOSCAPE_PORT"))?;
        if !(1..=65535).contains(&port_num) { return Err(ConfigError::InvalidPort("NOSCAPE_PORT")); }
        let state_db = normalize_database_path(
            env::var("NOSCAPE_STATE_DB").unwrap_or_else(|_| "./data/noscape.db".into()),
        )?;
        let log_level = env::var("NOSCAPE_LOG_LEVEL")
            .unwrap_or_else(|_| "info".into())
            .to_lowercase();
        let manifest_dir = env::var_os("NOSCAPE_MANIFEST_DIR")
            .map(PathBuf::from)
            .unwrap_or_else(|| PathBuf::from("manifests"));
        Ok(Self { host, port: port_num as u16, state_db, log_level, manifest_dir })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn database_path_is_trimmed_and_must_not_be_empty() {
        assert_eq!(
            normalize_database_path("  ./data/noscape.db  ".into()).unwrap(),
            "./data/noscape.db"
        );
        assert!(matches!(
            normalize_database_path("   ".into()),
            Err(ConfigError::EmptyDatabasePath)
        ));
    }

    #[test]
    fn database_path_expands_home_directory() {
        let home = Path::new("/tmp/noscape-home");
        assert_eq!(
            PathBuf::from(home).join("noscape/db.sqlite").to_string_lossy(),
            expand_home_database_path("~/noscape/db.sqlite", Some(home))
        );
        assert_eq!(
            "/tmp/noscape-home".to_owned(),
            expand_home_database_path("~", Some(home))
        );
        assert_eq!(":memory:", expand_home_database_path(":memory:", Some(home)));
        assert_eq!("./data/noscape.db", expand_home_database_path("./data/noscape.db", Some(home)));
    }

    #[test]
    fn loopback_addresses_are_accepted() {
        assert!(IpAddr::from_str("127.0.0.1").unwrap().is_loopback());
        assert!(IpAddr::from_str("::1").unwrap().is_loopback());
    }
    #[test]
    fn loopback_host_allowlist_matches_python_core() {
        for valid in ["127.0.0.1", "localhost", "LOCALHOST", "::1"] {
            assert!(parse_loopback_host(valid).is_ok(), "{valid}");
        }
        for invalid in ["127.0.0.2", "0.0.0.0", "::", "192.168.1.10", "example.com"] {
            assert!(matches!(parse_loopback_host(invalid), Err(ConfigError::NonLoopbackHost)), "{invalid}");
        }
    }

    #[test]
    fn wildcard_address_is_not_loopback() {
        assert!(!IpAddr::from_str("0.0.0.0").unwrap().is_loopback());
    }
}
