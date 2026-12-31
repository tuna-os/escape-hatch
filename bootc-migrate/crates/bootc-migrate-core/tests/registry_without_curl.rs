//! Registry access on a system that has no `curl`, such as a migrated Debian
//! system (#1114). The test runs itself again with an empty `PATH`, so no
//! program is found, and talks to a registry on the loopback address.

use std::io::{BufRead, BufReader, Write};
use std::net::TcpListener;
use std::process::Command;

use bootc_migrate_core::registry::resolve_image_digests;

const CHILD: &str = "BOOTC_MIGRATE_TEST_NO_CURL_CHILD";
const MANIFEST: &str = r#"{"mediaType":"application/vnd.oci.image.manifest.v1+json","layers":[]}"#;

/// Serve `/v2/` and one manifest until the process ends.
fn serve(listener: TcpListener) {
    for stream in listener.incoming() {
        let mut stream = stream.expect("accept");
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
    let listener = TcpListener::bind("127.0.0.1:0").expect("bind");
    let port = listener.local_addr().expect("address").port();
    std::thread::spawn(move || serve(listener));
    let output = Command::new(std::env::current_exe().expect("test binary"))
        .args(["--exact", "registry_access_needs_no_curl", "--nocapture"])
        .env("PATH", "")
        .env(CHILD, format!("127.0.0.1:{port}/org/image:latest"))
        .env("no_proxy", "127.0.0.1")
        .env("NO_PROXY", "127.0.0.1")
        .output()
        .expect("run the test binary");
    assert!(
        output.status.success(),
        "{}{}",
        String::from_utf8_lossy(&output.stdout),
        String::from_utf8_lossy(&output.stderr)
    );
}
