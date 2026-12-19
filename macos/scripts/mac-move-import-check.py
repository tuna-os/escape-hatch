#!/usr/bin/env python3
"""Check a Linux home after the wootc importers read a Mac moving box.

usage: mac-move-import-check.py BOX USER

BOX is the mounted box, with tunaos-move.json (written by the macOS
exporter). The expected values come from that manifest and from the box's
slurp.json, never from sentences. Output: one line per observation,
"RESULT<TAB>PASS|FAIL<TAB><category><TAB><detail>", then a summary. The exit
status is 1 when any observation failed.
"""
import hashlib
import json
import os
import pwd
import subprocess
import sys
import unicodedata

BOX, USER = sys.argv[1], sys.argv[2]
HOME = pwd.getpwnam(USER).pw_dir
UID = pwd.getpwnam(USER).pw_uid
FOLDERS = ["Desktop", "Documents", "Downloads", "Pictures", "Music", "Videos"]
failures = 0


def emit(ok, category, detail):
    global failures
    if not ok:
        failures += 1
    print(f"RESULT\t{'PASS' if ok else 'FAIL'}\t{category}\t{detail}", flush=True)


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def find(path):
    """The path, or the same path with the other Unicode normal form."""
    for form in (None, "NFC", "NFD"):
        candidate = path if form is None else unicodedata.normalize(form, path)
        if os.path.lexists(candidate):
            return candidate
    return None


def same_file(category, expected, target):
    found = find(target)
    if found is None:
        emit(False, category, f"missing: {target}")
        return False
    size, digest = os.path.getsize(found), sha256(found)
    ok = size == expected["size"] and digest == expected["sha256"]
    emit(ok, category, f"{os.path.relpath(found, HOME)} size={size} sha256={'match' if ok else digest}")
    return ok


def is_mountpoint(path):
    return subprocess.run(["mountpoint", "-q", path]).returncode == 0


manifest = json.load(open(os.path.join(BOX, "tunaos-move.json")))
emit(manifest.get("source") == "macos", "manifest", f"source={manifest.get('source')}")
emit(manifest.get("mode") == "copy-in", "manifest", f"mode={manifest.get('mode')}")
profile = manifest["profile"]
entries = manifest["files"]
by_category = {}
for entry in entries:
    by_category.setdefault(entry["category"], []).append(entry)

# Files: copied in (D2), not bind mounts, the bytes of the box, owned by the user.
prefix = f"Users/{profile}/"
for folder in FOLDERS:
    target = os.path.join(HOME, folder)
    emit(os.path.isdir(target) and not is_mountpoint(target), "files",
         f"{folder} is a real folder (copy-in), not a bind mount")
for entry in by_category.get("files", []):
    relative = entry["path"][len(prefix):]
    target = os.path.join(HOME, relative)
    if same_file("files", entry, target):
        found = find(target)
        emit(os.stat(found).st_uid == UID, "files", f"{relative} belongs to {USER}")
emit(bool(by_category.get("files")), "files", f"{len(by_category.get('files', []))} files in the manifest")

# Firefox: the profile is imported and registered.
firefox = os.path.join(HOME, ".mozilla/firefox")
imported = [d for d in os.listdir(firefox) if os.path.isdir(os.path.join(firefox, d))] if os.path.isdir(firefox) else []
emit(bool(imported), "firefox", f"profiles: {imported}")
for entry in by_category.get("firefox", []):
    if "/Profiles/" not in entry["path"]:
        continue
    name = entry["path"].split("/Profiles/", 1)[1].split("/", 1)[1]
    matches = [os.path.join(firefox, d, name) for d in imported if os.path.exists(os.path.join(firefox, d, name))]
    if matches:
        same_file("firefox", entry, matches[0])
    else:
        emit(False, "firefox", f"{name} is in no imported profile")
ini = os.path.join(firefox, "profiles.ini")
emit(os.path.isfile(ini) and any(d in open(ini).read() for d in imported), "firefox", "profiles.ini names the import")

