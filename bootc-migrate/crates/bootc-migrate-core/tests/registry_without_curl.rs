//! Registry access on a system that has no `curl`, such as a migrated Debian
//! system (#1114). The test runs itself again with an empty `PATH`, so no
//! program is found, and talks to a registry on the loopback address.

use std::io::{BufRead, BufReader, Read, Write};
use std::net::{TcpListener, TcpStream};
use std::process::Command;

use bootc_migrate_core::registry::resolve_image_digests;

const CHILD: &str = "BOOTC_MIGRATE_TEST_NO_CURL_CHILD";
const MANIFEST: &str = r#"{"mediaType":"application/vnd.oci.image.manifest.v1+json","layers":[]}"#;

/// The part of a SOCKS5 proxy that comes before the request: no password, one
/// CONNECT to an IPv4 address.
fn socks5_handshake(stream: &mut TcpStream) {
    let mut greeting = [0; 2];
    stream.read_exact(&mut greeting).expect("greeting");
    assert_eq!(greeting[0], 5);
    let mut methods = vec![0; usize::from(greeting[1])];
    stream.read_exact(&mut methods).expect("methods");
    stream.write_all(&[5, 0]).expect("method");
    let mut connect = [0; 10];
    stream.read_exact(&mut connect).expect("connect");
    assert_eq!(connect[..4], [5, 1, 0, 1]);
    stream
        .write_all(&[5, 0, 0, 1, 0, 0, 0, 0, 0, 0])
        .expect("reply");
}

/// Serve `/v2/` and one manifest until the process ends. With `socks`, answer
/// as a SOCKS5 proxy with the registry behind it.
fn serve(listener: TcpListener, socks: bool) {
    for stream in listener.incoming() {
        let mut stream = stream.expect("accept");
        if socks {
            socks5_handshake(&mut stream);
        }
        let mut reader = BufReader::new(stream.try_clone().expect("clone"));
        let mut request = String::new();
        reader.read_line(&mut request).expect("request line");
        let mut header = String::new();
        while reader.read_line(&mut header).expect("header") > 2 {
            header.clear();
        }
        let path = request.split_whitespace().nth(1).unwrap_or("");
        let (status, body) = match path {
            "/v2/" => ("200 OK", "{}"),
            "/v2/org/image/manifests/latest" => ("200 OK", MANIFEST),
            _ => ("404 Not Found", ""),
        };
        write!(
            stream,
            "HTTP/1.1 {status}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
            body.len()
        )
        .expect("response");
    }
}

/// Run the test `name` again in a child with `env` set, and check its result.
fn run_again(name: &str, image: String, env: &[(&str, &str)]) {
    let mut command = Command::new(std::env::current_exe().expect("test binary"));
    command
        .args(["--exact", name, "--nocapture"])
        .env(CHILD, image);
    for proxy in [
        "http_proxy",
        "all_proxy",
        "ALL_PROXY",
        "no_proxy",
        "NO_PROXY",
    ] {
        command.env_remove(proxy);
    }
    let output = command
        .envs(env.iter().copied())
        .output()
        .expect("run the test binary");
    assert!(
        output.status.success(),
        "{}{}",
        String::from_utf8_lossy(&output.stdout),
        String::from_utf8_lossy(&output.stderr)
    );
}

fn start(socks: bool) -> u16 {
    let listener = TcpListener::bind("127.0.0.1:0").expect("bind");
    let port = listener.local_addr().expect("address").port();
    std::thread::spawn(move || serve(listener, socks));
    port
}

#[test]
fn registry_access_needs_no_curl() {
    if let Ok(image) = std::env::var(CHILD) {
        assert!(Command::new("curl").arg("--version").output().is_err());
        let digests = resolve_image_digests(&image).expect("the registry answers");
        assert!(digests.top.starts_with("sha256:"));
        let missing = resolve_image_digests(&format!("{image}-absent")).unwrap_err();
        assert!(format!("{missing:#}").contains("404"), "{missing:#}");
        return;
    }
    let port = start(false);
    run_again(
        "registry_access_needs_no_curl",
        format!("127.0.0.1:{port}/org/image:latest"),
        &[("PATH", "")],
    );
}

/// A SOCKS proxy worked with `curl`, so it must still work.
#[test]
fn registry_access_goes_through_a_socks_proxy() {
    if let Ok(image) = std::env::var(CHILD) {
        resolve_image_digests(&image).expect("the registry answers through the proxy");
        return;
    }
    let proxy = format!("socks5h://127.0.0.1:{}", start(true));
    // Nothing listens on port 1: only the proxy can answer.
    run_again(
        "registry_access_goes_through_a_socks_proxy",
        "127.0.0.1:1/org/image:latest".to_string(),
        &[("ALL_PROXY", &proxy)],
    );
}
