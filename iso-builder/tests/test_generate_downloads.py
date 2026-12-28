"""scripts/generate-downloads.py: which published files the one-click page may link."""
import importlib.util
import re
from pathlib import Path

ROOT = Path(__file__).parents[1]
spec = importlib.util.spec_from_file_location("generate_downloads", ROOT / "scripts/generate-downloads.py")
gen = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gen)


def test_no_prebuilt_iso_is_ever_linked(tmp_path, monkeypatch):
    # R2 holds no ISOs: a link would be a 404 on the main button.
    out = tmp_path / "downloads.json"
    monkeypatch.setattr(gen, "fetch_json", lambda url, token=None: [])
    monkeypatch.setattr(gen.sys, "argv", ["generate-downloads.py", "--out", str(out)])
    assert gen.main() == 0
    doc = gen.json.loads(out.read_text())
    assert doc["schemaVersion"] == 1 and doc["prebuilt"] == {}


def release(tag, assets, draft=False, prerelease=False, repo="escape-hatch"):
    return {"tag_name": tag, "draft": draft, "prerelease": prerelease, "assets": [
        {"name": name, "size": 1, "state": "uploaded",
         "browser_download_url": f"https://github.com/tuna-os/{repo}/releases/download/{tag}/{name}"}
        for name in assets]}


def run_main(tmp_path, monkeypatch, lists):
    out = tmp_path / "downloads.json"
    monkeypatch.setattr(gen, "fetch_json", lambda url, token=None: lists[url])
    monkeypatch.setattr(gen.sys, "argv", ["generate-downloads.py", "--out", str(out)])
    assert gen.main() == 0
    return gen.json.loads(out.read_text())


def generate(tmp_path, monkeypatch, releases, latest, old=()):
    """Run main() and return its mediaWriter block; `latest` answers releases/latest."""
    (new_url, _), (old_url, _) = gen.RELEASE_SOURCES
    answers = {new_url: releases, old_url: list(old), gen.LATEST_RELEASE_URL: latest}

    def fetch(url, token=None):
        if isinstance(answers[url], Exception):
            raise answers[url]
        return answers[url]
    out = tmp_path / "downloads.json"
    monkeypatch.setattr(gen, "fetch_json", fetch)
    monkeypatch.setattr(gen.sys, "argv", ["generate-downloads.py", "--out", str(out)])
    assert gen.main() == 0
    return gen.json.loads(out.read_text())["mediaWriter"]


def test_latest_links_follow_new_releases_and_version_stays_with_the_pinned_url(tmp_path, monkeypatch):
    newest = release("media-writer-v1.2.0", [*gen.MEDIA_WRITER_ASSETS, "SHA256SUMS"])
    writer = generate(tmp_path, monkeypatch, [release("native-v5", ["x.zip"]), newest], newest)
    latest = "https://github.com/tuna-os/escape-hatch/releases/latest/download/"
    assert set(writer["assets"]) == set(gen.MEDIA_WRITER_ASSETS.values())
    for name, key in gen.MEDIA_WRITER_ASSETS.items():
        asset = writer["assets"][key]
        assert asset.get("latestUrl") == (None if name in gen.OPTIONAL_ASSETS else latest + name)
        # The version names the release of `url`, so the two cannot disagree.
        assert asset["url"].endswith(f"/releases/download/media-writer-v{writer['version']}/{name}")
    # The checksums must come from the same release as the file they verify.
    assert writer["latestChecksumsUrl"] == latest + "SHA256SUMS"
    assert writer["checksumsUrl"].endswith("/releases/download/media-writer-v1.2.0/SHA256SUMS")


def test_only_files_that_every_app_release_carries_get_a_latest_link():
    # A later release may leave out an optional file: its latest link is then a 404.
    workflow = (ROOT.parent / ".github/workflows/release.yml").read_text()
    required, optional = (set(re.search(rf"(?m)^ *{name}=\((.*)\)$", workflow).group(1).split())
                          for name in ("required", "optional"))
    assert required == set(gen.MEDIA_WRITER_ASSETS) - gen.OPTIONAL_ASSETS
    assert optional == gen.OPTIONAL_ASSETS


def test_no_latest_checksums_link_when_the_release_has_no_checksums(tmp_path, monkeypatch):
    newest = release("media-writer-v1.2.0", ["TunaOS-Media-Writer-macOS.dmg"])
    writer = generate(tmp_path, monkeypatch, [newest], newest)
    assert "latestUrl" in writer["assets"]["macos"]
    assert "latestChecksumsUrl" not in writer


def test_no_latest_link_unless_github_latest_is_the_chosen_release(tmp_path, monkeypatch, capsys):
    # releases/latest is repository-wide: on another release the link is a 404.
    newest = release("media-writer-v1.2.0", ["TunaOS-Media-Writer-macOS.dmg", "SHA256SUMS"])
    # v1.0.0: windows-winui-preview.yml gives latest to a full Windows release.
    for latest in (release("v1.0.0", ["TunaOS-Installer.exe"]), release("bootc-migrate-v5", ["x.zip"]), OSError("503")):
        writer = generate(tmp_path, monkeypatch, [newest], latest)
        assert "latestUrl" not in writer["assets"]["macos"]
        assert "latestChecksumsUrl" not in writer
        assert writer["assets"]["macos"]["url"] == newest["assets"][0]["browser_download_url"]
        assert "::warning::" in capsys.readouterr().out


def test_a_release_from_before_the_move_gets_no_latest_link(tmp_path, monkeypatch):
    # Same tag in both repositories: the latest link would leave the chosen one.
    old = release("media-writer-v0.2.0", ["TunaOS-Media-Writer-macOS.dmg"], repo="iso-builder")
    writer = generate(tmp_path, monkeypatch, [], release("media-writer-v0.2.0", []), old=[old])
    assert writer["version"] == "0.2.0"
    assert "latestUrl" not in writer["assets"]["macos"]


