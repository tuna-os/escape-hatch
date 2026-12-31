//! The proxy for a registry request, chosen from the environment by the rules
//! of `curl`, which the registry access used before (#1114). `ureq` has rules
//! of its own, so it never reads the environment here.

use anyhow::{Context, Result};
use std::net::IpAddr;
use ureq::Proxy;
use ureq::http::Uri;

/// The proxy for `url`, or `None` for a direct connection. `var` reads one
/// environment variable.
pub(crate) fn proxy_for(url: &Uri, var: impl Fn(&str) -> Option<String>) -> Result<Option<Proxy>> {
    // An empty variable counts as unset. `HTTP_PROXY` is not read: a CGI
    // server sets it from a request header.
    let first = |names: &[&'static str]| {
        names.iter().find_map(|&name| {
            var(name)
                .filter(|value| !value.is_empty())
                .map(|value| (name, value))
        })
    };
    let names: &[&str] = if url.scheme_str() == Some("http") {
        &["http_proxy", "all_proxy", "ALL_PROXY"]
    } else {
        &["https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"]
    };
    let Some((name, value)) = first(names) else {
        return Ok(None);
    };
    let host = url.host().unwrap_or_default();
    if first(&["no_proxy", "NO_PROXY"]).is_some_and(|(_, list)| bypasses(&list, host)) {
        return Ok(None);
    }
    // The value can hold a password, so the error names the variable only.
    Proxy::new(&proxy_url(&value))
        .map(Some)
        .with_context(|| format!("the proxy in {name} is not usable"))
}

/// `value` with the scheme and port that `curl` takes when it has none.
fn proxy_url(value: &str) -> String {
    let (scheme, rest) = value.split_once("://").unwrap_or(("http", value));
    let scheme = match scheme.to_ascii_lowercase().as_str() {
        "socks" => "socks4".to_string(),
        other => other.to_string(),
    };
    let authority = rest.split('/').next().unwrap_or_default();
    let host_port = authority.rsplit('@').next().unwrap_or_default();
    let has_port = host_port
        .rsplit(']')
        .next()
        .is_some_and(|tail| tail.contains(':'));
    if has_port {
        format!("{scheme}://{authority}")
    } else {
        let port = if scheme == "https" { 443 } else { 1080 };
        format!("{scheme}://{authority}:{port}")
    }
}

/// Whether the `NO_PROXY` list covers `host`: `*`, the host itself, a domain
/// above it, or an address block that holds it.
fn bypasses(list: &str, host: &str) -> bool {
    let bare = |name: &str| {
        name.trim_start_matches('.')
            .trim_end_matches('.')
            .trim_start_matches('[')
            .trim_end_matches(']')
            .to_ascii_lowercase()
    };
    let host = bare(host);
    let address: Option<IpAddr> = host.parse().ok();
    list.split([',', ' ', '\t'])
        .filter(|entry| !entry.is_empty())
        .any(|entry| {
            if entry == "*" {
                return true;
            }
            match address {
                Some(address) => {
                    let (net, bits) = entry.split_once('/').unwrap_or((entry, ""));
                    bare(net)
                        .parse()
                        .is_ok_and(|net| in_block(address, net, bits))
                }
                None => {
                    let entry = bare(entry);
                    host == entry || host.ends_with(&format!(".{entry}"))
                }
            }
        })
}

/// Whether `address` is in the block `net`/`bits`. No `bits` means one address.
fn in_block(address: IpAddr, net: IpAddr, bits: &str) -> bool {
    let (address, net, width) = match (address, net) {
        (IpAddr::V4(a), IpAddr::V4(n)) => (u128::from(a.to_bits()), u128::from(n.to_bits()), 32),
        (IpAddr::V6(a), IpAddr::V6(n)) => (a.to_bits(), n.to_bits(), 128),
        _ => return false,
    };
    let bits = if bits.is_empty() {
        width
    } else {
        match bits.parse::<u32>() {
            Ok(bits) if bits <= width => bits,
            _ => return false,
        }
    };
    (address ^ net).checked_shr(width - bits).unwrap_or(0) == 0
}

#[cfg(test)]
mod tests {
    use super::*;

    fn chosen(url: &str, env: &[(&str, &str)]) -> Option<String> {
        let url: Uri = url.parse().unwrap();
        proxy_for(&url, |name| {
            env.iter()
                .find(|(n, _)| *n == name)
                .map(|(_, v)| v.to_string())
        })
        .unwrap()
        .map(|p| format!("{} {}:{}", p.protocol(), p.host(), p.port()))
    }

    #[test]
    fn variables_as_curl_reads_them() {
        let https = "https://ghcr.io/v2/";
        let http = "http://localhost:5000/v2/";
        for (url, env, want) in [
            (https, &[][..], None),
            (
                https,
                &[("ALL_PROXY", "http://all:1"), ("HTTPS_PROXY", "http://s:2")],
                Some("HTTP s:2"),
            ),
            (
                https,
                &[
                    ("HTTPS_PROXY", "http://upper:1"),
                    ("https_proxy", "http://lower:2"),
                ],
                Some("HTTP lower:2"),
            ),
            (https, &[("HTTP_PROXY", "a:1"), ("http_proxy", "b:2")], None),
            (http, &[("HTTP_PROXY", "a:1")], None),
            (http, &[("http_proxy", "b:2")], Some("HTTP b:2")),
            (http, &[("https_proxy", "b:2")], None),
            (
                https,
                &[("https_proxy", ""), ("ALL_PROXY", "a:1")],
                Some("HTTP a:1"),
            ),
            (https, &[("https_proxy", "proxy")], Some("HTTP proxy:1080")),
            (
                https,
                &[("https_proxy", "http://u:p@proxy/")],
                Some("HTTP proxy:1080"),
            ),
            (
                https,
                &[("https_proxy", "https://proxy")],
                Some("HTTPS proxy:443"),
            ),
            (
                https,
                &[("https_proxy", "http://[::1]")],
                Some("HTTP [::1]:1080"),
            ),
            (https, &[("ALL_PROXY", "socks://p:9")], Some("SOCKS4 p:9")),
            (https, &[("ALL_PROXY", "socks5://p:9")], Some("SOCKS5 p:9")),
            (
                https,
                &[("ALL_PROXY", "socks5h://p:9")],
                Some("SOCKS5h p:9"),
            ),
        ] {
            assert_eq!(chosen(url, env).as_deref(), want, "{url} {env:?}");
        }
    }

    #[test]
    fn no_proxy_as_curl_reads_it() {
        for (list, host, direct) in [
            ("example.com", "example.com", true),
            ("example.com", "cdn.Example.com", true),
            (".example.com", "example.com", true),
            ("example.com", "badexample.com", false),
            ("a.test, b.test", "b.test", true),
            ("*", "ghcr.io", true),
            ("10.0.0.0/8", "10.1.2.3", true),
            ("10.0.0.0/8", "11.1.2.3", false),
            ("127.0.0.1", "127.0.0.1", true),
            ("0.0.1", "127.0.0.1", false),
            ("::1", "[::1]", true),
        ] {
            assert_eq!(bypasses(list, host), direct, "{list} {host}");
        }
    }

    #[test]
    fn an_unusable_proxy_is_an_error_that_hides_its_value() {
        let url: Uri = "https://ghcr.io/".parse().unwrap();
        let error = proxy_for(&url, |name| {
            (name == "https_proxy").then(|| "ftp://user:secret@p:1".to_string())
        })
        .unwrap_err();
        let error = format!("{error:#}");
        assert!(
            error.contains("https_proxy") && !error.contains("secret"),
            "{error}"
        );
    }
}
