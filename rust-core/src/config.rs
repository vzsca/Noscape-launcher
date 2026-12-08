use std::{env, net::IpAddr, path::PathBuf, str::FromStr};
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

#[derive(Debug, Clone)]
pub struct Settings {
    pub host: IpAddr,
    pub port: u16,
    pub state_db: String,
    pub manifest_dir: PathBuf,
}

impl Settings {
    pub fn from_env() -> Result<Self, ConfigError> {
        let host_raw = env::var("NOSCAPE_HOST").unwrap_or_else(|_| "127.0.0.1".into());
        let host_value = if host_raw.trim().eq_ignore_ascii_case("localhost") {
            "127.0.0.1"
        } else {
            host_raw.trim()
        };
        let host = IpAddr::from_str(host_value).map_err(|_| ConfigError::NonLoopbackHost)?;
        if !host.is_loopback() { return Err(ConfigError::NonLoopbackHost); }
        let port_raw = env::var("NOSCAPE_PORT").unwrap_or_else(|_| "8765".into());
        let port_num = port_raw.parse::<u32>().map_err(|_| ConfigError::InvalidInteger("NOSCAPE_PORT"))?;
        if !(1..=65535).contains(&port_num) { return Err(ConfigError::InvalidPort("NOSCAPE_PORT")); }
        let state_db = env::var("NOSCAPE_STATE_DB").unwrap_or_else(|_| "./data/noscape.db".into());
        if state_db.trim().is_empty() { return Err(ConfigError::EmptyDatabasePath); }
        let manifest_dir = env::var_os("NOSCAPE_MANIFEST_DIR")
            .map(PathBuf::from)
            .unwrap_or_else(|| PathBuf::from("manifests"));
        Ok(Self { host, port: port_num as u16, state_db, manifest_dir })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn loopback_addresses_are_accepted() {
        assert!(IpAddr::from_str("127.0.0.1").unwrap().is_loopback());
        assert!(IpAddr::from_str("::1").unwrap().is_loopback());
    }
    #[test]
    fn wildcard_address_is_not_loopback() {
        assert!(!IpAddr::from_str("0.0.0.0").unwrap().is_loopback());
    }
}