def test_legacy_iso_builder_release_is_used_until_the_monorepo_publishes(tmp_path, monkeypatch):
    (new_url, _), (old_url, _) = gen.RELEASE_SOURCES
    old = [release("media-writer-v0.2.0", ["TunaOS-Media-Writer-macOS.dmg"], repo="iso-builder")]
    doc = run_main(tmp_path, monkeypatch, {new_url: [], old_url: old})
    assert doc["mediaWriter"]["version"] == "0.2.0" and doc["sources"]["mediaWriter"] == old_url
    assert doc["mediaWriter"]["assets"]["macos"]["url"].startswith("https://github.com/tuna-os/iso-builder/")
    new = [release("media-writer-v0.3.0", ["TunaOS-Media-Writer-macOS.dmg"])]
    doc = run_main(tmp_path, monkeypatch, {new_url: new, old_url: old})
    assert doc["mediaWriter"]["version"] == "0.3.0" and doc["sources"]["mediaWriter"] == new_url


def test_escape_hatch_release_with_renamed_download_urls_is_used(tmp_path, monkeypatch):
    new_url = "https://api.github.com/repos/tuna-os/escape-hatch/releases?per_page=30"
    old_url = "https://api.github.com/repos/tuna-os/iso-builder/releases?per_page=30"
    newest = [release("media-writer-v0.26.1", ["TunaOS-Media-Writer-macOS.dmg"], repo="escape-hatch")]
    doc = run_main(tmp_path, monkeypatch, {new_url: newest, old_url: []})

    assert doc["mediaWriter"]["version"] == "0.26.1"
    assert doc["sources"]["mediaWriter"] == new_url
    assert doc["mediaWriter"]["assets"]["macos"]["url"].startswith(
        "https://github.com/tuna-os/escape-hatch/releases/download/"
    )


def test_an_asset_must_be_hosted_by_the_release_list_it_came_from():
    (_, new_host), (_, old_host) = gen.RELEASE_SOURCES
    old = [release("media-writer-v0.2.0", ["TunaOS-Media-Writer-macOS.dmg"], repo="iso-builder")]
    assert gen.media_writer_from_releases(old, host=new_host) is None
    assert gen.media_writer_from_releases(old, host=old_host)["version"] == "0.2.0"


def test_media_writer_uses_newest_published_release_with_known_assets():
    releases = [
        release("media-writer-v2.0.0", ["TunaOS-Media-Writer-macOS.dmg"], draft=True),
        release("media-writer-v1.9.0-rc1", ["TunaOS-Media-Writer-macOS.dmg"], prerelease=True),
        release("native-v5", ["TunaOS-Media-Writer-macOS.dmg"]),
        release("media-writer-v1.2.0", ["TunaOS-Media-Writer-Windows-x64.msi", "TunaOS-Media-Writer-Linux-x86_64.flatpak", "notes.txt"]),
        release("media-writer-v1.1.0", ["TunaOS-Media-Writer-macOS.dmg"]),
    ]
    writer = gen.media_writer_from_releases(releases)
    assert writer["version"] == "1.2.0"
    assert sorted(writer["assets"]) == ["linux-x86_64", "windows-x64"]


def test_checksums_asset_url_is_written_separately_from_download_assets(tmp_path, monkeypatch):
    rel = release("media-writer-v1.0.0", ["TunaOS-Media-Writer-Windows-x64.msi", "SHA256SUMS"])
    new_url, _ = gen.RELEASE_SOURCES[0]

    doc = run_main(tmp_path, monkeypatch, {new_url: [rel]})
    writer = doc["mediaWriter"]

    assert writer["checksumsUrl"] == rel["assets"][1]["browser_download_url"]
    assert "SHA256SUMS" not in writer["assets"]


def test_no_media_writer_release_means_no_app_route():
    assert gen.media_writer_from_releases([release("v1", ["x.zip"])]) is None


def test_assets_hosted_outside_the_escape_hatch_repository_are_not_linked():
    rel = release("media-writer-v1.0.0", ["TunaOS-Media-Writer-macOS.dmg"])
    rel["assets"][0]["browser_download_url"] = rel["assets"][0]["browser_download_url"].replace(
        "tuna-os/escape-hatch", "tuna-os/iso-builder")
    assert gen.media_writer_from_releases([rel]) is None


def test_only_trusted_signing_hides_the_first_launch_hint():
    rel = release("media-writer-v1.0.0", ["TunaOS-Media-Writer-macOS.dmg", "TunaOS-Media-Writer-Windows-x64.msi",
                                          "TunaOS-Media-Writer-Linux-x86_64.flatpak", "signing.json"])
    signing = {"schemaVersion": 1, "macos": "developer-id-notarized", "windows-x64": "unsigned", "linux-x86_64": "unsigned"}
    writer = gen.media_writer_from_releases([rel], fetch=lambda url: signing)
    assert {k: v["signed"] for k, v in writer["assets"].items()} == {"macos": True, "windows-x64": False, "linux-x86_64": False}

    def broken(url):
        raise OSError("404")
    for fetch in (broken, lambda url: {"macos": "adhoc"}):
        writer = gen.media_writer_from_releases([rel], fetch=fetch)
        assert not any(v["signed"] for v in writer["assets"].values())

    unsigned_release = release("media-writer-v1.0.0", ["TunaOS-Media-Writer-macOS.dmg"])
    assert gen.media_writer_from_releases([unsigned_release], fetch=broken)["assets"]["macos"]["signed"] is False
