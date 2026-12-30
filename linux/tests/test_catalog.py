from tunaos_media_writer.catalog import Catalog, Target, host_platform, variant_label

AMD64 = "linux/amd64"


def synthetic():
    return Catalog.from_event(
        {
            "defaultTarget": "yellowfin:gnome:linux/amd64",
            "desktops": [
                {"id": "gnome", "label": "GNOME", "description": "Clean"},
                {"id": "kde", "label": "KDE Plasma"},
                {"id": "niri", "label": "Niri"},
            ],
            "bases": [{"id": "yellowfin", "label": "AlmaLinux Kitten 10"}, {"id": "bonito", "label": "Fedora 44"}],
            "targets": [
                {"id": "yellowfin:gnome:linux/amd64", "base": "yellowfin", "desktop": "gnome", "platform": AMD64,
                 "edition": "standard", "hardware": "generic", "compressedSize": 10},
                {"id": "bonito:gnome:linux/amd64", "base": "bonito", "desktop": "gnome", "platform": AMD64},
                {"id": "bonito:kde:linux/amd64", "base": "bonito", "desktop": "kde", "platform": AMD64},
                {"id": "yellowfin:kde-nvidia:linux/amd64", "base": "yellowfin", "desktop": "kde",
                 "platform": AMD64, "edition": "nvidia"},
                {"id": "bonito:niri:linux/arm64", "base": "bonito", "desktop": "niri", "platform": "linux/arm64"},
                {"id": "bonito:niri:apple", "base": "bonito", "desktop": "niri", "platform": AMD64,
                 "hardware": "apple-t2"},
            ],
        }
    )


def test_only_standard_generic_host_targets_are_offered():
    catalog = synthetic()
    assert [d.id for d in catalog.desktops_for(AMD64)] == ["gnome", "kde"]
    assert [d.id for d in catalog.desktops_for("linux/arm64")] == ["niri"]
    assert [b.id for b in catalog.bases_for("kde", AMD64)] == ["bonito"]  # the nvidia edition is not default


def test_default_selection_follows_catalog_default_then_order():
    catalog = synthetic()
    assert catalog.default_desktop(AMD64) == "gnome"
    assert catalog.default_base_for("gnome", AMD64) == "yellowfin"
    # yellowfin has no standard KDE target, so the first base offering KDE wins.
    assert catalog.default_base_for("kde", AMD64) == "bonito"
    assert catalog.default_desktop("linux/arm64") == "niri"
    assert catalog.default_desktop("linux/riscv64") is None


def test_switching_desktop_keeps_the_base_then_the_default_base_then_the_first():
    catalog = synthetic()
    kde, gnome = catalog.target("bonito:kde:linux/amd64"), catalog.target("yellowfin:gnome:linux/amd64")
    # Bonito offers GNOME too, so a switch from Bonito KDE to GNOME stays on Bonito.
    assert catalog.default_base_for("gnome", AMD64, kde.base) == "bonito"
    # The base of what was selected does not offer KDE: the first base wins.
    assert catalog.default_base_for("kde", AMD64, gnome.base) == "bonito"
    bonito_default = Catalog(catalog.desktops, catalog.bases, catalog.targets, "bonito:gnome:linux/amd64")
    assert bonito_default.default_desktop(AMD64) == "gnome"
    assert bonito_default.default_base_for("gnome", AMD64) == "bonito"


def with_results():
    """GNOME passed on Fedora only; its NVIDIA and ARM images and all of KDE have no test."""
    def target(id, tested, **more):
        base, flavor, platform = id.split(":")
        return {"id": id, "base": base, "desktop": flavor.split("-")[0], "platform": platform, "tested": tested, **more}

    return Catalog.from_event({
        "generatedAt": "2026-12-22T10:47:00Z",
        "defaultTarget": "bonito:gnome:linux/amd64",
        "desktops": [{"id": "gnome", "label": "GNOME"}, {"id": "kde", "label": "KDE Plasma"}],
        "bases": [{"id": "yellowfin", "label": "AlmaLinux"}, {"id": "bonito", "label": "Fedora 44"}],
        "targets": [
            target("bonito:gnome:linux/amd64", "passed", testNote="It passed."),
            target("bonito:gnome-nvidia:linux/amd64", "untested", edition="nvidia", variant="NVIDIA"),
            target("bonito:gnome:linux/arm64", "untested", variant="ARM64"),
            target("yellowfin:gnome:linux/amd64", "untested"),
            target("bonito:kde:linux/amd64", "untested"),
        ],
        "withheld": [{"id": "yellowfin:kde:linux/amd64", "note": "It failed."}],
    })


