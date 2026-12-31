//! The HTTP client of the registry access, in this process: a migrated system
//! need not have `curl` (#1114).
//!
//! The transport policy is here. Only a URL that the caller marks as local may
//! start over plain HTTP, and a redirect must always use HTTPS. No
//! configuration file is read. TLS is OpenSSL with the system CA store. The
//! proxy variables apply as for `curl` (see [`crate::registry_proxy`]).

use crate::registry_proxy::proxy_for;
use anyhow::{Context, Result, anyhow, bail};
use std::time::Duration;
use ureq::http::{Response, Uri, header};
use ureq::tls::{RootCerts, TlsConfig, TlsProvider};

/// A connection that sends nothing for this long is given up.
const STALL_TIMEOUT: Duration = Duration::from_secs(60);
const CONNECT_TIMEOUT: Duration = Duration::from_secs(30);

/// One GET request.
#[derive(Default)]
pub(crate) struct Get<'a> {
    pub url: &'a str,
    /// For local development registries only.
    pub allow_plain_http: bool,
    pub accept: Option<&'a str>,
    pub bearer: Option<&'a str>,
    /// How many redirects to follow. With none, the 3xx answer is returned.
    pub max_redirects: u32,
    /// The limit of one request, body included.
    pub timeout: Option<Duration>,
}

impl Get<'_> {
    /// Send the request. An HTTP error status is an answer, not an error.
    pub(crate) fn send(&self) -> Result<Response<ureq::Body>> {
        let first: Uri = self
            .url
            .parse()
            .with_context(|| format!("invalid URL {}", self.url))?;
        let mut url = first.clone();
        let mut redirects = 0;
        loop {
            let plain = redirects == 0 && self.allow_plain_http;
            match url.scheme_str() {
                Some("https") => {}
                Some("http") if plain => {}
                _ => bail!("refusing to fetch {url}: only HTTPS is allowed here"),
            }
            let agent: ureq::Agent = ureq::Agent::config_builder()
                .https_only(!plain)
                .max_redirects(0)
                .max_redirects_will_error(false)
                .http_status_as_error(false)
                .timeout_resolve(Some(CONNECT_TIMEOUT))
                .timeout_connect(Some(CONNECT_TIMEOUT))
                .timeout_per_read(Some(STALL_TIMEOUT))
                .timeout_global(self.timeout)
                .user_agent(concat!("bootc-migrate/", env!("CARGO_PKG_VERSION")))
                .proxy(proxy_for(&url, |name| std::env::var(name).ok())?)
                .tls_config(
                    TlsConfig::builder()
                        .provider(TlsProvider::NativeTls)
                        .root_certs(RootCerts::PlatformVerifier)
                        .build(),
                )
                .build()
                .into();
            let mut request = agent.get(url.clone());
            if let Some(accept) = self.accept {
                request = request.header(header::ACCEPT, accept);
            }
            // A blob redirects to a storage host: the token stays behind.
            if let Some(token) = self.bearer
                && same_origin(&first, &url)
            {
                request = request.header(header::AUTHORIZATION, format!("Bearer {token}"));
            }
            let response = request
                .call()
                .with_context(|| format!("request to {url} failed"))?;
            if self.max_redirects == 0
                || !matches!(response.status().as_u16(), 301 | 302 | 303 | 307 | 308)
            {
                return Ok(response);
            }
            if redirects == self.max_redirects {
                bail!("too many redirects from {}", self.url);
            }
            let location = response
                .headers()
                .get(header::LOCATION)
                .and_then(|v| v.to_str().ok())
                .ok_or_else(|| anyhow!("redirect from {url} has no Location"))?;
            url = redirect_target(&url, location)?;
            redirects += 1;
        }
    }
}

/// The URL that the `Location` header of an answer to `from` names.
fn redirect_target(from: &Uri, location: &str) -> Result<Uri> {
    let scheme = from.scheme_str().unwrap_or("https");
    let authority = from.authority().map_or("", |a| a.as_str());
    let absolute = if location.starts_with("//") {
        format!("{scheme}:{location}")
    } else if location.starts_with('/') {
        format!("{scheme}://{authority}{location}")
    } else {
        location.to_string()
    };
    absolute
        .parse()
        .with_context(|| format!("invalid redirect from {from} to {location}"))
}

/// Whether two URLs name the same scheme, host and port.
fn same_origin(a: &Uri, b: &Uri) -> bool {
    let origin = |u: &Uri| {
        let default = if u.scheme_str() == Some("http") {
            80
        } else {
            443
        };
        (
            u.scheme_str().map(str::to_string),
            u.host().map(str::to_ascii_lowercase),
            u.port_u16().unwrap_or(default),
        )
    };
    origin(a) == origin(b)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{Read, Write};
    use std::net::TcpListener;

    #[test]
    fn plaintext_is_refused_before_connecting_unless_local() {
        // Port 1 need not exist: the policy must fail before any connection.
        let error = Get {
            url: "http://127.0.0.1:1/token",
            ..Get::default()
        }
        .send()
        .unwrap_err();
        assert!(format!("{error:#}").contains("only HTTPS"), "{error:#}");
    }

    #[test]
    fn a_redirect_to_plaintext_is_refused_even_from_a_local_registry() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!("http://{}/v2/", listener.local_addr().unwrap());
        std::thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            let _ = stream.read(&mut [0u8; 4096]).unwrap();
            stream
                .write_all(
                    b"HTTP/1.1 307 Temporary Redirect\r\nLocation: http://127.0.0.1:1/x\r\n\
                      Content-Length: 0\r\nConnection: close\r\n\r\n",
                )
                .unwrap();
        });
        let error = Get {
            url: &url,
            allow_plain_http: true,
            max_redirects: 5,
            ..Get::default()
        }
        .send()
        .unwrap_err();
        assert!(format!("{error:#}").contains("only HTTPS"), "{error:#}");
    }

    #[test]
    fn redirects_resolve_and_keep_the_token_on_one_origin_only() {
        let from: Uri = "https://ghcr.io/v2/a/blobs/x".parse().unwrap();
        for (location, want, same) in [
            ("/v2/b", "https://ghcr.io/v2/b", true),
            ("https://ghcr.io:443/c", "https://ghcr.io:443/c", true),
            (
                "https://storage.example/d?sig=1",
                "https://storage.example/d?sig=1",
                false,
            ),
            ("//storage.example/e", "https://storage.example/e", false),
            ("http://ghcr.io/f", "http://ghcr.io/f", false),
        ] {
            let to = redirect_target(&from, location).unwrap();
            assert_eq!(to.to_string(), want, "{location}");
            assert_eq!(same_origin(&from, &to), same, "{location}");
        }
    }
}