# Chrome and Edge: bookmarks and history, into each browser's own profile.
for category, profile in (("chrome", ".config/google-chrome/Default"), ("edge", ".config/microsoft-edge/Default")):
    for entry in by_category.get(category, []):
        name = entry["path"].rsplit("/", 1)[1]
        same_file(category, entry, os.path.join(HOME, profile, name))
emit(len(by_category.get("edge", [])) == 2, "edge", f"{len(by_category.get('edge', []))} Edge files in the box (Bookmarks, History)")

# Fonts: through the Office bridge, into the user's font folder.
for entry in by_category.get("fonts", []):
    name = entry["path"].rsplit("/", 1)[1]
    same_file("fonts", entry, os.path.join(HOME, ".local/share/fonts", name))

# Wi-Fi: a NetworkManager keyfile; the cleartext XML is gone from the box.
for entry in by_category.get("wifi", []):
    ssid = entry["path"].rsplit("/", 1)[1][:-len(".xml")]
    keyfile = f"/etc/NetworkManager/system-connections/{ssid}.nmconnection"
    text = open(keyfile).read() if os.path.isfile(keyfile) else ""
    emit(f"ssid={ssid}\n" in text, "wifi", f"{keyfile} names the network")
    emit("key-mgmt=wpa-psk" in text and "\npsk=" in text, "wifi", "WPA2 personal with its key")
    emit(not os.path.exists(os.path.join(BOX, entry["path"])), "wifi", "the cleartext export is destroyed")

# Look and identity: slurp.json in the box.
slurp_path = os.path.join(BOX, "wootc/install/slurp/slurp.json")
slurp = json.load(open(slurp_path)) if os.path.isfile(slurp_path) else {}
look = open("/tmp/look.txt").read() if os.path.isfile("/tmp/look.txt") else ""
if "look" in by_category:
    emit(bool(slurp.get("wallpaper")) and slurp["wallpaper"] in look, "look", "the wallpaper command names the box picture")
    emit(slurp.get("darkMode") != "true" or "prefer-dark" in look, "look", "dark mode")
    emit(not slurp.get("accentColor") or "accent-color" in look, "look", f"accent {slurp.get('accentColor')}")
    # macOS has no taskbar pins: the dock keeps the image defaults.
    emit("favorite-apps ['']" not in look and "favorite-apps" not in look, "look", "the dock is untouched")
if "identity" in by_category or slurp.get("fullName"):
    identity = json.load(open("/tmp/identity.json")) if os.path.isfile("/tmp/identity.json") else {}
    for key in ("fullName", "timezone", "keyboardLayout"):
        emit(identity.get(key) == slurp.get(key), "identity", f"{key}={identity.get(key)}")
    emit(identity.get("password", {}).get("migratable") is False, "identity", "the password never moves")

# Apps: the list is in the box for the app map (D13).
apps_path = os.path.join(BOX, "macos/apps.json")
if "apps" in by_category:
    apps = json.load(open(apps_path)) if os.path.isfile(apps_path) else {}
    emit(apps.get("source") == "macos" and bool(apps.get("apps")), "apps", f"{len(apps.get('apps', []))} apps listed")
    # wootc-detect-apps matched each bundle ID that the catalog knows (D13).
    catalog_path = "/usr/lib/wootc/migration/lib/app-catalog.json"
    catalog = json.load(open(catalog_path)).get("applications", []) if os.path.isfile(catalog_path) else []
    by_bundle = {b.lower(): a for a in catalog for b in a.get("match", {}).get("macosBundleId", [])}
    bridge_path = os.path.join(HOME, ".config/wootc/bridge-apps.json")
    bridge = json.load(open(bridge_path)) if os.path.isfile(bridge_path) else {}
    found = {a.get("app"): a.get("flatpak") for a in bridge.get("apps", [])}
    known = [by_bundle[a["bundleId"].lower()] for a in apps.get("apps", []) if a.get("bundleId", "").lower() in by_bundle]
    emit(bool(known), "apps", f"{len(known)} listed apps are in the catalog")
    for app in known:
        emit(found.get(app["id"]) == app["flatpak"], "apps", f"{app['id']} -> {found.get(app['id'])}")

print(f"SUMMARY\t{failures} failed")
sys.exit(1 if failures else 0)