def test_untested_images_are_listed_and_a_tested_one_is_preselected():
    catalog = with_results()
    assert [d.id for d in catalog.desktops_for(AMD64)] == ["gnome", "kde"]
    assert [b.id for b in catalog.bases_for("gnome", AMD64)] == ["yellowfin", "bonito"]
    assert catalog.default_desktop(AMD64) == "gnome"
    assert catalog.default_base_for("gnome", AMD64) == "bonito"
    # With nothing tested for a desktop, its first base is still a choice.
    assert catalog.default_base_for("kde", AMD64) == "bonito"


def test_a_failed_image_is_never_a_choice():
    catalog = with_results()
    assert catalog.target("yellowfin:kde:linux/amd64") is None
    assert [b.id for b in catalog.bases_for("kde", AMD64)] == ["bonito"]
    assert catalog.withheld == {"yellowfin:kde:linux/amd64": "It failed."}


def test_the_date_of_the_results_needs_results():
    assert with_results().tested_on.isoformat() == "2026-12-22"
    assert synthetic().tested_on is None


def test_the_plain_image_for_this_computer_has_no_variant():
    arm = Target("bonito:gnome:linux/arm64", "bonito", "gnome", "linux/arm64", variant="ARM64")
    assert variant_label(arm, "linux/arm64") == ""
    assert variant_label(arm, "linux/amd64") == "ARM64"


def test_host_platform_mapping():
    assert host_platform("x86_64") == "linux/amd64"
    assert host_platform("aarch64") == "linux/arm64"
    assert host_platform("riscv64") == "linux/riscv64"


def test_fixture_catalog(catalog_event):
    catalog = Catalog.from_event(catalog_event)
    assert [d.id for d in catalog.desktops_for(AMD64)] == ["gnome", "kde", "cosmic", "niri", "xfce"]
    assert catalog.default_desktop(AMD64) == "gnome"
    target = catalog.target_for(catalog.default_base_for("gnome", AMD64), "gnome", AMD64)
    assert target.id == "yellowfin:gnome:linux/amd64"
    assert target.image == "ghcr.io/tuna-os/yellowfin:gnome"


def test_malformed_catalog_entries_are_dropped():
    catalog = Catalog.from_event({"desktops": [{"label": "no id"}, "x"], "targets": None})
    assert catalog.desktops == () and catalog.targets == ()


# A pinned installer image is offered on its target, and a malformed pin
# reads as no pin. The pin values are Ohio's published installer image
# (image-installer run 49049779386).
OHIO_PIN = {
    "ref": "ghcr.io/tuna-os/ohio-installer:ohio-tuna-20261213",
    "manifestDigest": "sha256:a886d4719f2a6384989471762e52c4cebaa63d3c1d4ab47085bbebd99ec8a7ed",
    "sha256": "sha256:327cabd40d2e7fac48affaad686b49639bcfbfb0547bbae4c1a573e070dc9921",
    "sizeBytes": 22579003904,
    "receiptDigest": "sha256:111da880268b37131ffcff2c08de15b66c895ce835e00670c0b59b428ad964f6",
    "cosignIdentity": "https://github.com/tuna-os/tunaOS/.github/workflows/image-installer.yml@c8eb42170503ea21e9f3d93e373df78ec612906f",
}


def test_installer_pin_offered_and_malformed_pins_dropped():
    catalog = Catalog.from_event(
        {
            "desktops": [{"id": "tuna", "label": "Tuna Desktop"}],
            "bases": [{"id": "ohio", "label": "GNOME OS"}],
            "targets": [
                {"id": "ohio:tuna:linux/amd64", "base": "ohio", "desktop": "tuna", "platform": AMD64,
                 "image": "ghcr.io/tuna-os/ohio:stable", "installer": OHIO_PIN},
                {"id": "plain:tuna:linux/amd64", "base": "plain", "desktop": "tuna", "platform": AMD64},
            ],
        }
    )
    pinned = catalog.target("ohio:tuna:linux/amd64")
    assert pinned.installer is not None
    assert pinned.installer.ref == "ghcr.io/tuna-os/ohio-installer:ohio-tuna-20261213"
    assert pinned.installer.manifest_digest == "sha256:a886d4719f2a6384989471762e52c4cebaa63d3c1d4ab47085bbebd99ec8a7ed"
    assert pinned.installer.size_bytes == 22579003904
    assert catalog.target("plain:tuna:linux/amd64").installer is None

    for bad in (
        {**OHIO_PIN, "ref": "not a ref"},
        {**OHIO_PIN, "manifestDigest": "nope"},
        {**OHIO_PIN, "sizeBytes": 0},
        {**OHIO_PIN, "sizeBytes": 1.5},
        {k: v for k, v in OHIO_PIN.items() if k != "receiptDigest"},
        {**OHIO_PIN, "cosignIdentity": "  "},
        "ghcr.io/tuna-os/ohio-installer:ohio-tuna-20261213",
    ):
        catalog = Catalog.from_event(
            {"targets": [{"id": "t", "base": "b", "desktop": "d", "platform": AMD64, "installer": bad}]}
        )
        assert catalog.targets[0].installer is None, bad
