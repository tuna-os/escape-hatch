/* TunaOS ISO Builder GUI — drives the tacklebox WASM engine (tbox.wasm).
 *
 * URL params (shareable presets, tunaOS#667):
 *   ?image=<repo:tag | host/repo:tag>   pre-fill + auto-inspect
 *   ?variant=<id>&flavor=<de>&platform=<linux/amd64|linux/amd64/v2|linux/arm64>
 *   ?flatpaks=<comma-separated ids>     override the per-DE default list
 *   ?packages=<comma-separated pkgs>    system packages via remora
 *   ?label=<VOLID>                      volume label
 *
 * A link carrying only a TunaOS ?image= (and optionally the amd64 platform),
 * as tunaos.org sends, opens the one-click view on that desktop and base
 * instead (index.html, quick-start.js).
 *
 * ?shim= and ?initrd= are NOT accepted from URLs (iso-builder#114): they
 * would let a shared link swap the registry every layer is pulled from and
 * the embedded initramfs, so a link could build a weaponized "official"
 * ISO. Non-default shim/initrd must be typed by hand.
 *
 * ?image= is held to the same rule for the same reason (iso-builder#167). A
 * host-qualified reference is dialled directly by parseImage, bypassing the
 * relay and its org allowlist, so the host inside the image value is a
 * registry swap wearing a different parameter name. Only refs that resolve
 * to the default relay are applied from a URL; ?packages= and ?flatpaks=
 * are character-checked before they reach the engine.
 */

// Deployment-owned, validated presentation policy. Never fall back to another brand.
let BUILDER_CONFIG;
try {
  if (!globalThis.TboxFlatpakDefaults) throw new Error("App defaults support is missing");
  if (document.querySelector && !globalThis.TboxExperiences) throw new Error("Deployment experiences are missing or invalid");
  BUILDER_CONFIG = globalThis.TboxBuilderConfig.validate(globalThis.TBOX_BUILDER_CONFIG);
} catch (error) {
  const main = document.querySelector?.("main");
  if (main) { main.textContent = "This builder’s configuration is missing or invalid. Contact its maintainer."; main.setAttribute("role", "alert"); }
  throw error;
}
const validFlatpakId = globalThis.TboxBuilderConfig.validFlatpakId;

function applyBuilderBranding() {
  if (!document.querySelector) return; // the catalog parity VM has no visual DOM
  const config = BUILDER_CONFIG, brand = config.brand;
  document.title = `${brand.name} ISO Builder`;
  const link = document.querySelector(".site-header .brand");
  link.textContent = ""; link.href = brand.homepage_url;
  // logo_url is the brand wordmark: it carries the name, so it replaces the text.
  if (brand.logo_url) {
    const img = document.createElement("img"); img.src = brand.logo_url; img.alt = brand.name;
    link.appendChild(img);
  } else link.appendChild(document.createTextNode(brand.name));
  const favicon = document.querySelector('link[rel="icon"]');
  if (brand.favicon_url) favicon.href = brand.favicon_url; else favicon.remove();
  const nav = document.querySelector(".site-header nav"); nav.textContent = "";
  for (const [name, url] of [["Home",brand.homepage_url],["Docs",brand.documentation_url],["Support",brand.support_url]]) {
    if (!url) continue;
    const a=document.createElement("a"); a.textContent=name; a.href=url; nav.appendChild(a);
  }
  document.querySelector("#builder-headline").textContent = config.presentation.headline;
  document.querySelector("#builder-intro").textContent = config.presentation.intro;
  const guide=document.querySelector("#installation-guide");
  guide.href=brand.documentation_url || brand.homepage_url;
  guide.textContent=`${brand.name} installation documentation`;
  if (globalThis.TboxExperiences?.id === "bluefin") {
    guide.href="https://docs.projectbluefin.io/installation/";
    document.querySelector("#writer-policy").textContent="Bluefin recommends Fedora Media Writer; Ventoy is unsupported. This experience is a preview and does not create Bluefin installation media.";
  }
  document.querySelector("#postcard-guide").href=guide.href;
  const disclaimer=document.querySelector("#builder-disclaimer");
  disclaimer.textContent=brand.disclaimer || ""; disclaimer.hidden=!brand.disclaimer;
  document.querySelector("#label").value=config.output.volume_label;
  if (config.schema_version === 1 && !config.variants.length && !config.ddi_channels?.length) {
    document.querySelector("#choose-heading").textContent="Review your image";
    document.querySelector("#desktop-help").textContent="This deployment starts from a configured container image. Check its reference and computer type before continuing.";
    document.querySelector("#variant").parentElement.hidden=true;
  }
  document.documentElement.style.setProperty("--accent",config.presentation.accent_color);
  document.documentElement.style.setProperty("--accent-soft","var(--fg)");
  const rgb=config.presentation.accent_color.slice(1).match(/../g).map(v=>parseInt(v,16)/255).map(v=>v<=.04045?v/12.92:((v+.055)/1.055)**2.4);
  const luminance=rgb[0]*.2126+rgb[1]*.7152+rgb[2]*.0722;
  document.documentElement.style.setProperty("--accent-ink",luminance>.179?"#000":"#fff");
  document.documentElement.dataset.choiceStyle=config.presentation.choice_style || "illustrated";
  document.documentElement.dataset.fontFamily=config.presentation.font_family || "system";
  if(config.presentation.colors) {
    const names={background:"--bg",surface:"--panel",text:"--fg",muted:"--dim",accent:"--accent",accent_text:"--accent-ink",border:"--border",hover_surface:"--choice-hover",focus:"--choice-focus",selected_surface:"--choice-selected"};
    for(const [key,value] of Object.entries(config.presentation.colors)) document.documentElement.style.setProperty(names[key],value);
  }
  if(config.preview_only) {
    document.querySelector("#introspect").disabled=true;
    document.querySelector("#introspect").textContent="Preview only";
    document.querySelector("#preview-note").textContent="This example does not inspect, download or build images.";
  }
}
applyBuilderBranding();
if(document.querySelector && globalThis.TboxExperiences) {
  const picker=document.querySelector("#experience");
  for(const item of globalThis.TboxExperiences.entries) {const option=document.createElement("option");option.value=item.id;option.textContent=item.name + (item.previewOnly ? " — preview only" : "");picker.appendChild(option);}
  picker.value=globalThis.TboxExperiences.id;
  picker.addEventListener("change",()=>{
    if(isOperationBusy()){picker.value=globalThis.TboxExperiences.id;return;}
    const target=globalThis.TboxExperiences.target(picker.value);
    if(target) location.assign(target);
  });
  window.addEventListener("pageshow",event=>{if(event.persisted) location.reload();});
}


let SHIM = "https://relay.tunaos.org";

function updateShim() {
  const input = $("shimurl");
  if (input && input.value.trim()) {
    SHIM = input.value.trim().replace(/\/+$/, "");
  } else {
    SHIM = "https://relay.tunaos.org";
  }
}

const DEFAULT_CATALOG_SNAPSHOT = {"coverageDigest":"sha256:55ae659567fdc582037a068f3bff3ec35a1b5a5a571dfae9a0591386e9f01d9d","generatedAt":"2026-12-19T12:12:45Z","kind":"catalog-snapshot","producerRevision":"tunaos.toml@d12a9bc6b393793ade6caffdf4616086c916cf78","schemaVersion":1,"snapshotDigest":"sha256:9997dc9f3efabf44960844ec2bcb060c03af280583e0ac9d3163c8d88448e341","targets":[{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1536601156,"desktop":"","digest":"sha256:27188f37c606370f559483336c3f43b48c92b2a058318ef1c7fe50810932a685","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:base-hwe","repository":"ghcr.io/tuna-os/albacore","tag":"base-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:ace6c72991ad91b47a877c240a641fc0c2de6756862ea44152a18e46e0bb1619","engineRevision":null,"indexDigest":"sha256:ba5bc3e1d37524c76fdca00c8c56e77b449e5c9124391b905a0bfe3ed63c2934","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:27188f37c606370f559483336c3f43b48c92b2a058318ef1c7fe50810932a685"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"albacore"},"targetKey":"albacore:base-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1531297769,"desktop":"","digest":"sha256:3806375b3c5bd2e445942890361ff7ee76fd6264dc580a96fbf28ce68df294ab","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:base-hwe","repository":"ghcr.io/tuna-os/albacore","tag":"base-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:f4e830e9608abcd85500d2d7c5d63b3d02fbf2bf7d23be71d3f85ec594314651","engineRevision":null,"indexDigest":"sha256:ba5bc3e1d37524c76fdca00c8c56e77b449e5c9124391b905a0bfe3ed63c2934","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:3806375b3c5bd2e445942890361ff7ee76fd6264dc580a96fbf28ce68df294ab"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"base-hwe","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"albacore"},"targetKey":"albacore:base-hwe:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1441207971,"desktop":"","digest":"sha256:748d53d1689bd0327b93cc2d026b5753361a63887bdb67169ce152fffa453753","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:base-hwe","repository":"ghcr.io/tuna-os/albacore","tag":"base-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:88ee94cc44521ab850c6e79a2493815bcc6129a0c4156e3d952f6359b549788f","engineRevision":null,"indexDigest":"sha256:ba5bc3e1d37524c76fdca00c8c56e77b449e5c9124391b905a0bfe3ed63c2934","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:748d53d1689bd0327b93cc2d026b5753361a63887bdb67169ce152fffa453753"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"base-hwe","hardwareScope":"generic","platform":"linux/arm64","variant":"albacore"},"targetKey":"albacore:base-hwe:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2172878242,"desktop":"","digest":"sha256:3fd676f5d422caf0dfcec057d15c02cc1cbf02101c4f4358ba0e18af00ef3c5d","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:base-nvidia","repository":"ghcr.io/tuna-os/albacore","tag":"base-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:70fd158184fbabe0bb0e9fb1c2158b81173c4a8fef6ad9e3c59bc41463f8879a","engineRevision":null,"indexDigest":"sha256:06a217e6933e421b8da67dc3656c8a27cd1963e88a3a8a776f1519aa2ed8b9e8","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:3fd676f5d422caf0dfcec057d15c02cc1cbf02101c4f4358ba0e18af00ef3c5d"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"albacore"},"targetKey":"albacore:base-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1495676886,"desktop":"","digest":"sha256:c1bafcc2fa1ea6924ac7476daddae08c69482ff23f671a0e5ab0d485c25cfaa5","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:base","repository":"ghcr.io/tuna-os/albacore","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:06ee807879c15e2cc2a942e47eabda6c57c6b5b0775a9d7a71165a1e9db16d20","engineRevision":null,"indexDigest":"sha256:d119b58aa57efb2fc63c4e544ffc752043d4eb4f6ee24874a629882a4d35a2ed","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:c1bafcc2fa1ea6924ac7476daddae08c69482ff23f671a0e5ab0d485c25cfaa5"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base","hardwareScope":"generic","platform":"linux/amd64","variant":"albacore"},"targetKey":"albacore:base:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1494218857,"desktop":"","digest":"sha256:890f94fb77dad3fb6231b1908f9544a289284d3f0c4ce7b36f1547dbe6adaf96","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:base","repository":"ghcr.io/tuna-os/albacore","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:2d2919419f4ab013a015a221a071308feffa38a5b18672f684808260e2b23db1","engineRevision":null,"indexDigest":"sha256:d119b58aa57efb2fc63c4e544ffc752043d4eb4f6ee24874a629882a4d35a2ed","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:890f94fb77dad3fb6231b1908f9544a289284d3f0c4ce7b36f1547dbe6adaf96"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"base","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"albacore"},"targetKey":"albacore:base:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1394927059,"desktop":"","digest":"sha256:92148909e52f5ddeb255bdef88e37c30d65e918e2c4caa6e3b13ac6d43442ab2","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:base","repository":"ghcr.io/tuna-os/albacore","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:76b3a7b994d7ece18d8dfc3e41424bf7974343d5eb86d4076547bf3cfd10b2f8","engineRevision":null,"indexDigest":"sha256:d119b58aa57efb2fc63c4e544ffc752043d4eb4f6ee24874a629882a4d35a2ed","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:92148909e52f5ddeb255bdef88e37c30d65e918e2c4caa6e3b13ac6d43442ab2"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"base","hardwareScope":"generic","platform":"linux/arm64","variant":"albacore"},"targetKey":"albacore:base:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1977827007,"desktop":"cosmic","digest":"sha256:647e686fa6abe8c42c0b89e1e6619d8a182b682ddb031120a4a1befba177f310","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:cosmic-hwe","repository":"ghcr.io/tuna-os/albacore","tag":"cosmic-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:8256a15a6f2678eb396dd430a650f55c27263f017d1fbbd13b3c69459f32ad01","engineRevision":null,"indexDigest":"sha256:7285b7b7d0ad49e834e48ece26371aa301b50d5690220ec162d5f757d27c2751","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:647e686fa6abe8c42c0b89e1e6619d8a182b682ddb031120a4a1befba177f310"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"cosmic-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"albacore"},"targetKey":"albacore:cosmic-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2614805409,"desktop":"cosmic","digest":"sha256:881fd8c36627a43b765f99a5c4ff08ee60b0b4960dc0900086c4dc531190e2f0","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:cosmic-nvidia","repository":"ghcr.io/tuna-os/albacore","tag":"cosmic-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"inherited-live-overlay-stale","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:636010fb6eaf6bb08b64baf392983086d74b8a2a3dae39835638955293010d86","engineRevision":null,"indexDigest":"sha256:cb75de5c60bd05d8fcb58bbaa04c8bf63d508f2720f63b31e7a0ebf05b73155e","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:881fd8c36627a43b765f99a5c4ff08ee60b0b4960dc0900086c4dc531190e2f0"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"cosmic-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"albacore"},"targetKey":"albacore:cosmic-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1979251235,"desktop":"cosmic","digest":"sha256:aa37dadd666f21fd88f19d689fee9e84b6a3121d69103c355d909641f831dcda","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:cosmic","repository":"ghcr.io/tuna-os/albacore","tag":"cosmic"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:994f789137166820e0e6bc0454d37ea185b920f502983a4985e12ec13e56bdaf","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43790912405,"sha":"699749353bfab186ac9f490d29755681fed8757a","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-16T04:16:14Z","reason":null,"receiptDigest":"sha256:563ed0f865c2fae50390c24cd398c540610496a2dc558460c4b1ab335353dd25","receiptImageDigest":"sha256:2f7cf514a53b7ed1b6a5006e8b83243bf9d9577f73d00792a2bafc646968a993","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:22b357aa9098f0372f76c9dcfd1e85187c0a4bce6de97d1f684fdbb646f02376","engineRevision":"sha256:53f9d21b2cbc2d87cfb012ce613f6e9b7e94374c80ca20ead678d2ecadedc550","indexDigest":"sha256:4809c95621b4ecb5f0e3b702bbce9fb9eeb64084256210e46d89aa61713f9c47","installerRevision":"sha256:2657f7ba97947edc1cbeeebb240a37c35e0bfc1a3b5945a31676954c0abed4ab","liveOverlayBaseDigest":"sha256:2f7cf514a53b7ed1b6a5006e8b83243bf9d9577f73d00792a2bafc646968a993","liveOverlayDigest":"sha256:ee3ee18e787ff6d1a731e4fd45efcf2674a24c46ccc2338b7840373c50e47ad7","platformManifestDigest":"sha256:2f7cf514a53b7ed1b6a5006e8b83243bf9d9577f73d00792a2bafc646968a993"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"cosmic","hardwareScope":"generic","platform":"linux/amd64","variant":"albacore"},"targetKey":"albacore:cosmic:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2384440328,"desktop":"gnome","digest":"sha256:e323fea3967aa46252226187b6346dae8d79b788402c4ca9f9993dc254dc26a5","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:gnome-hwe","repository":"ghcr.io/tuna-os/albacore","tag":"gnome-hwe"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:ac338771766efd61aa9521318dd2f014def5fc6a77667ef0786de148bd0d1d0b","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43674618171,"sha":"ead4c817dde6c7bdd2f2efae7ca1f32bef168978","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-15T05:50:49Z","reason":null,"receiptDigest":"sha256:21ef419ab304b44b9d797b1a5c10ad91d8234af3b0323c77250db96538d730a1","receiptImageDigest":"sha256:2baebd1f49974e0f14aa23c6037c5e7bbb5445dcec216231aee8a44870906013","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:5e08c3d22a29458132848c9b0e444987ab1dc0784abda39dc17b9ffc0d968952","engineRevision":"sha256:53f9d21b2cbc2d87cfb012ce613f6e9b7e94374c80ca20ead678d2ecadedc550","indexDigest":"sha256:0567f3e45afa18ea6715b64825230bea65f1f727d03b75cf00ba59c70e905dee","installerRevision":"sha256:ff28c254d0f0c3fc303cdcd2d7cae1632a55e6f92f1f887c4c6f00559d82417b","liveOverlayBaseDigest":"sha256:2baebd1f49974e0f14aa23c6037c5e7bbb5445dcec216231aee8a44870906013","liveOverlayDigest":"sha256:10da8af7e92100bc9a25b5ac4963df12a93dbeccc39efb1275356080837415dc","platformManifestDigest":"sha256:2baebd1f49974e0f14aa23c6037c5e7bbb5445dcec216231aee8a44870906013"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"albacore"},"targetKey":"albacore:gnome-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2380648740,"desktop":"gnome","digest":"sha256:83584b8132ad129e80311d88db484cba84add0eb4763dbd8548c24b10a09d607","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:gnome-hwe","repository":"ghcr.io/tuna-os/albacore","tag":"gnome-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:fb7f8cea8e8b14aff69d3c11e4bc82ed64db6f6351dc9c46534d8f1cc23b5057","engineRevision":null,"indexDigest":"sha256:d1a8115941a68c6c2440bd10eea0db29e4bb2a4a87006d2fecc5bc7ecb617ba2","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:83584b8132ad129e80311d88db484cba84add0eb4763dbd8548c24b10a09d607"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"gnome-hwe","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"albacore"},"targetKey":"albacore:gnome-hwe:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3020040327,"desktop":"gnome","digest":"sha256:8e60e7ab0d83f71461c253cc1c1cbd787388d4e121082933804997d021926c91","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:gnome-nvidia","repository":"ghcr.io/tuna-os/albacore","tag":"gnome-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"inherited-live-overlay-stale","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:2e1e918b4164324f80f1ec1c4d3776d7174e52f3bcaee6a91a7f9a08000e6758","engineRevision":null,"indexDigest":"sha256:9abf9915ca7f3781591e8c007d633b48e6ee287c9a82e6b51f10612632551e25","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:8e60e7ab0d83f71461c253cc1c1cbd787388d4e121082933804997d021926c91"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"albacore"},"targetKey":"albacore:gnome-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2385772227,"desktop":"gnome","digest":"sha256:ba86beaa787d4d3c3b34196b434b40d003bbc046edc6507e41ae90cc18a85ef8","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:gnome","repository":"ghcr.io/tuna-os/albacore","tag":"gnome"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:908220ccbbfba16476295fbc1b84adc2b095ed3c32514469953a8a59a322523c","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43670624774,"sha":"ead4c817dde6c7bdd2f2efae7ca1f32bef168978","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-15T04:38:54Z","reason":null,"receiptDigest":"sha256:a209a7af9028514c7163da046c37143c7f50ff7fbe3bb486036f7c9a800597e0","receiptImageDigest":"sha256:78f440ed6ac6646e2c9f957f1b808f642f18a4d3fdf3b48a74597c607c32585b","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:f1aee71cefa0d8f6f12ae000ec9539f0bacaabb9f1eaf462a6e4cf0afc0f8e5f","engineRevision":"sha256:53f9d21b2cbc2d87cfb012ce613f6e9b7e94374c80ca20ead678d2ecadedc550","indexDigest":"sha256:e138e22fa4c36662fea3fa0faa0bb20de9adfb962f85eaeec73ddf2e8db2191f","installerRevision":"sha256:ff28c254d0f0c3fc303cdcd2d7cae1632a55e6f92f1f887c4c6f00559d82417b","liveOverlayBaseDigest":"sha256:78f440ed6ac6646e2c9f957f1b808f642f18a4d3fdf3b48a74597c607c32585b","liveOverlayDigest":"sha256:cc0c93a606729617215a6bc5e8326ae30c93bdeb7c3df7b7a2e86d5eaa8fb5a9","platformManifestDigest":"sha256:78f440ed6ac6646e2c9f957f1b808f642f18a4d3fdf3b48a74597c607c32585b"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome","hardwareScope":"generic","platform":"linux/amd64","variant":"albacore"},"targetKey":"albacore:gnome:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2381999919,"desktop":"gnome","digest":"sha256:04499b0d4ebf11e9064d996ae88920feb634ed53dfe8a6269405c89b4d8aa543","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:gnome","repository":"ghcr.io/tuna-os/albacore","tag":"gnome"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:c7f31fc42e807786af31742a6297cae6527e596f59ad00097d22dfa73104d37a","engineRevision":null,"indexDigest":"sha256:cbf9932768cd669024f9e6c8d237a8488e4090a986491a36b7724d25f4193c76","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:04499b0d4ebf11e9064d996ae88920feb634ed53dfe8a6269405c89b4d8aa543"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"gnome","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"albacore"},"targetKey":"albacore:gnome:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3043147732,"desktop":"kde","digest":"sha256:7d84eb8d30c1783302363471b9fc55f41ff0fa4258f6ae69307271c1794c85e6","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:kde-hwe","repository":"ghcr.io/tuna-os/albacore","tag":"kde-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:8993ec55663796443dd889113be147a151f9273ee677424ebc1490d75da259d9","engineRevision":null,"indexDigest":"sha256:dcf0465bc8feb8a09aead94e6c60c48c4d1e7f657aaae7ac0e435c7abc970295","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:7d84eb8d30c1783302363471b9fc55f41ff0fa4258f6ae69307271c1794c85e6"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"albacore"},"targetKey":"albacore:kde-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3036847118,"desktop":"kde","digest":"sha256:d3c6be58093b0f69161578fec266da2cdad5dd35d65a8cc65020cb7d91193ce8","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:kde-hwe","repository":"ghcr.io/tuna-os/albacore","tag":"kde-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:155a596bf3e415c8497d9834ee22c7be561b518a03d79f75a7c6cdc3c1fb25c2","engineRevision":null,"indexDigest":"sha256:dcf0465bc8feb8a09aead94e6c60c48c4d1e7f657aaae7ac0e435c7abc970295","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:d3c6be58093b0f69161578fec266da2cdad5dd35d65a8cc65020cb7d91193ce8"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"kde-hwe","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"albacore"},"targetKey":"albacore:kde-hwe:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2918645860,"desktop":"kde","digest":"sha256:fff4c162582c10d9d66678173c9f4cd5cda290614fe2b6b449acd390e422aabb","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:kde-hwe","repository":"ghcr.io/tuna-os/albacore","tag":"kde-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:9815ce9398c653d17268d35259789274e7d03ef8f9b2893bbab4a2c3539fa38b","engineRevision":null,"indexDigest":"sha256:dcf0465bc8feb8a09aead94e6c60c48c4d1e7f657aaae7ac0e435c7abc970295","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:fff4c162582c10d9d66678173c9f4cd5cda290614fe2b6b449acd390e422aabb"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"kde-hwe","hardwareScope":"generic","platform":"linux/arm64","variant":"albacore"},"targetKey":"albacore:kde-hwe:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3678646439,"desktop":"kde","digest":"sha256:46f5dc6fe31b77c9a87a45b189af9d02328c7a37708fcf41ef91595c6b285fce","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:kde-nvidia","repository":"ghcr.io/tuna-os/albacore","tag":"kde-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"inherited-live-overlay-stale","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:84478c9beba1abde17e4710363b8e9675637b9a6d81617669562111428a9bbe9","engineRevision":null,"indexDigest":"sha256:4051d4bd7cf3f73c0bee4560b6ec5db16a2e1aeda5eedd00b0139d3ec671d447","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:46f5dc6fe31b77c9a87a45b189af9d02328c7a37708fcf41ef91595c6b285fce"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"albacore"},"targetKey":"albacore:kde-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3044840535,"desktop":"kde","digest":"sha256:1266b718b66bd602225d52b576d44b5bd313ec5f0081bf3a594e300c30a3c9c4","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:kde","repository":"ghcr.io/tuna-os/albacore","tag":"kde"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:22a7439a9a160ba427891a9296357068b3e53e409f9e5e9025f3d20baa2d8682","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43818923838,"sha":"f717d34deeb325d2c850ba7db1d0ee526acfde4c","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-16T09:23:56Z","reason":null,"receiptDigest":"sha256:47708befd4adf6fc0b92522dbf4f8fe05b0cc206a75368533f77ed0a0ee204ec","receiptImageDigest":"sha256:0bb18acbd4bbf5c40a25581331b0c681ea0ca00569dd826ec72d8a9975ee6038","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:c6b1a0bb49837068e6e72622f33cc52898cef26e601f81810ad60dc22537160e","engineRevision":"sha256:53f9d21b2cbc2d87cfb012ce613f6e9b7e94374c80ca20ead678d2ecadedc550","indexDigest":"sha256:f97600885e4e26133f866841927d6f25a5f5a17917c192cf7deb9b82858fca7d","installerRevision":"sha256:4c76e9ca635c52693ee432fffb17573fe05dd5bf7f136761c2749b6a57788a16","liveOverlayBaseDigest":"sha256:0bb18acbd4bbf5c40a25581331b0c681ea0ca00569dd826ec72d8a9975ee6038","liveOverlayDigest":"sha256:bc3e70c5f49d54d79f6fcc9d8b0c6ceeab74595a0c3bd20cb81856292584813a","platformManifestDigest":"sha256:0bb18acbd4bbf5c40a25581331b0c681ea0ca00569dd826ec72d8a9975ee6038"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde","hardwareScope":"generic","platform":"linux/amd64","variant":"albacore"},"targetKey":"albacore:kde:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3038333757,"desktop":"kde","digest":"sha256:884f62c608c0384b8322a5f8453c9997a3a23598262040518e575ed24ae61843","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:kde","repository":"ghcr.io/tuna-os/albacore","tag":"kde"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:b7c5cbda6b44a5475229c1d00c461d7624806f73a06a2cc9c4481cadbe026810","engineRevision":null,"indexDigest":"sha256:d795dbf2f236260dfbf8815f4b70281696a442e842bdd14fb979a9ffa54e4a49","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:884f62c608c0384b8322a5f8453c9997a3a23598262040518e575ed24ae61843"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"kde","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"albacore"},"targetKey":"albacore:kde:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2920566453,"desktop":"kde","digest":"sha256:7a2885e96fde5b5282a8e030a82179fc4868627fe5909c5fa681f7f026485b14","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:kde","repository":"ghcr.io/tuna-os/albacore","tag":"kde"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:3cd2717f3471fcda5b8696ce6c639cbc4e98fc3dd7b09b1f398a08ccbc2ceb13","engineRevision":null,"indexDigest":"sha256:d795dbf2f236260dfbf8815f4b70281696a442e842bdd14fb979a9ffa54e4a49","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:7a2885e96fde5b5282a8e030a82179fc4868627fe5909c5fa681f7f026485b14"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"kde","hardwareScope":"generic","platform":"linux/arm64","variant":"albacore"},"targetKey":"albacore:kde:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1844711057,"desktop":"niri","digest":"sha256:dc82ba8d27ae5c179f15bcc972acaf0a884c9eef7a3f2e9164a1c80833d3dcb5","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:niri-hwe","repository":"ghcr.io/tuna-os/albacore","tag":"niri-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:6baee9ab364122dc39dd063435db43ffa5eea7a0634290202d3c6bba6d64446f","engineRevision":null,"indexDigest":"sha256:a81e209d73446b9205db1f5434dba5014012659bed47ff3c19b32bbfc35c155d","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:dc82ba8d27ae5c179f15bcc972acaf0a884c9eef7a3f2e9164a1c80833d3dcb5"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"niri-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"albacore"},"targetKey":"albacore:niri-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1853413739,"desktop":"niri","digest":"sha256:ba637ced52ec289bc9a8024f413ce9bc9aff7a7d88e90a67a1aa29cd0b6cea6e","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:niri-hwe","repository":"ghcr.io/tuna-os/albacore","tag":"niri-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:2f2cb88b09682c88cc5f3d32ba5caa99c74b90afcd25035d4594c148493fc870","engineRevision":null,"indexDigest":"sha256:a81e209d73446b9205db1f5434dba5014012659bed47ff3c19b32bbfc35c155d","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:ba637ced52ec289bc9a8024f413ce9bc9aff7a7d88e90a67a1aa29cd0b6cea6e"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"niri-hwe","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"albacore"},"targetKey":"albacore:niri-hwe:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1736231741,"desktop":"niri","digest":"sha256:8f801866719903be6c5655ca6839260f2aa479ac1f8c776aa3cbc265fe1fb873","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:niri-hwe","repository":"ghcr.io/tuna-os/albacore","tag":"niri-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:7baf06dc148f0f6bff40108f857a5595d1d95455e01cc1f3a59bc0f8cd065a80","engineRevision":null,"indexDigest":"sha256:a81e209d73446b9205db1f5434dba5014012659bed47ff3c19b32bbfc35c155d","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:8f801866719903be6c5655ca6839260f2aa479ac1f8c776aa3cbc265fe1fb873"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"niri-hwe","hardwareScope":"generic","platform":"linux/arm64","variant":"albacore"},"targetKey":"albacore:niri-hwe:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2480306104,"desktop":"niri","digest":"sha256:48e94be9dcfc3e2bb88360259fd60e311fed4a529fbeb6af560208a5f57b020e","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:niri-nvidia","repository":"ghcr.io/tuna-os/albacore","tag":"niri-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:067194a8c8883d754e003a964572eb28d15b1d1c32fbb32a8a54bde0e8526891","engineRevision":null,"indexDigest":"sha256:8196fdda0384e627e53c307577cef7bec2d69ccafbe926e10c657c112cc6b556","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:48e94be9dcfc3e2bb88360259fd60e311fed4a529fbeb6af560208a5f57b020e"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"niri-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"albacore"},"targetKey":"albacore:niri-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1845585680,"desktop":"niri","digest":"sha256:7f5d72a68e48f6282eae0d23ea36f04afdba10aada6a3b34be7db300c1f9a61d","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:niri","repository":"ghcr.io/tuna-os/albacore","tag":"niri"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:bed2eb3b11751c43c452ecea22650bd93391438a440ca22f2159a699e21a28f5","engineRevision":null,"indexDigest":"sha256:3406631acbc906ef5581f66a79ee598deefd2dadc87d0d714a4b99d657928933","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:7f5d72a68e48f6282eae0d23ea36f04afdba10aada6a3b34be7db300c1f9a61d"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"niri","hardwareScope":"generic","platform":"linux/amd64","variant":"albacore"},"targetKey":"albacore:niri:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1854521068,"desktop":"niri","digest":"sha256:27327f0bd60917cbe18d75dfeefb412d471521a503eff9b1c0d2e3844c372aac","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:niri","repository":"ghcr.io/tuna-os/albacore","tag":"niri"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:8fbb90e2e8fcd8fe5054c2b308a7b8e7167676a9090e37f94ee1d6fcd6faf21f","engineRevision":null,"indexDigest":"sha256:3406631acbc906ef5581f66a79ee598deefd2dadc87d0d714a4b99d657928933","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:27327f0bd60917cbe18d75dfeefb412d471521a503eff9b1c0d2e3844c372aac"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"niri","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"albacore"},"targetKey":"albacore:niri:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1737956471,"desktop":"niri","digest":"sha256:22e9f8165b85116571e7ff0d67d56d8fb23f4d6a6333033404e95e213820a657","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:niri","repository":"ghcr.io/tuna-os/albacore","tag":"niri"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:758ffa0926aafc5614233793a24e8c975c9e2657574aad69508f04a6c1022886","engineRevision":null,"indexDigest":"sha256:3406631acbc906ef5581f66a79ee598deefd2dadc87d0d714a4b99d657928933","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:22e9f8165b85116571e7ff0d67d56d8fb23f4d6a6333033404e95e213820a657"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"niri","hardwareScope":"generic","platform":"linux/arm64","variant":"albacore"},"targetKey":"albacore:niri:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1783613022,"desktop":"tuna","digest":"sha256:3bcaa5a5419cb3b486ed0f2ef4584a94857cb8114c1dc1c13a5b350b72766ded","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:tuna","repository":"ghcr.io/tuna-os/albacore","tag":"tuna"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:56399f7b362b6248d047855bd5e81b62900f8c06c85e581f44aa544ddc940ac5","engineRevision":null,"indexDigest":"sha256:f2480da91596cfca993df39d6e23eecec40be197e2aa0a45bdbfa7e043181bb4","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:3bcaa5a5419cb3b486ed0f2ef4584a94857cb8114c1dc1c13a5b350b72766ded"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"tuna","hardwareScope":"generic","platform":"linux/amd64","variant":"albacore"},"targetKey":"albacore:tuna:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1640297052,"desktop":"xfce","digest":"sha256:5aff0f1371679e32737e5c8a7ceb3dd2fec5d6d8a343a324b61ff0e3211248d0","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:xfce-hwe","repository":"ghcr.io/tuna-os/albacore","tag":"xfce-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:f26e993abf1babd0695b720094c3314ca73865566f44bb8f07c198da98195641","engineRevision":null,"indexDigest":"sha256:6cad55b2300a6bd4ef7b836e7c73c0a51e44a93685d865a05e0a7c6aeba65e09","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:5aff0f1371679e32737e5c8a7ceb3dd2fec5d6d8a343a324b61ff0e3211248d0"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"albacore"},"targetKey":"albacore:xfce-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1640508418,"desktop":"xfce","digest":"sha256:a4f66032cf00e76a6f09cf52a67bd0c4e6f65b6ed3eb3d7afa20f6ddf322904f","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:xfce-hwe","repository":"ghcr.io/tuna-os/albacore","tag":"xfce-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:b65fae3ae8427eb8ab3ad89d44eb11df21c0632d88e7e948a235e0fbd280d541","engineRevision":null,"indexDigest":"sha256:6cad55b2300a6bd4ef7b836e7c73c0a51e44a93685d865a05e0a7c6aeba65e09","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:a4f66032cf00e76a6f09cf52a67bd0c4e6f65b6ed3eb3d7afa20f6ddf322904f"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"xfce-hwe","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"albacore"},"targetKey":"albacore:xfce-hwe:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2275621461,"desktop":"xfce","digest":"sha256:77487cc3c0f3b518b5a05f5f2254696b04a899ec1b36cbf08e6c9ba93e1f1472","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:xfce-nvidia","repository":"ghcr.io/tuna-os/albacore","tag":"xfce-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"inherited-live-overlay-stale","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:99bebbb7170bcde173c2ec4c084473752d3f0c07821fbb50ab82d49942d30438","engineRevision":null,"indexDigest":"sha256:abf9171b0ffcd6b0ebbd1d7df866469aa38a999f04c6cb1e342498be3dfaaa91","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:77487cc3c0f3b518b5a05f5f2254696b04a899ec1b36cbf08e6c9ba93e1f1472"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"albacore"},"targetKey":"albacore:xfce-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1641642450,"desktop":"xfce","digest":"sha256:b2974481ebe6bc1faa7d5a220a999e7b147de35f76e2ae821ebcb2fc7258a89d","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:xfce","repository":"ghcr.io/tuna-os/albacore","tag":"xfce"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:6aafcef679f0d4e158d1f407d9cf5ba41f1a40aaf828388f347feaf618033199","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":44803804116,"sha":"5823657f78d515f3ae5525c4a2b81ad42af9f78b","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-20T22:20:19Z","reason":null,"receiptDigest":"sha256:b21b080b0ea6ef07c63936f1724ea998d68eb34e8393b5e5d6469175b9ec28e0","receiptImageDigest":"sha256:7897c55383f514fd352590d6aab0d940f8ecd83970950e16d0ff8b63e6336727","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:55b1532eba01fbd1cc0f3f542a3262cd1d302d337f4b89bdc035f6ab1ee715af","engineRevision":"sha256:b7373922a826a803b410da2a7f8a6aaaa4a928cc09ebca363bef70074c590d1a","indexDigest":"sha256:3cb7b0ddd17c86fe455afc547b68419c9a3c42a398eb3d493cca2c8c0e0fcbbd","installerRevision":"sha256:1333f2fb7c44f20be82cee46cbc23b0eebc19a8be7e3f31f7e8739036ff772a3","liveOverlayBaseDigest":"sha256:7897c55383f514fd352590d6aab0d940f8ecd83970950e16d0ff8b63e6336727","liveOverlayDigest":"sha256:65f7a810dfdb68a2ddb1a778dde82b09b2ed3cb226bf91ae8c4e7336a2b0102d","platformManifestDigest":"sha256:7897c55383f514fd352590d6aab0d940f8ecd83970950e16d0ff8b63e6336727"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce","hardwareScope":"generic","platform":"linux/amd64","variant":"albacore"},"targetKey":"albacore:xfce:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1641853699,"desktop":"xfce","digest":"sha256:876c7908a4ead7ebd95bfc3bd54ec315e8e1ad50848894f31d5fc5b4d19fc2f8","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:xfce","repository":"ghcr.io/tuna-os/albacore","tag":"xfce"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:fb7fa2570f932d65161c649a891cf62c6e87a546a5e5246f76bbb5616f3d8aae","engineRevision":null,"indexDigest":"sha256:5b79b03db527034ba4d46c047f3b291f5fd8a03628441897aa2efa476fe101b0","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:876c7908a4ead7ebd95bfc3bd54ec315e8e1ad50848894f31d5fc5b4d19fc2f8"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"xfce","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"albacore"},"targetKey":"albacore:xfce:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1987338642,"desktop":"","digest":"sha256:726c0e1c0417eb9629cf054c507f767fec94c5699c41f9ab428faff77867b5f4","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:base-hwe-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"base-hwe-rawhide"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:6870f40664078e156adce0adc39de8f411d031cfccc4028470c836381f0ab612","engineRevision":null,"indexDigest":"sha256:4f2d77cdd760d95cc2fcc2dc4c6be295d11e3fd73734890913a4c333db45af14","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:726c0e1c0417eb9629cf054c507f767fec94c5699c41f9ab428faff77867b5f4"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:base-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1869501286,"desktop":"","digest":"sha256:42ebbecfb85701ac9430a52cdc51f94f80cfa1d6163395bb54cd7f308832282f","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:base-hwe-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"base-hwe-rawhide"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:9e855b596db05c013757087f9b0377e9f9ee4b1df7696af9fb8f95fcaeddfdab","engineRevision":null,"indexDigest":"sha256:4f2d77cdd760d95cc2fcc2dc4c6be295d11e3fd73734890913a4c333db45af14","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:42ebbecfb85701ac9430a52cdc51f94f80cfa1d6163395bb54cd7f308832282f"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"base-hwe","hardwareScope":"generic","platform":"linux/arm64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:base-hwe:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2620442642,"desktop":"","digest":"sha256:a18d8d825dd49343b1a9932582922a7da26e017a07568c63e7194ac680c08a45","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:base-nvidia-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"base-nvidia-rawhide"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:9746251f5893dafad629adf762c3955f8dae6cffc942f0a538833ce2c338d01d","engineRevision":null,"indexDigest":"sha256:76b1f8e57748caf1c29720cc798ff852a9243854fd88740db8b011600ed69340","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:a18d8d825dd49343b1a9932582922a7da26e017a07568c63e7194ac680c08a45"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:base-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1947051223,"desktop":"","digest":"sha256:75d214b644af23c4822b43a489d53e46bcc8089fe1e1d7d1a9dbd45ca40204a7","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:base-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"base-rawhide"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:3745274bd7b454e6c520ea3289ae06173757a21104d15c9b2b5f0a0d0f0f6dba","engineRevision":null,"indexDigest":"sha256:188d2127fc337e3469267574565f06157c8062da16e14f7f8975bbc3d912e090","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:75d214b644af23c4822b43a489d53e46bcc8089fe1e1d7d1a9dbd45ca40204a7"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:base:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1831364578,"desktop":"","digest":"sha256:3f76cafaf05da1aea6b6755e571e3145358261fd2aac3aef4b79359aadf741a8","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:base-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"base-rawhide"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:c62341436b9ca6ba2945b4d4dac7c00cc8b89f333afb8ebe0bee8f118b120101","engineRevision":null,"indexDigest":"sha256:188d2127fc337e3469267574565f06157c8062da16e14f7f8975bbc3d912e090","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:3f76cafaf05da1aea6b6755e571e3145358261fd2aac3aef4b79359aadf741a8"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"base","hardwareScope":"generic","platform":"linux/arm64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:base:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3386116260,"desktop":"cosmic","digest":"sha256:a7e7caf955d2679e34c4b51ae699b76d8bfb00c273ce26284f3052573e6f6f7b","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:cosmic-nvidia-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"cosmic-nvidia-rawhide"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"inherited-live-overlay-stale","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:1e5a0c9b0a6539b1b493138a0d8f7a2c1543070621d6aa5e99161687da995e95","engineRevision":null,"indexDigest":"sha256:7687c19f3de40803fbd9f0ae419788faea31767e9cfb43ea04a0e5e481dcb093","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:a7e7caf955d2679e34c4b51ae699b76d8bfb00c273ce26284f3052573e6f6f7b"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"cosmic-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:cosmic-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2755318206,"desktop":"cosmic","digest":"sha256:2f7a325e10dfa72ca10caad6bbad059ed34d68635312ea56911d2029d3cbc580","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:cosmic-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"cosmic-rawhide"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:0e190bac2b9da8f640eef4b3df7a7baa021bf6873a2d307bd2f13937a6b2b23d","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43615891793,"sha":"540e99e4bb93c82ae2499cd3b22d33409981d5fd","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-14T18:31:17Z","reason":null,"receiptDigest":"sha256:fe24db882a1471a2b5712900a4d947b83957a0c071c59123f2863c8cb2cafb8a","receiptImageDigest":"sha256:c42ee0cf89ed043f1a3848ddc6edb0320afd9585e40f618900c209f672a8083b","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:ea713cd9435494054db53203d4813ec8016c079624491d1159836a19add9de50","engineRevision":"sha256:53f9d21b2cbc2d87cfb012ce613f6e9b7e94374c80ca20ead678d2ecadedc550","indexDigest":"sha256:9883f92a7a8d9ceee03698274473af629b1e0dc105ce54a2fbef3b5a73a7ee36","installerRevision":"sha256:4170e55bcf2ae01ec21ffd2c17a52228e4ffc779f6a4802a498fb3c78a06aa99","liveOverlayBaseDigest":"sha256:c42ee0cf89ed043f1a3848ddc6edb0320afd9585e40f618900c209f672a8083b","liveOverlayDigest":"sha256:0890e6d0fba7e7aac0fecf3120e302ab744ca8e1284664908e6c10f6d728d75e","platformManifestDigest":"sha256:c42ee0cf89ed043f1a3848ddc6edb0320afd9585e40f618900c209f672a8083b"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"cosmic","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:cosmic:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2618055262,"desktop":"cosmic","digest":"sha256:2d99b24ca6214762dc8b714b1f93f79f283ebd8940a4aa3409a600e3246df12c","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:cosmic-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"cosmic-rawhide"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:4019f683446aead715089d9e24de84ff22ac9c976aaaf8a0fc241d852e236b9f","engineRevision":null,"indexDigest":"sha256:d31f156dc4c7437305e74f49dbf24c089f3fc99fc8bb491bfacf6e0ef0be905b","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:2d99b24ca6214762dc8b714b1f93f79f283ebd8940a4aa3409a600e3246df12c"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"cosmic","hardwareScope":"generic","platform":"linux/arm64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:cosmic:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2696337280,"desktop":"gnome","digest":"sha256:578ed78618587095fa548f5ee2b63b28b2ddf0c53a4923e88a8b7b2122bee442","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:gnome-hwe-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"gnome-hwe-rawhide"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:c3525ffc7df4c331d2539aefb7789f95ada7c23aec42f91929d2ba8c89820ae8","engineRevision":null,"indexDigest":"sha256:67f751d6a6efbe0bde3ec8f96dd79014b11e9e5788cc893ebc17cd0cd03ea197","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:578ed78618587095fa548f5ee2b63b28b2ddf0c53a4923e88a8b7b2122bee442"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:gnome-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2565900512,"desktop":"gnome","digest":"sha256:b7a26a018dce25d54600fe50ad32da6fcdebbb9e27209ae720dd1026793aec1b","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:gnome-hwe-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"gnome-hwe-rawhide"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:9d71011f6126d35153032ed14157f4f645f327f08ecca6057449f86a0b1cd292","engineRevision":null,"indexDigest":"sha256:67f751d6a6efbe0bde3ec8f96dd79014b11e9e5788cc893ebc17cd0cd03ea197","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:b7a26a018dce25d54600fe50ad32da6fcdebbb9e27209ae720dd1026793aec1b"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"gnome-hwe","hardwareScope":"generic","platform":"linux/arm64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:gnome-hwe:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3331123582,"desktop":"gnome","digest":"sha256:0720f996b4310238b87f74cb635364fb7c1b0116dec1326bb595612a3c173778","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:gnome-nvidia-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"gnome-nvidia-rawhide"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"inherited-live-overlay-stale","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:fabbf9a8ed8ea3aa46d53b638b26fccc1d731a561e4de2ac3b0b5d268a51265a","engineRevision":null,"indexDigest":"sha256:93034819a0a7387b3884373914ce84995dd757146775e9c93bae35bc10729415","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:0720f996b4310238b87f74cb635364fb7c1b0116dec1326bb595612a3c173778"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:gnome-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2696345899,"desktop":"gnome","digest":"sha256:2f9cf8a63db0a673244eddd2381337e1773ecdc17b66279ca502dd45c0e1aaaf","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:gnome-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"gnome-rawhide"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:6f47af6c4f9b44216897505ea646e6526b4852c2499c408467438a444af3be58","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43584675354,"sha":"45ed4096c85058c31b209c5e454a3fb2961b49fe","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-14T11:48:51Z","reason":null,"receiptDigest":"sha256:888c426bba0656175af39b65062a248d6390fd29d56af18936e1359ec9497508","receiptImageDigest":"sha256:7acb965e3f090275692e96255a5ba9d2f180840879cfc484a2c8a149f6a20eac","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:fdd19167f3c54f54db509a9711fba31b4986a4578077fc7c27ab432bf0b9ff45","engineRevision":"sha256:c8009911f5b2e75ec33a40811dc047bf9545b91a604356f2b85631e1c323da9d","indexDigest":"sha256:9d0ac62c72b497eab5b42abf3fa26b663e3cef7076e7c3324927ce6957d30a89","installerRevision":"sha256:ff28c254d0f0c3fc303cdcd2d7cae1632a55e6f92f1f887c4c6f00559d82417b","liveOverlayBaseDigest":"sha256:7acb965e3f090275692e96255a5ba9d2f180840879cfc484a2c8a149f6a20eac","liveOverlayDigest":"sha256:b065a066dabb8790602a9ee70e7c7fd99b311354e7f6592c7a13b0de630479d2","platformManifestDigest":"sha256:7acb965e3f090275692e96255a5ba9d2f180840879cfc484a2c8a149f6a20eac"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:gnome:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2565883469,"desktop":"gnome","digest":"sha256:83cc97db3e9ebee4a7386fe94eb1686266f750a1e3227123375405654459beb8","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:gnome-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"gnome-rawhide"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:fb23475967568fecc92ecab086c472001a65ab1c5ff3329a495aae4a35c2911b","engineRevision":null,"indexDigest":"sha256:99bb3f4b9429c5510b6db8a156ed4e8c79578ab5b25390fc608839ff9e1056f4","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:83cc97db3e9ebee4a7386fe94eb1686266f750a1e3227123375405654459beb8"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"gnome","hardwareScope":"generic","platform":"linux/arm64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:gnome:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3975504043,"desktop":"kde","digest":"sha256:18e49e0bb40b02b380473c94b593314281f6622516022ac2dc53083a336b8616","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:kde-nvidia-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"kde-nvidia-rawhide"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"inherited-live-overlay-stale","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:b97bc739d2825bb74faa04e921935098da20dae79683848698ccc3876cb77607","engineRevision":null,"indexDigest":"sha256:75dc2311f6be38caa2c82a54a0a6fbd9ae0ace4bfc2f87c51aeeae3bfc0ea0e8","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:18e49e0bb40b02b380473c94b593314281f6622516022ac2dc53083a336b8616"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:kde-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3340808226,"desktop":"kde","digest":"sha256:185fa98f662f405442e1eda05931b4c622c9d3c7e021d7cbc78ec25386cc3e46","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:kde-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"kde-rawhide"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:41ddc28a2439db61c81dcd8f9a3738e2059eb7881c19ea2ff70f4efe8f3a50c8","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":44472504555,"sha":"9c623610f9198a1112d7d2f5ba48ad09cb1ee208","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-19T10:32:08Z","reason":null,"receiptDigest":"sha256:cb35301faabfb832a799564c1b43e8fc23917346e24f657e1c23a36c2ab63ae7","receiptImageDigest":"sha256:7989b0b933b632333751b6128c1bc0430d48dae9ae99cfee498102507a4c1065","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:d03991f9d93b320b4b5451c78cafacff22b53780b04508c8d5d11b8d355f914a","engineRevision":"sha256:b7373922a826a803b410da2a7f8a6aaaa4a928cc09ebca363bef70074c590d1a","indexDigest":"sha256:30406822c83a85070b50a9e5af2b0abb06c6b43286a5569ad4073886482efd0d","installerRevision":"sha256:ac048f1a004e04b6f97db92853cd2fe52c5c6bbe07644bba8624449484cfd5e4","liveOverlayBaseDigest":"sha256:7989b0b933b632333751b6128c1bc0430d48dae9ae99cfee498102507a4c1065","liveOverlayDigest":"sha256:e3c2fc14e646014674fbaceffceefc28efbb4d27a7617a54a1cc9a388ab279bc","platformManifestDigest":"sha256:7989b0b933b632333751b6128c1bc0430d48dae9ae99cfee498102507a4c1065"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:kde:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3185950083,"desktop":"kde","digest":"sha256:f531202d03fe1a9192e114510b469d3177bfb3e76d496b831f605c1606813f6d","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:kde-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"kde-rawhide"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:ff00ed2142854b3f3894518b342454978115525bbaa050ba65c042509b4e753f","engineRevision":null,"indexDigest":"sha256:1f107003356a7f272bb7c5f1b278084396d8b0aa5024e33520459e01dcf8c8b9","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:f531202d03fe1a9192e114510b469d3177bfb3e76d496b831f605c1606813f6d"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"kde","hardwareScope":"generic","platform":"linux/arm64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:kde:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2932075876,"desktop":"niri","digest":"sha256:f0d9725cbe4d8f0a7acb57eed68744cdcfe6a409890ee140d9488a77893cd730","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:niri-nvidia-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"niri-nvidia-rawhide"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:55ae21dd3d0b8aa502f5be41df98eecfde23152f63dbb3de13ef567f2508068e","engineRevision":null,"indexDigest":"sha256:a2ea8686a6a435ee5d9aba7d89baf139bed972c0938e2c28ada8a82f1af3626d","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:f0d9725cbe4d8f0a7acb57eed68744cdcfe6a409890ee140d9488a77893cd730"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"niri-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:niri-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2300128238,"desktop":"niri","digest":"sha256:c18a611bffb6b4522c5646d8ef6501dcaec08ce7478bde3de88d482c7c2d0846","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:niri-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"niri-rawhide"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:f83ffbcec0720cecbed8b909f495dd676da5a08d021458ade9aedcd151f53ec6","engineRevision":null,"indexDigest":"sha256:5a563f38ae58894454514d49f80bcd12b791826c1313d12174d9ec36d26e84ba","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:c18a611bffb6b4522c5646d8ef6501dcaec08ce7478bde3de88d482c7c2d0846"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"niri","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:niri:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2173814236,"desktop":"niri","digest":"sha256:837ec59f6bcdd08bd28bd0c8ef0f5f4ecec6fe715eb69ea0fb33128643059c6f","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:niri-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"niri-rawhide"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:8dc88d7ca795bcf242b4bb1421e1e92f2aad676922d89bb24ff7584aeba04818","engineRevision":null,"indexDigest":"sha256:5a563f38ae58894454514d49f80bcd12b791826c1313d12174d9ec36d26e84ba","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:837ec59f6bcdd08bd28bd0c8ef0f5f4ecec6fe715eb69ea0fb33128643059c6f"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"niri","hardwareScope":"generic","platform":"linux/arm64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:niri:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2381737462,"desktop":"tuna","digest":"sha256:703318e63ed2cf1d1f6ebfb4812e27de9d80633e6ba602420eb2e572a4c0933f","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:tuna-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"tuna-rawhide"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:1f41ca9e2147ff03db6d7ab83438631a9da3e50b32e10e203b0924854e348f4b","engineRevision":null,"indexDigest":"sha256:ac91769871b9f794b0957018cb718b5e3c853ab5e488b0c5d191e1424477de6a","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:703318e63ed2cf1d1f6ebfb4812e27de9d80633e6ba602420eb2e572a4c0933f"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"tuna","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:tuna:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3237295957,"desktop":"xfce","digest":"sha256:a6fa5c037125b18d478247e5950ac9d550edd00cac7bb0328c4a16383c560cd6","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:xfce-nvidia-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"xfce-nvidia-rawhide"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"inherited-live-overlay-stale","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:b4f43f0eba4e9069cee11eda3af8687a5b78b34b3ad382172dc4beb043232703","engineRevision":null,"indexDigest":"sha256:324399856bd468b57ef673a381a0643be61888f0aedab557b919cfc879128c11","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:a6fa5c037125b18d478247e5950ac9d550edd00cac7bb0328c4a16383c560cd6"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:xfce-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2605454075,"desktop":"xfce","digest":"sha256:f72a0add4f1c838dbfa2fee397833872b902e5756436a55bc1dab70ae3c790ea","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:xfce-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"xfce-rawhide"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:8e0b5ef97498c6a3e7818fb2afcd4a7e6cafcb56d279169956925367f708ae2b","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43615846704,"sha":"540e99e4bb93c82ae2499cd3b22d33409981d5fd","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-14T18:45:18Z","reason":null,"receiptDigest":"sha256:d33a4598b4fcbba0536616ea2be0e54bc341650800236f0f100df1bd3eee00f4","receiptImageDigest":"sha256:680b5c4df95c13c91e4b02f0575478aa48fefa8ddd7ece9ac6294f03fa07474d","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:782c9d821b6123ee2cd3919b8ace6f5e8501946fb963fe5fad7792f23b8eeddd","engineRevision":"sha256:53f9d21b2cbc2d87cfb012ce613f6e9b7e94374c80ca20ead678d2ecadedc550","indexDigest":"sha256:1afe66955edef056743d6648d687055874443e524ee12418ebe2d158abebfb72","installerRevision":"sha256:e9739fcdb39fb32d1ff34c5399391a5613e05e12ee357fdecb802a4349a61b63","liveOverlayBaseDigest":"sha256:680b5c4df95c13c91e4b02f0575478aa48fefa8ddd7ece9ac6294f03fa07474d","liveOverlayDigest":"sha256:99d315a1cb11002618ea6ada3c4787f18a65faa95e85307c6b2300ac27a7f47f","platformManifestDigest":"sha256:680b5c4df95c13c91e4b02f0575478aa48fefa8ddd7ece9ac6294f03fa07474d"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:xfce:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2464303541,"desktop":"xfce","digest":"sha256:16fc4c00239d100e9ca5f7aa199840771883663d71dedda97822116a0273cf00","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:xfce-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"xfce-rawhide"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:bf69c3279298f793bc77a09c0f78cbbcdc7ead41e5a7159155f8e9617a767d24","engineRevision":null,"indexDigest":"sha256:0b9dbdf622ebeddc1a26cd8dbf31bd568ca14c6bc67461e9fe81e33723d993d3","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:16fc4c00239d100e9ca5f7aa199840771883663d71dedda97822116a0273cf00"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"xfce","hardwareScope":"generic","platform":"linux/arm64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:xfce:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2024973877,"desktop":"","digest":"sha256:66735183e9a8746d4ba3c4776ae06626364256392f067f9baa36d2459396dd0f","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:base-hwe","repository":"ghcr.io/tuna-os/bonito","tag":"base-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:9348f2f61489322090629eaf3e2ed3d14abeb9045cca1a7848a6ac714581fdb3","engineRevision":null,"indexDigest":"sha256:4affd004d7e0ea5407c0c14f992175afeaa380e8a1c63f627822a33efec6cfb1","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:66735183e9a8746d4ba3c4776ae06626364256392f067f9baa36d2459396dd0f"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito"},"targetKey":"bonito:base-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1914962932,"desktop":"","digest":"sha256:91c8a82b5eac30101a7ac305ed987f1a14dcd2cc259a18d1ea179d3b2805adc1","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:base-hwe","repository":"ghcr.io/tuna-os/bonito","tag":"base-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:f532927109cd80cb04018193dc1b5104bc752b8a35ed949004a410ecfcfbd24f","engineRevision":null,"indexDigest":"sha256:4affd004d7e0ea5407c0c14f992175afeaa380e8a1c63f627822a33efec6cfb1","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:91c8a82b5eac30101a7ac305ed987f1a14dcd2cc259a18d1ea179d3b2805adc1"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"base-hwe","hardwareScope":"generic","platform":"linux/arm64","variant":"bonito"},"targetKey":"bonito:base-hwe:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2654379324,"desktop":"","digest":"sha256:fbac97881774bff83519e14588cbace901b774ff8b66f2770e388d468ed63189","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:base-nvidia","repository":"ghcr.io/tuna-os/bonito","tag":"base-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:e446752a28526a5daba3bdffc6db125b893bf8501c5e1cc6171f0d12715d8573","engineRevision":null,"indexDigest":"sha256:0aa7bd3b377e1438df91b0d79b9263b9ae08dbfcbb0c7c36fe820557006e29f4","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:fbac97881774bff83519e14588cbace901b774ff8b66f2770e388d468ed63189"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito"},"targetKey":"bonito:base-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1890630424,"desktop":"","digest":"sha256:b74eb1d16ea52cafc1e869e9cd6e1598eb2df9d56a07c5ac6131eb7558f209b4","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:base","repository":"ghcr.io/tuna-os/bonito","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:c2133b4eef26f1d6b85319988690029157ed2c93f533637e941553611339009b","engineRevision":null,"indexDigest":"sha256:f181a98226ade7d95e000282d7edab1cef78578075e89611e16fbf3f5050a1b2","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:b74eb1d16ea52cafc1e869e9cd6e1598eb2df9d56a07c5ac6131eb7558f209b4"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito"},"targetKey":"bonito:base:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1772720961,"desktop":"","digest":"sha256:cedc37d8ca0bc8b8c099290eca6d5e2222a14ee5056fb6c873a073ab2f503ef2","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:base","repository":"ghcr.io/tuna-os/bonito","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:2e1f228664a838e9882506ded0329acfe72eb6319e4b0048d57cf58a11cffe84","engineRevision":null,"indexDigest":"sha256:f181a98226ade7d95e000282d7edab1cef78578075e89611e16fbf3f5050a1b2","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:cedc37d8ca0bc8b8c099290eca6d5e2222a14ee5056fb6c873a073ab2f503ef2"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"base","hardwareScope":"generic","platform":"linux/arm64","variant":"bonito"},"targetKey":"bonito:base:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3405992684,"desktop":"cosmic","digest":"sha256:2e71c285f668b5f457b85605a6b5c1812211c74aaf17f920d0f5df9fa469c772","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:cosmic-nvidia","repository":"ghcr.io/tuna-os/bonito","tag":"cosmic-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"inherited-live-overlay-stale","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:d7b4c635a20887c4e4e9ecef15868c46b61425f012d7472edb08e5c3071e596e","engineRevision":null,"indexDigest":"sha256:26db1d4f6e186dd0b173e705efa4908f7d6aa99c84298ec246919ae40b7c6802","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:2e71c285f668b5f457b85605a6b5c1812211c74aaf17f920d0f5df9fa469c772"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"cosmic-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito"},"targetKey":"bonito:cosmic-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2784815292,"desktop":"cosmic","digest":"sha256:f594195646c3496db07765026bca7cf8d45a36b5a35fcbfe50a9550bebbc423c","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:cosmic","repository":"ghcr.io/tuna-os/bonito","tag":"cosmic"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:d2bca6783f6c0c835030b3e3a746a99191c98be1122cb3942bd50b528d395d81","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43381903797,"sha":"5bf4984607eff86542b65deb7403dd7bb394c6a3","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-13T09:48:25Z","reason":null,"receiptDigest":"sha256:398562bc90211cddd62b8062566f9f25f93c0e5f1523bbdea8d6d3cf7cd94b44","receiptImageDigest":"sha256:91422157d10c8a8f34e0aaa42c0e0e30d8767bebf58547cee8428ae92b2983db","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:b342485320f69e979bf08a3a01e7f5b03c792be0cd8b88da03cee9cbf79a1b96","engineRevision":"sha256:399389ecea74de0b9fe8495766a6e33a3592675e2106600f90ea44ae023a1bdd","indexDigest":"sha256:a1020566bbf6745f07f47e9d02d5778aa322f9509f57fc531a700ced3d2e9016","installerRevision":"sha256:735ea3881ba71bf42d24fdd495f6e31cc6e9c595e024e1f9565fa11fb9e4c22c","liveOverlayBaseDigest":"sha256:91422157d10c8a8f34e0aaa42c0e0e30d8767bebf58547cee8428ae92b2983db","liveOverlayDigest":"sha256:911d03540f7b68a0d60e6ae3bba4063ffa98ff6e79fea0e1e354f8c0f1c73a2d","platformManifestDigest":"sha256:91422157d10c8a8f34e0aaa42c0e0e30d8767bebf58547cee8428ae92b2983db"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"cosmic","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito"},"targetKey":"bonito:cosmic:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2653800399,"desktop":"cosmic","digest":"sha256:b4039afcfa883b5629997b7a2e9a23874d3f122a51f49ffcedec49c5f3deaec1","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:cosmic","repository":"ghcr.io/tuna-os/bonito","tag":"cosmic"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:c676f3e213ff6c7c39c943a4c5bab1391624ebb07c41ea2e767493bf965585b0","engineRevision":null,"indexDigest":"sha256:d5cccb3ac1f137c03abd29ac56bc2f1d9815dbb083ffc45dd1fe12c15959772c","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:b4039afcfa883b5629997b7a2e9a23874d3f122a51f49ffcedec49c5f3deaec1"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"cosmic","hardwareScope":"generic","platform":"linux/arm64","variant":"bonito"},"targetKey":"bonito:cosmic:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2674393485,"desktop":"gnome","digest":"sha256:b696f858b0c9fac8627f41d0760d15d378805df559bafebc7a351a5e887ed572","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:gnome-asahi","repository":"ghcr.io/tuna-os/bonito","tag":"gnome-asahi"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:d919d649a0c14f9500caa6b3c238f7fe716a53075b054304866559b65e4005df","engineRevision":null,"indexDigest":"sha256:11afa00e3272eb0fd90e8b04ae4b77070009ffc284770655820d1b4c4300cbc5","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:b696f858b0c9fac8627f41d0760d15d378805df559bafebc7a351a5e887ed572"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"gnome-asahi","hardwareScope":"apple-silicon","platform":"linux/arm64","variant":"bonito"},"targetKey":"bonito:gnome-asahi:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2727054971,"desktop":"gnome","digest":"sha256:00c8ae055bedc0b2b62e03205df1fd80edc620028ae71621d292c2473fbb32d9","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:gnome-hwe","repository":"ghcr.io/tuna-os/bonito","tag":"gnome-hwe"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:3c4d6c8c1cecb65c966e06b0b3de74f3604526e959c4369d0de3bc67aabafbc7","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43356248300,"sha":"6bd608d7067bf42f7c8f8d0f03b44a434d335ce3","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-13T04:56:46Z","reason":null,"receiptDigest":"sha256:457a32f2779daab469c4257cfe466e521906991c88788c8210c91119d410d919","receiptImageDigest":"sha256:a2d5f1c8a8cc42021b79368eddd7e064629fdf33daed9196d4f88721153835f3","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:4f6538360b484607f00a39925d2de24a0cf2c4a52a4a528ffb175a1ea62f9873","engineRevision":"sha256:399389ecea74de0b9fe8495766a6e33a3592675e2106600f90ea44ae023a1bdd","indexDigest":"sha256:b1403d9643374dbd844e3797240d16eab733c708fcef1c257ac419d579c8cf2b","installerRevision":"sha256:ff28c254d0f0c3fc303cdcd2d7cae1632a55e6f92f1f887c4c6f00559d82417b","liveOverlayBaseDigest":"sha256:a2d5f1c8a8cc42021b79368eddd7e064629fdf33daed9196d4f88721153835f3","liveOverlayDigest":"sha256:5093ff3e17ef842e817ce526230ffbefd3b558a05d5d2ce81ededa1478aee593","platformManifestDigest":"sha256:a2d5f1c8a8cc42021b79368eddd7e064629fdf33daed9196d4f88721153835f3"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito"},"targetKey":"bonito:gnome-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2604896040,"desktop":"gnome","digest":"sha256:e187cfaf02e414afc54d06d7231fb8733377639d0c4fbf411d5ef012dc7803a3","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:gnome-hwe","repository":"ghcr.io/tuna-os/bonito","tag":"gnome-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:640f444c2e9591de4f2cc9d24405f38843f926c88f5929be7c02ed2087900db0","engineRevision":null,"indexDigest":"sha256:f8b5828fd4f0e7eececacd83516a5b3b418fc0314329112064a13f819bafab74","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:e187cfaf02e414afc54d06d7231fb8733377639d0c4fbf411d5ef012dc7803a3"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"gnome-hwe","hardwareScope":"generic","platform":"linux/arm64","variant":"bonito"},"targetKey":"bonito:gnome-hwe:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3354909359,"desktop":"gnome","digest":"sha256:820b204c5859934a7c1a40d605a01bc07fadc72e0d716e8e1f7d63828c42b141","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:gnome-nvidia","repository":"ghcr.io/tuna-os/bonito","tag":"gnome-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"inherited-live-overlay-stale","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:ab7549179ab86b3750897c74abc981230ccf3882842e963e87bfa9965c60bf6e","engineRevision":null,"indexDigest":"sha256:7a6ac88ca4338e52afaf2f5a01b63608463873c5086d12edbfb5c36e0d91ad9f","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:820b204c5859934a7c1a40d605a01bc07fadc72e0d716e8e1f7d63828c42b141"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito"},"targetKey":"bonito:gnome-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2743000102,"desktop":"gnome","digest":"sha256:e1bdb3aca756b112789a50c1f477cdd653a517c881b60c2aeab7eadbceac12ae","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:gnome-t2","repository":"ghcr.io/tuna-os/bonito","tag":"gnome-t2"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:1062f0b932ab8249922a13e375047453ad268e1f381576eaf7d558f8e117e27a","engineRevision":null,"indexDigest":"sha256:645062aa8195a39664b8897090664d47e075155051a6b0c3a81ddcebc7c242b1","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:e1bdb3aca756b112789a50c1f477cdd653a517c881b60c2aeab7eadbceac12ae"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome-t2","hardwareScope":"apple-t2","platform":"linux/amd64","variant":"bonito"},"targetKey":"bonito:gnome-t2:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2652393481,"desktop":"gnome","digest":"sha256:32db1a239881e01defb97d089ee3523894ebb4123b14abc933fff0adf40120e5","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:gnome-x13s","repository":"ghcr.io/tuna-os/bonito","tag":"gnome-x13s"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:b0d4bacf3b1294a3e4ad946355b520d09fa8f06b8feac5148a0e1c6adeeb4e6e","engineRevision":null,"indexDigest":"sha256:4eda93bb6096a62eed273f5d16b52df002033692749a73d91e4fbb4129472b66","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:32db1a239881e01defb97d089ee3523894ebb4123b14abc933fff0adf40120e5"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"gnome-x13s","hardwareScope":"generic","platform":"linux/arm64","variant":"bonito"},"targetKey":"bonito:gnome-x13s:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2732823913,"desktop":"gnome","digest":"sha256:d3922d504e21b19dbffb7dff9e888a1d5195356a460f662825ec91a7666a1e20","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:gnome","repository":"ghcr.io/tuna-os/bonito","tag":"gnome"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:43cfbb779ef84c05671f3fe855cc0492c5d4c3bccb72cb3835503f0a20b03160","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":42255145643,"sha":"5d689907e09034c0fa492f673dc3a718b3a9a3cc","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-06T18:54:48Z","reason":null,"receiptDigest":"sha256:5cd515187c02a10271a95c1b34a299c7fb60c475fa6162139e6d347c51cb2738","receiptImageDigest":"sha256:037c8821c2afc4bb21dc701ae9c4729b014abfe732573c033be624b46fb2ee05","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:f6683333033ea45404d1e0f299550bb9ae91a422673eabefbb37403b54c25a8d","engineRevision":"sha256:ca5a07efa6b4dbb145d15c32a777de34c3d9a984f83f6fe8e236ffe5a9038aad","indexDigest":"sha256:6298fcb3fd7f1ccbfdf3492e32a6cef73dc1dc5f3826d48bf7c99028b1a87e2b","installerRevision":"sha256:ff28c254d0f0c3fc303cdcd2d7cae1632a55e6f92f1f887c4c6f00559d82417b","liveOverlayBaseDigest":"sha256:037c8821c2afc4bb21dc701ae9c4729b014abfe732573c033be624b46fb2ee05","liveOverlayDigest":"sha256:7df8a3b3082add514a9fc8991182e2958a0805bcfae51f7b1944ab0c82a71fac","platformManifestDigest":"sha256:037c8821c2afc4bb21dc701ae9c4729b014abfe732573c033be624b46fb2ee05"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito"},"targetKey":"bonito:gnome:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2610061747,"desktop":"gnome","digest":"sha256:088c9681b2f164e11c0df5e5237a6bae8750e1ea1e6a543797817fb54b2cb238","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:gnome","repository":"ghcr.io/tuna-os/bonito","tag":"gnome"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:697577075075c84208ebcce77e765a9724f79b47378ac05e38f25954644f49d9","engineRevision":null,"indexDigest":"sha256:a51a06d0f0278e382b787ef8673e8b53cbc0b6eb39447d54e298cadc50c07483","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:088c9681b2f164e11c0df5e5237a6bae8750e1ea1e6a543797817fb54b2cb238"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"gnome","hardwareScope":"generic","platform":"linux/arm64","variant":"bonito"},"targetKey":"bonito:gnome:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":4010345831,"desktop":"kde","digest":"sha256:5105ecaa61ebef5e78935f5486ff8e0b945a225e44a4f447e96fc7c55eac3b48","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:kde-nvidia","repository":"ghcr.io/tuna-os/bonito","tag":"kde-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"inherited-live-overlay-stale","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:20b5d4280e55a2bce08a6a544de8c7091e0f5a591aced76cdb2b113754eecbf0","engineRevision":null,"indexDigest":"sha256:f42fbf6e6f75ddc397c0f2a13c0606a6b5f22f8c1d27bc5df366816a5a26da94","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:5105ecaa61ebef5e78935f5486ff8e0b945a225e44a4f447e96fc7c55eac3b48"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito"},"targetKey":"bonito:kde-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3389597920,"desktop":"kde","digest":"sha256:c4c1e4ab89c88b6da223b1aad0aea6ba1547642be53e42c8e95755e7bd7874bd","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:kde","repository":"ghcr.io/tuna-os/bonito","tag":"kde"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:68e70682b916207119a56ed4cd520a012abcbe6460edc00483991db9af7cdc8a","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":44460911329,"sha":"645f27d215a0f1b05955c33bbed665cf97513a4b","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-19T07:23:38Z","reason":null,"receiptDigest":"sha256:705a8f9fa03f5dca7a19ff30c8f03f4a698a7c9d7787a988d06aa913be667116","receiptImageDigest":"sha256:a9d7e738ea4c62313182d9dc37408073cfcadc99bc93a3831edaf512c4d0e659","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:d846ec2ed7805d49944a78fe79d4cae1187caa7eefcbf4885fbbb920aaef9807","engineRevision":"sha256:b7373922a826a803b410da2a7f8a6aaaa4a928cc09ebca363bef70074c590d1a","indexDigest":"sha256:0219e237f5c46c75dac2b1bb0b3daf4baeed68a3b8b191de6a4b3192335b1d76","installerRevision":"sha256:ac048f1a004e04b6f97db92853cd2fe52c5c6bbe07644bba8624449484cfd5e4","liveOverlayBaseDigest":"sha256:a9d7e738ea4c62313182d9dc37408073cfcadc99bc93a3831edaf512c4d0e659","liveOverlayDigest":"sha256:69f822125fdb84bc4a09bea0a4ef6d89e06b6d977a631528f3e1c89206fe356c","platformManifestDigest":"sha256:a9d7e738ea4c62313182d9dc37408073cfcadc99bc93a3831edaf512c4d0e659"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito"},"targetKey":"bonito:kde:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3239555066,"desktop":"kde","digest":"sha256:3837e587e24cdb28ea235cd1632aad0751e34211641af2f5d29d4bdeed2fb6cb","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:kde","repository":"ghcr.io/tuna-os/bonito","tag":"kde"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:0df462300dfb507f360d81a836a9500f474d788c1c8e39e9ca806cf04500d2ad","engineRevision":null,"indexDigest":"sha256:10a144ad1af100680f797a9232e149951cecb3517145528eea75a9fffd147151","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:3837e587e24cdb28ea235cd1632aad0751e34211641af2f5d29d4bdeed2fb6cb"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"kde","hardwareScope":"generic","platform":"linux/arm64","variant":"bonito"},"targetKey":"bonito:kde:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2954458258,"desktop":"niri","digest":"sha256:d933b309ce64dcf21e328b7d830affb5aafa7a912eb19f1375df86c3d30e99eb","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:niri-nvidia","repository":"ghcr.io/tuna-os/bonito","tag":"niri-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:2244810a7c324872ef1884efedece87e287a85e226bd8c84f75bb5210275b443","engineRevision":null,"indexDigest":"sha256:a81ff8a652887cab764efb9fe52a232ce28bf521e7316a6700bf5b2d81b36f60","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:d933b309ce64dcf21e328b7d830affb5aafa7a912eb19f1375df86c3d30e99eb"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"niri-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito"},"targetKey":"bonito:niri-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2334001083,"desktop":"niri","digest":"sha256:28f1374e4f914dd67dd5a6f216c0845c902c01f4a23f3bdbd759792f904100f4","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:niri","repository":"ghcr.io/tuna-os/bonito","tag":"niri"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:0bc1c17a49052c7181631b6735e832bbd641109f6eeabde92cd8d983bc5a20c9","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":44970588148,"sha":"11dea2b44e62c8bd10506f1e836e74b267f2fbaa","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-22T04:03:40Z","reason":null,"receiptDigest":"sha256:1e0c5fb100682fefe48d5c702ce05585f3b33ece28998ca4bd31eba1e6d12c31","receiptImageDigest":"sha256:650a61acb54f04dd1a6eb0ca45c979fc72d4e46bdf72e190090e1cbfe8e5bdd9","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:19cd5b588b646ef7a354ea37a7af66f57b7d5ef2425eda1409753cb023c56ace","engineRevision":"sha256:ffa3f87ed2e3ffb45f9ce8ba5811b0dd02ee6b9322a2b2b429949f996a6887d1","indexDigest":null,"installerRevision":"sha256:cb947f1c02aaa624b207af488d099d85b1f758d23ac032cf4311d1dd1e0c4943","liveOverlayBaseDigest":"sha256:650a61acb54f04dd1a6eb0ca45c979fc72d4e46bdf72e190090e1cbfe8e5bdd9","liveOverlayDigest":"sha256:b0963cfea1e8d8443509a44507bb1d21f435e67a68c38862f0d5b0a2c9013c62","platformManifestDigest":"sha256:650a61acb54f04dd1a6eb0ca45c979fc72d4e46bdf72e190090e1cbfe8e5bdd9"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"niri","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito"},"targetKey":"bonito:niri:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2213511515,"desktop":"niri","digest":"sha256:35292ab6d52ed8f3a7d3169bcc0525577aa9da5346b1ca2ebd2dcf596fc77c00","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:niri","repository":"ghcr.io/tuna-os/bonito","tag":"niri"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:ec83907816b81cbe8b936b4ee7d1f83351b883a1662fc957091953716ed07d76","engineRevision":null,"indexDigest":"sha256:bab602526ace96771926fac8db7d86f663b98d9ec0ca8542df68d8ceaf8ce740","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:35292ab6d52ed8f3a7d3169bcc0525577aa9da5346b1ca2ebd2dcf596fc77c00"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"niri","hardwareScope":"generic","platform":"linux/arm64","variant":"bonito"},"targetKey":"bonito:niri:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2419660481,"desktop":"tuna","digest":"sha256:c22a0896907e1ad9a50f91e5d4c636170cf42cb145b963e59e13fd2e12125721","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:tuna","repository":"ghcr.io/tuna-os/bonito","tag":"tuna"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:2a8e9dd0094a855c1302e34c3e813d5fd87e6416fe28efd94d3b3c3fb55cd5ae","engineRevision":null,"indexDigest":"sha256:428495765316be49161f24ae09a3ef399e9f20aebd00945e1215a2834f30e438","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:c22a0896907e1ad9a50f91e5d4c636170cf42cb145b963e59e13fd2e12125721"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"tuna","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito"},"targetKey":"bonito:tuna:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3289320562,"desktop":"xfce","digest":"sha256:42f00eb329b76f2dcce58372d187d95e870954a831ecaedb1063d4dbb6891d20","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:xfce-nvidia","repository":"ghcr.io/tuna-os/bonito","tag":"xfce-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"inherited-live-overlay-stale","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:38740f82504f0cc2af06d79d98b87d89597f195c90abd3f8c14b1c6e5787eeb8","engineRevision":null,"indexDigest":"sha256:0cd4c3fea09099ed8904aec61df5bff79a482de7c54512a3286ef032c1ab7276","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:42f00eb329b76f2dcce58372d187d95e870954a831ecaedb1063d4dbb6891d20"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito"},"targetKey":"bonito:xfce-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2669847699,"desktop":"xfce","digest":"sha256:223ff434186d81a3fe95bf28be69f610ce8301b9165297046f85047415f29569","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:xfce","repository":"ghcr.io/tuna-os/bonito","tag":"xfce"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:7d24fef25e3bfd6a4a7c8e15e7b4276389eb49cf5a66e4117b78fb66d02d301c","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43357260660,"sha":"1f2ebb7a53f95b29a8aea716c48fcac0715dde9f","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-13T05:30:03Z","reason":null,"receiptDigest":"sha256:9d57cfe0b8f63f41008f5a24b4d8bc8940f0480a528bb9df559263f026ed8bae","receiptImageDigest":"sha256:00e5d2c2fda3e0099c573279e60d5541ea3c7571864a5fb9e267ed72de10e07f","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:c4260b4c1dab8e40c553c6518f49a86e2bd2ae63c3ee8720e07fcd2c6bea5e99","engineRevision":"sha256:399389ecea74de0b9fe8495766a6e33a3592675e2106600f90ea44ae023a1bdd","indexDigest":"sha256:0e685fbc10db7f97f8d4ae38e762656c0ee0b301f75fd784bcbd6b2fb525ba9a","installerRevision":"sha256:375556f32b64a1a474f97cc5e38c3efd8fc1588b29f94d8f00177ba1618ba673","liveOverlayBaseDigest":"sha256:00e5d2c2fda3e0099c573279e60d5541ea3c7571864a5fb9e267ed72de10e07f","liveOverlayDigest":"sha256:a7d472b2c2d2a4bd69c639780ddc55ef69835580e87bb928b61f35cf1351710a","platformManifestDigest":"sha256:00e5d2c2fda3e0099c573279e60d5541ea3c7571864a5fb9e267ed72de10e07f"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito"},"targetKey":"bonito:xfce:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2534782184,"desktop":"xfce","digest":"sha256:a553803ae2fe6059039d2629be448a113a995bc97ec4c3953f32fa979239c40b","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:xfce","repository":"ghcr.io/tuna-os/bonito","tag":"xfce"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:38f69e3437f7182a750a00bbcdda20c21b6e17456c9f20463169c777d82a59ea","engineRevision":null,"indexDigest":"sha256:5b2663da749414917c865bf62c24558a6d6347063684b528785de43743528738","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:a553803ae2fe6059039d2629be448a113a995bc97ec4c3953f32fa979239c40b"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"xfce","hardwareScope":"generic","platform":"linux/arm64","variant":"bonito"},"targetKey":"bonito:xfce:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1106111564,"desktop":"","digest":"sha256:13d5006c3c847d4b7ee6dafa3ef81ff2fb7c57b726ebf803cec63b532c3ca2b4","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/flounder:base-sid","repository":"ghcr.io/tuna-os/flounder","tag":"base-sid"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:a66d48684b655f948f77af9b5f69915c8646fb0e029bff7b860796d9fb8bf776","engineRevision":null,"indexDigest":"sha256:5ba7b80fb32ed8ddafe3447509227606f861d3da049c8473362932271dee1062","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:13d5006c3c847d4b7ee6dafa3ef81ff2fb7c57b726ebf803cec63b532c3ca2b4"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base","hardwareScope":"generic","platform":"linux/amd64","variant":"flounder-sid"},"targetKey":"flounder-sid:base:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2245270641,"desktop":"gnome","digest":"sha256:f3b9d5d344e049a17fb96c363db0e5a0c5f745c5bb90938ec26484fbece4ad8e","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/flounder:gnome-nvidia-sid","repository":"ghcr.io/tuna-os/flounder","tag":"gnome-nvidia-sid"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"inherited-live-overlay-stale","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:be7bc710f5f3549e9dc1203d2783f5aad73a11b99bb98d576093ca225342dafa","engineRevision":null,"indexDigest":"sha256:0174cb2fb334676e1a35f087cffffa34c68f01b6da0e8c086e65e42c824c61cc","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:f3b9d5d344e049a17fb96c363db0e5a0c5f745c5bb90938ec26484fbece4ad8e"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"flounder-sid"},"targetKey":"flounder-sid:gnome-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1775836508,"desktop":"gnome","digest":"sha256:fe025fd09f723e8ad1f6a707ff45e00a041d062b3d93590c24b5ca31636f9ebb","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/flounder:gnome-sid","repository":"ghcr.io/tuna-os/flounder","tag":"gnome-sid"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:82b5a8305c4e5bc9964c84b20957774a2a958034977a6452994e8056569e8ff4","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43575869836,"sha":"f36f468b14e4bfbcb3bfe5ce77273101d5155959","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-14T09:52:49Z","reason":null,"receiptDigest":"sha256:98492a120626e3b295448d98556ac37ce39eb8023dac061e4f6bdb3134beda4a","receiptImageDigest":"sha256:c5f41b2b548dacfc61c3c4cf88d79de581ff1fd49187fa4068084e1de512b1e4","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:0cdf61101dd6cf21cc204c99b39f0d040eaa1b25d2ced3abcce5d8c2e034785f","engineRevision":"sha256:2aafadae4f9a2c830d6152e26aa074ee897cd65a4a0a118f4f888556fe215a55","indexDigest":"sha256:01084281ba2e2f1a9b8dbbf35c3d8f4504a72a406bcf8071dd386f4573a2e310","installerRevision":"sha256:ff28c254d0f0c3fc303cdcd2d7cae1632a55e6f92f1f887c4c6f00559d82417b","liveOverlayBaseDigest":"sha256:c5f41b2b548dacfc61c3c4cf88d79de581ff1fd49187fa4068084e1de512b1e4","liveOverlayDigest":"sha256:cf34bb1c3f4191ba97b6302789a3e18ba14b317971beeb931505c9b492cda4a6","platformManifestDigest":"sha256:c5f41b2b548dacfc61c3c4cf88d79de581ff1fd49187fa4068084e1de512b1e4"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome","hardwareScope":"generic","platform":"linux/amd64","variant":"flounder-sid"},"targetKey":"flounder-sid:gnome:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1976282674,"desktop":"kde","digest":"sha256:c1704fffe789401f317f0fbc37aabb37880de4dfc47c61187aa2b4f95fc96cec","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/flounder:kde-nvidia-sid","repository":"ghcr.io/tuna-os/flounder","tag":"kde-nvidia-sid"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:adebae93f43d40aea4d2166e609c633ea3c0e9fc1aa42229522d266574da10c8","engineRevision":null,"indexDigest":"sha256:84bd82efb085df864e0fcfb3ba8a854ba7c38814db8d9f500ed893d92bcabf05","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:c1704fffe789401f317f0fbc37aabb37880de4dfc47c61187aa2b4f95fc96cec"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"flounder-sid"},"targetKey":"flounder-sid:kde-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1487163590,"desktop":"kde","digest":"sha256:be0c77141bf5337bca991cf59ff4d3ff14204da02e05183ddf1f1eb881ae14f1","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/flounder:kde-sid","repository":"ghcr.io/tuna-os/flounder","tag":"kde-sid"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:de773d388cb9427613eed74ca6194fd0b3cbd6f29245aa42614c6ab7df15693b","engineRevision":null,"indexDigest":"sha256:c3e2757ceebf543e3b969f4cb1f5a6daabde157660617dab5104fa83c0980026","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:be0c77141bf5337bca991cf59ff4d3ff14204da02e05183ddf1f1eb881ae14f1"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde","hardwareScope":"generic","platform":"linux/amd64","variant":"flounder-sid"},"targetKey":"flounder-sid:kde:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1602540061,"desktop":"tuna","digest":"sha256:649b559aa6a733d6ad188062c68a3e663ef7ef9e3c68a117ce21d2ed09e73a4d","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/flounder:tuna-sid","repository":"ghcr.io/tuna-os/flounder","tag":"tuna-sid"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:43d1d9b50b1049bdfaeee2b4132db0cb6aeadfb65b04188844f7cfd111f01726","engineRevision":null,"indexDigest":"sha256:9d40d0aa8af91083c6fe70cde9738fbd077dc27dc85899c1d386c56a84883ae1","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:649b559aa6a733d6ad188062c68a3e663ef7ef9e3c68a117ce21d2ed09e73a4d"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"tuna","hardwareScope":"generic","platform":"linux/amd64","variant":"flounder-sid"},"targetKey":"flounder-sid:tuna:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1738603603,"desktop":"xfce","digest":"sha256:480ad2ca168b17e5ac246a13bbd6db7504c861dd061e6462b3eb3ab5096e39e6","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/flounder:xfce-nvidia-sid","repository":"ghcr.io/tuna-os/flounder","tag":"xfce-nvidia-sid"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"inherited-live-overlay-stale","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:c353adf870020059bd37327bae389637d2ef128c28c19e1063a5c8c1b26a81aa","engineRevision":null,"indexDigest":"sha256:867f8b0a4a497fb5ca3c128dfa2bebe6fea0e70596d5af74f29d56706eb37661","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:480ad2ca168b17e5ac246a13bbd6db7504c861dd061e6462b3eb3ab5096e39e6"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"flounder-sid"},"targetKey":"flounder-sid:xfce-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1248979181,"desktop":"xfce","digest":"sha256:fae578075e30010519fc006c45de8ab798a8a5c581fb9a0958e19f8d1e6d0093","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/flounder:xfce-sid","repository":"ghcr.io/tuna-os/flounder","tag":"xfce-sid"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:e776ecfb42d3875763072cfbd6e9f9197bb1c51de79bceb48e9ac0501cb6cc82","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43588734888,"sha":"ce993ca6bb0e1b52200a26e392eb8f367fb6c3c5","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-14T12:40:56Z","reason":null,"receiptDigest":"sha256:b987d374f8ecf125b0e8a03aa52cdffc6bd1f76298b6573046e15e3f5e13c447","receiptImageDigest":"sha256:4169dd2af0b0e141e2d360c6b07e757d6c45686b4badf52b3e90bfb86600714b","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:2949b400c090b31a9e4486077f16da59034039c95ff98da1d03a50cbc16cd4e9","engineRevision":"sha256:c8009911f5b2e75ec33a40811dc047bf9545b91a604356f2b85631e1c323da9d","indexDigest":"sha256:0a3a325bb69a82f82e38873f7add61148825e48a08f83eab890bb299663437d2","installerRevision":"sha256:ee0ccd0b4dc0e26818b2e21eb17cd6ddac0f7ec0ffbfb507441adc824c752d3a","liveOverlayBaseDigest":"sha256:4169dd2af0b0e141e2d360c6b07e757d6c45686b4badf52b3e90bfb86600714b","liveOverlayDigest":"sha256:884f4276d35c46d8b3c99350dac05be81d2091e8e1c00308e9c79328bf354a23","platformManifestDigest":"sha256:4169dd2af0b0e141e2d360c6b07e757d6c45686b4badf52b3e90bfb86600714b"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce","hardwareScope":"generic","platform":"linux/amd64","variant":"flounder-sid"},"targetKey":"flounder-sid:xfce:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1060664358,"desktop":"","digest":"sha256:e17bb1a0e9a40b8ae503733e225b98fec136e2854d7d0e7bf7813ffa79282976","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/flounder:base","repository":"ghcr.io/tuna-os/flounder","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:b3e9d83ae2578160f431a3b2cd74af69cabc4e4707a16fef6f78166492f49e0c","engineRevision":null,"indexDigest":"sha256:0d08b3d65a2f6107bdd98db0a162ca37cc45aeecd2cbb510e5056ab253292c56","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:e17bb1a0e9a40b8ae503733e225b98fec136e2854d7d0e7bf7813ffa79282976"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base","hardwareScope":"generic","platform":"linux/amd64","variant":"flounder"},"targetKey":"flounder:base:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1001428860,"desktop":"","digest":"sha256:bdf9c5720ffc21f8ac2e37308059e499360445bf990d52725f7963220d6af8e3","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/flounder:base","repository":"ghcr.io/tuna-os/flounder","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:c5f43c9d448b8d7455db0663bd581dfc4c93387a31c90efc74d1c7f55e9e66b3","engineRevision":null,"indexDigest":"sha256:0d08b3d65a2f6107bdd98db0a162ca37cc45aeecd2cbb510e5056ab253292c56","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:bdf9c5720ffc21f8ac2e37308059e499360445bf990d52725f7963220d6af8e3"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"base","hardwareScope":"generic","platform":"linux/arm64","variant":"flounder"},"targetKey":"flounder:base:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1914247613,"desktop":"kde","digest":"sha256:6cbcea2565fb33c61d3b97cabe905a7382f98f94457d0da1089f24238add71aa","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/flounder:kde-nvidia","repository":"ghcr.io/tuna-os/flounder","tag":"kde-nvidia"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","inheritedFrom":"flounder:kde:linux/amd64","isoDigest":"sha256:d4b88289cd23d3834efc3506b24d5863c5fa517413a71da0042b44c1b0ea7f22","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43599935725,"sha":"e6547558a9ab67b4453ce5f05fc9e8c22db98d19","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-14T14:42:15Z","reason":null,"receiptDigest":"sha256:abd9c620c102e81524654644c293217b1151cc8348c42d09100c6ecd7e3cc7ab","receiptImageDigest":"sha256:a436fa6b18d14a393c48283712b65f692fed25084c202c0cfda5aa8ea895f8ab","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:20afadf1477c95abc251edc55b2727eb91a4b9ba25f6234a9f09bf300bf474cd","engineRevision":"sha256:53f9d21b2cbc2d87cfb012ce613f6e9b7e94374c80ca20ead678d2ecadedc550","indexDigest":"sha256:dfefa46ba90c7ecede88a147ead02f1208e901cd3b37cd5e8fce35cfce1773ef","installerRevision":"sha256:393513f6ce1008c0ad4453ed631bed8376f78b0a540d2093c78af0d5d05c184d","liveOverlayBaseDigest":"sha256:6cbcea2565fb33c61d3b97cabe905a7382f98f94457d0da1089f24238add71aa","liveOverlayDigest":"sha256:399f743435bcd4819bb751b4c6b5d68270bc2d858bd61db6db538a5a0300b2a1","platformManifestDigest":"sha256:6cbcea2565fb33c61d3b97cabe905a7382f98f94457d0da1089f24238add71aa"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"flounder"},"targetKey":"flounder:kde-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1423187864,"desktop":"kde","digest":"sha256:0cf03bd96f133e6fdf5d4bb566eaf019b475a56bee73088a2e7ae8e42f27b5e6","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/flounder:kde","repository":"ghcr.io/tuna-os/flounder","tag":"kde"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:d4b88289cd23d3834efc3506b24d5863c5fa517413a71da0042b44c1b0ea7f22","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43599935725,"sha":"e6547558a9ab67b4453ce5f05fc9e8c22db98d19","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-14T14:42:15Z","reason":null,"receiptDigest":"sha256:abd9c620c102e81524654644c293217b1151cc8348c42d09100c6ecd7e3cc7ab","receiptImageDigest":"sha256:a436fa6b18d14a393c48283712b65f692fed25084c202c0cfda5aa8ea895f8ab","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:c16b4ed4cfbf31cd05923712381356bf6d1c8d0d8ede55af78664ac6880646de","engineRevision":"sha256:53f9d21b2cbc2d87cfb012ce613f6e9b7e94374c80ca20ead678d2ecadedc550","indexDigest":"sha256:caebe9e0a62f940868cdb0b6ffb51eb947599ffcd310731552c085729041198e","installerRevision":"sha256:393513f6ce1008c0ad4453ed631bed8376f78b0a540d2093c78af0d5d05c184d","liveOverlayBaseDigest":"sha256:a436fa6b18d14a393c48283712b65f692fed25084c202c0cfda5aa8ea895f8ab","liveOverlayDigest":"sha256:ae7cb7f144b005dfed77514ed2ae48dd4c8f0223eeb73c7f2d5bf1d89d30347d","platformManifestDigest":"sha256:a436fa6b18d14a393c48283712b65f692fed25084c202c0cfda5aa8ea895f8ab"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde","hardwareScope":"generic","platform":"linux/amd64","variant":"flounder"},"targetKey":"flounder:kde:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1534494081,"desktop":"tuna","digest":"sha256:e8793d6cf54a7077f450e5a413af868d5cf02c588e3ad77bd1a34e0b3e3ab391","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/flounder:tuna","repository":"ghcr.io/tuna-os/flounder","tag":"tuna"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:1c8fd799cdb72eb136313fce0241c5c5183f935c2af30c9091154f494f0acc60","engineRevision":null,"indexDigest":"sha256:af020aa671c99fcd9a532be89c4b88e8e538d23bc8cb868795a1da8f7b284566","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:e8793d6cf54a7077f450e5a413af868d5cf02c588e3ad77bd1a34e0b3e3ab391"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"tuna","hardwareScope":"generic","platform":"linux/amd64","variant":"flounder"},"targetKey":"flounder:tuna:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1683234675,"desktop":"xfce","digest":"sha256:67eea036abb3adc54d9c2194cda503ebe021218be6dd2fcc3f6f79afbff21109","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/flounder:xfce-nvidia","repository":"ghcr.io/tuna-os/flounder","tag":"xfce-nvidia"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","inheritedFrom":"flounder:xfce:linux/amd64","isoDigest":"sha256:c2d0f68a3faeaf76d5cef601fe756bd4920697c8f4bfa91fe7a51ead4776fdf7","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43578319704,"sha":"4cfc114c6add4afc304924f43fc7bbdeddd4a515","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-14T10:09:34Z","reason":null,"receiptDigest":"sha256:87f6f220fd66e96c9282ab460bec7c252fb0d3a372c1f495d1986f2c19e88ad3","receiptImageDigest":"sha256:ec79fa9a7ec9499d09258f39716e3ab162b1356572fd5e879950963b17a5d664","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:646ba1da2d876dfcb7e2cfe0ac87532ede08ba61914b9b662540ea465e4e19af","engineRevision":"sha256:2aafadae4f9a2c830d6152e26aa074ee897cd65a4a0a118f4f888556fe215a55","indexDigest":"sha256:6d79d3f41dff0d199f54d898ea21374e62c19da13f19f9765992b42480b8dc07","installerRevision":"sha256:ee0ccd0b4dc0e26818b2e21eb17cd6ddac0f7ec0ffbfb507441adc824c752d3a","liveOverlayBaseDigest":"sha256:67eea036abb3adc54d9c2194cda503ebe021218be6dd2fcc3f6f79afbff21109","liveOverlayDigest":"sha256:0a1385aa3be8038715bc5cfc24f6443b101158d55c08922b5ab993e6942fc48f","platformManifestDigest":"sha256:67eea036abb3adc54d9c2194cda503ebe021218be6dd2fcc3f6f79afbff21109"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"flounder"},"targetKey":"flounder:xfce-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1192010215,"desktop":"xfce","digest":"sha256:e8a7704566cf2f0af44a0f14d28bcaf4d9ed56e41a1e835b4072325a1d11ab6c","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/flounder:xfce","repository":"ghcr.io/tuna-os/flounder","tag":"xfce"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:c2d0f68a3faeaf76d5cef601fe756bd4920697c8f4bfa91fe7a51ead4776fdf7","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43578319704,"sha":"4cfc114c6add4afc304924f43fc7bbdeddd4a515","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-14T10:09:34Z","reason":null,"receiptDigest":"sha256:87f6f220fd66e96c9282ab460bec7c252fb0d3a372c1f495d1986f2c19e88ad3","receiptImageDigest":"sha256:ec79fa9a7ec9499d09258f39716e3ab162b1356572fd5e879950963b17a5d664","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:c4d9151f072a25d4b059673b54e69e04d5e4f63aa6878840c2c6acedc920b73a","engineRevision":"sha256:2aafadae4f9a2c830d6152e26aa074ee897cd65a4a0a118f4f888556fe215a55","indexDigest":null,"installerRevision":"sha256:ee0ccd0b4dc0e26818b2e21eb17cd6ddac0f7ec0ffbfb507441adc824c752d3a","liveOverlayBaseDigest":"sha256:ec79fa9a7ec9499d09258f39716e3ab162b1356572fd5e879950963b17a5d664","liveOverlayDigest":"sha256:6dd6281ebf954fda4acffc3feb66f57ff03ee6c25b4bbbff979ff58614ffd3bc","platformManifestDigest":"sha256:ec79fa9a7ec9499d09258f39716e3ab162b1356572fd5e879950963b17a5d664"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce","hardwareScope":"generic","platform":"linux/amd64","variant":"flounder"},"targetKey":"flounder:xfce:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1809393858,"desktop":"","digest":"sha256:ee46b485c65e68e8a12aa48da6d1e8053ba743f1ade2254b73b5c2fef21b442d","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/grouper:base","repository":"ghcr.io/tuna-os/grouper","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:cfe0729ea0967004348fa40108c9bb44b5a699d26659e5dd9ab55e28b46b856e","engineRevision":null,"indexDigest":"sha256:55eefd24704e6aa2f9a3eae9a56b2b19b0154a96dae1b7a3059f0238145b181f","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:ee46b485c65e68e8a12aa48da6d1e8053ba743f1ade2254b73b5c2fef21b442d"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base","hardwareScope":"generic","platform":"linux/amd64","variant":"grouper"},"targetKey":"grouper:base:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1803159329,"desktop":"","digest":"sha256:2c00a2e24083871e0878cdfb99cbce2cd8a8df45d8d296c29df20a81542895ef","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/grouper:base","repository":"ghcr.io/tuna-os/grouper","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:0aadbc642929f637f1fa9dd5a2cfebf6def4101059cd598241ac48fcc9d0df93","engineRevision":null,"indexDigest":"sha256:55eefd24704e6aa2f9a3eae9a56b2b19b0154a96dae1b7a3059f0238145b181f","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:2c00a2e24083871e0878cdfb99cbce2cd8a8df45d8d296c29df20a81542895ef"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"base","hardwareScope":"generic","platform":"linux/arm64","variant":"grouper"},"targetKey":"grouper:base:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2235008890,"desktop":"cosmic","digest":"sha256:0a578f793d4fc694d00d5eb945a5aafccd1e6d82fb69b8b4a081e221db5fd39b","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/grouper:cosmic","repository":"ghcr.io/tuna-os/grouper","tag":"cosmic"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:2b5d9705850b5074c8b4859edf5126f3e50c477167ffd79ff09490180bfecdd7","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43519057122,"sha":"72d171d2cd8b8be431201f787f453bb3e957aeb2","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-14T00:24:57Z","reason":null,"receiptDigest":"sha256:238702a37a21397093f8b97ff9da9a517c5a614137b4d5d8ea866fa7746a4e09","receiptImageDigest":"sha256:57257478453b6af5567852d8ed39d586df4f3a0a0fbdddfa53716a2d13b55346","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:baab1057092e02cc32d9a6815acd8389b05ea74417435e7588d177b711d55fc6","engineRevision":"sha256:399389ecea74de0b9fe8495766a6e33a3592675e2106600f90ea44ae023a1bdd","indexDigest":"sha256:348c5dd14d04fb81dd50165146ede6ff54bef7a376541ba1e9180cbb7323f559","installerRevision":"sha256:4170e55bcf2ae01ec21ffd2c17a52228e4ffc779f6a4802a498fb3c78a06aa99","liveOverlayBaseDigest":"sha256:57257478453b6af5567852d8ed39d586df4f3a0a0fbdddfa53716a2d13b55346","liveOverlayDigest":"sha256:659bc287677767fc86511860788edd66ae36c013e2a78744f9e166924c52f62d","platformManifestDigest":"sha256:57257478453b6af5567852d8ed39d586df4f3a0a0fbdddfa53716a2d13b55346"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"cosmic","hardwareScope":"generic","platform":"linux/amd64","variant":"grouper"},"targetKey":"grouper:cosmic:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2190426229,"desktop":"gnome","digest":"sha256:4f6d1187d392cdf88206a2cf5afda1f00aa66eaa02ebfe5cbea7783b4646e25a","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/grouper:gnome-asahi","repository":"ghcr.io/tuna-os/grouper","tag":"gnome-asahi"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:b093c36322cc2483759c19f26b8b62220da12ad564eb6c3fc3c8e6384fb68192","engineRevision":null,"indexDigest":"sha256:0662061e583f28c034261358b3c3b3bec983566a8fa4965bcb1093bfce0f9d9b","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:4f6d1187d392cdf88206a2cf5afda1f00aa66eaa02ebfe5cbea7783b4646e25a"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"gnome-asahi","hardwareScope":"apple-silicon","platform":"linux/arm64","variant":"grouper"},"targetKey":"grouper:gnome-asahi:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2183338049,"desktop":"gnome","digest":"sha256:b4ebf90b2366d2493a6fb09f227ad100300a366ea5af50f11406f69ee9083364","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/grouper:gnome-zfs","repository":"ghcr.io/tuna-os/grouper","tag":"gnome-zfs"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:dc1647dc5a1e2ea1b3f9e847390d7791b7cc859c7ac28481a791b3764c267a90","engineRevision":null,"indexDigest":"sha256:9eb64a1fc75eda3d21bfafd0e4daba2ea282bb4acd7f41dfd1adba3fc664cc92","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:b4ebf90b2366d2493a6fb09f227ad100300a366ea5af50f11406f69ee9083364"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome-zfs","hardwareScope":"generic","platform":"linux/amd64","variant":"grouper"},"targetKey":"grouper:gnome-zfs:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2172112072,"desktop":"gnome","digest":"sha256:2e25f7394ee0881232f514f5c882ab1ccefb5bc3a7c9dbfac0f40978f21c5bf6","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/grouper:gnome-zfs","repository":"ghcr.io/tuna-os/grouper","tag":"gnome-zfs"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:abbae988c2d5f40ecc042e3e627a7e6e75849217a84005bab4fd64a9b079e5b4","engineRevision":null,"indexDigest":"sha256:9eb64a1fc75eda3d21bfafd0e4daba2ea282bb4acd7f41dfd1adba3fc664cc92","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:2e25f7394ee0881232f514f5c882ab1ccefb5bc3a7c9dbfac0f40978f21c5bf6"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"gnome-zfs","hardwareScope":"generic","platform":"linux/arm64","variant":"grouper"},"targetKey":"grouper:gnome-zfs:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2285387284,"desktop":"gnome","digest":"sha256:34a29266c5d7ef6466b90dcec9a8c91c6a0408512be284eedd17a2039c2b74ff","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/grouper:gnome","repository":"ghcr.io/tuna-os/grouper","tag":"gnome"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:aba6124e6cc99f9a945bc852a68800389d2677b5cbc0490950068d9f4e0e1fda","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43189769843,"sha":"8908022434d08fe8ba3c603eb24aebbad4332e31","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-12T10:36:12Z","reason":null,"receiptDigest":"sha256:afbf6cc65fd841cad1cbbc8f508048bddd4ce7e5b288e4c03e962834dc7f6990","receiptImageDigest":"sha256:fae8a52a6ba28ca7a2bdb4a6b14f574947ddd275038ade3f21b32b763d4cf9c4","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:5517e7996dbcfe3b16f6a4b106a8b604a7b79a93c4eb801d6d1a5d45b946d1c7","engineRevision":"sha256:0d7d21ccf19fb0b6f8578f34bcc085578ee698ea2db6f075e255ea992599d26a","indexDigest":"sha256:2689524279e30ef7969a6b1230459c6b86a3399211b209fa3bf4e9454f502a5f","installerRevision":"sha256:ff28c254d0f0c3fc303cdcd2d7cae1632a55e6f92f1f887c4c6f00559d82417b","liveOverlayBaseDigest":"sha256:fae8a52a6ba28ca7a2bdb4a6b14f574947ddd275038ade3f21b32b763d4cf9c4","liveOverlayDigest":"sha256:b7a11d52258d9038bb53ab367857c1ffe952a621b51376a8c8e7925cbc8ecb5b","platformManifestDigest":"sha256:fae8a52a6ba28ca7a2bdb4a6b14f574947ddd275038ade3f21b32b763d4cf9c4"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome","hardwareScope":"generic","platform":"linux/amd64","variant":"grouper"},"targetKey":"grouper:gnome:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2273702517,"desktop":"gnome","digest":"sha256:dad5e9c631ef8e6bb674195abcb948b92d5c97421397a001ce16dd64d924c036","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/grouper:gnome","repository":"ghcr.io/tuna-os/grouper","tag":"gnome"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:9597dee1bf9d18d69248d52c6f20eeca32039f7b593d61956ec28dbd9a14266e","engineRevision":null,"indexDigest":"sha256:5edbbd3ebc4835f289b5681f5fea27265fa4f1c31242e6ff965530b7b5ea42c0","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:dad5e9c631ef8e6bb674195abcb948b92d5c97421397a001ce16dd64d924c036"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"gnome","hardwareScope":"generic","platform":"linux/arm64","variant":"grouper"},"targetKey":"grouper:gnome:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2108955234,"desktop":"kde","digest":"sha256:c0dffa9d6c675c8d6ce5f9cec76e52c272a4e1f340651bfd81c5050a29e2cf18","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/grouper:kde","repository":"ghcr.io/tuna-os/grouper","tag":"kde"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:a85f8b7e73cce49738a06949073f8736e3913200f79a6421a2c4bd51e18aa396","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43599944357,"sha":"e6547558a9ab67b4453ce5f05fc9e8c22db98d19","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-14T14:51:31Z","reason":null,"receiptDigest":"sha256:135c899586537d5f810579294e013ec094dfcb783d95f868187acd88f9171c7e","receiptImageDigest":"sha256:7e2341f30f8b26583272617a292666081d7ab0ae706da42338c6a59bb7cdff28","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:58ecb34e44cd889ccadce72af4244348e8fc7d47d1c587b935424e9aa819a91e","engineRevision":"sha256:53f9d21b2cbc2d87cfb012ce613f6e9b7e94374c80ca20ead678d2ecadedc550","indexDigest":"sha256:91c7557ad174a310a0b8e0b850f951c4b07b6afc7c0b81168fd9c65c950249c2","installerRevision":"sha256:393513f6ce1008c0ad4453ed631bed8376f78b0a540d2093c78af0d5d05c184d","liveOverlayBaseDigest":"sha256:7e2341f30f8b26583272617a292666081d7ab0ae706da42338c6a59bb7cdff28","liveOverlayDigest":"sha256:3434ad0176260d0d2edba8d1bbc654fe8022683ce66a811fdc4d01c37b2c889b","platformManifestDigest":"sha256:7e2341f30f8b26583272617a292666081d7ab0ae706da42338c6a59bb7cdff28"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde","hardwareScope":"generic","platform":"linux/amd64","variant":"grouper"},"targetKey":"grouper:kde:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2099781677,"desktop":"kde","digest":"sha256:b67e015f503edae1badfa04252e1ecfb9bc4c40b5947cc2474ab502c33d284e3","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/grouper:kde","repository":"ghcr.io/tuna-os/grouper","tag":"kde"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:d235d159a2fe6ca510c2a3757bc2566a8c2a06114e4f793e9d00569d7d4b21eb","engineRevision":null,"indexDigest":"sha256:cc03d61a04461cb2e96fa656adbda99f56c1ef5a156d16018e3cd25ee069984d","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:b67e015f503edae1badfa04252e1ecfb9bc4c40b5947cc2474ab502c33d284e3"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"kde","hardwareScope":"generic","platform":"linux/arm64","variant":"grouper"},"targetKey":"grouper:kde:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2270584630,"desktop":"tuna","digest":"sha256:94ce232fd1f5ca51776aab14df466fc2937a2e1ccef2b8ab358aacabe8067c32","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/grouper:tuna","repository":"ghcr.io/tuna-os/grouper","tag":"tuna"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:112f84e8b6605bad240dbebe7f1feb66f3f27c3316b9741a9792361fb3d75843","engineRevision":null,"indexDigest":"sha256:e85485ca6d1abe9c30e0fb067c96a78aee7dd159201583b0a259f6ca0e2387bd","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:94ce232fd1f5ca51776aab14df466fc2937a2e1ccef2b8ab358aacabe8067c32"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"tuna","hardwareScope":"generic","platform":"linux/amd64","variant":"grouper"},"targetKey":"grouper:tuna:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1862325508,"desktop":"xfce","digest":"sha256:156889c392d77cf39d0903b19d43f0d900ec02048e104a32b152568c7e1dfc5d","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/grouper:xfce","repository":"ghcr.io/tuna-os/grouper","tag":"xfce"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:aed05d9f3587c17ba7b5f2db09816bed220e40ba6a24f11ae060ec557aaa1917","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43557268642,"sha":"831fc83424951bedb0931b77110c207e0d6bc91f","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-14T05:52:06Z","reason":null,"receiptDigest":"sha256:fe1a8039e03c5b873a19497bd233b1b2f4ab04822031d9b7775e00242906d97c","receiptImageDigest":"sha256:e304a89b252c09e0eaace087ea43068d536d4a333ffb171378c508afbf9a5702","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:74d3b997c375e0d226d8448aaa8fc2c881d14538b07f973d89fe5eb02731ac60","engineRevision":"sha256:2aafadae4f9a2c830d6152e26aa074ee897cd65a4a0a118f4f888556fe215a55","indexDigest":"sha256:d2d3539c5d13ae46c0faf5b46db1426ecb3539e0467fe6e5c6b05b24c40ae780","installerRevision":"sha256:ee0ccd0b4dc0e26818b2e21eb17cd6ddac0f7ec0ffbfb507441adc824c752d3a","liveOverlayBaseDigest":"sha256:e304a89b252c09e0eaace087ea43068d536d4a333ffb171378c508afbf9a5702","liveOverlayDigest":"sha256:dded6b62d0678935cc6d14f10290d681d8a525b1818cbc5ffe19cb538ca3cd13","platformManifestDigest":"sha256:e304a89b252c09e0eaace087ea43068d536d4a333ffb171378c508afbf9a5702"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce","hardwareScope":"generic","platform":"linux/amd64","variant":"grouper"},"targetKey":"grouper:xfce:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1854930564,"desktop":"xfce","digest":"sha256:8b92cd3b1409270eed781101d6a821d1c6c0f13a59d6ad321b8b338885cb9405","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/grouper:xfce","repository":"ghcr.io/tuna-os/grouper","tag":"xfce"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:e20f508a118ff3bea7fdd6939cb7dd8b06adcd5f87a4c8a0a262f4cf17790f4b","engineRevision":null,"indexDigest":"sha256:65c4ca2499c98a4eef6934603ec657ea1531a1d415516b1ba1cfa21ec79ad19c","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:8b92cd3b1409270eed781101d6a821d1c6c0f13a59d6ad321b8b338885cb9405"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"xfce","hardwareScope":"generic","platform":"linux/arm64","variant":"grouper"},"targetKey":"grouper:xfce:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2960985594,"desktop":"","digest":"sha256:4cef85c25b1ef49661ac44a5c8a8efeb7345be1322b73d0e3ad699d7ab481e3a","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"emerge","repoFamily":"gentoo"},"publication":{"ref":"ghcr.io/tuna-os/guppy:base","repository":"ghcr.io/tuna-os/guppy","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:3737792f4f78b9f37b7f0b5a20fa073c6577d1388e042762cc4ca4ad5220ffb4","engineRevision":null,"indexDigest":"sha256:d254ec0df627ad60be1b88a737e45ffeb649b075fbcd4c07ea77d2a41103317a","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:4cef85c25b1ef49661ac44a5c8a8efeb7345be1322b73d0e3ad699d7ab481e3a"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base","hardwareScope":"generic","platform":"linux/amd64","variant":"guppy"},"targetKey":"guppy:base:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3397974417,"desktop":"gnome","digest":"sha256:f9878e87b64acbbd9cb8cf6e2446691143e1c363806bc853e56e46412834abfc","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"emerge","repoFamily":"gentoo"},"publication":{"ref":"ghcr.io/tuna-os/guppy:gnome","repository":"ghcr.io/tuna-os/guppy","tag":"gnome"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:8b450ed3f9053c211cf27cb1ee6fee275919382587db003f197add2cf63fb817","engineRevision":null,"indexDigest":"sha256:4a96b31e5bb0e43b5f06dde8e63b6436dce6f02560f709f6c0b13dc48380680d","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:f9878e87b64acbbd9cb8cf6e2446691143e1c363806bc853e56e46412834abfc"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome","hardwareScope":"generic","platform":"linux/amd64","variant":"guppy"},"targetKey":"guppy:gnome:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3894475684,"desktop":"kde","digest":"sha256:6b93367926419519b21056ca6c5a068eddb428e5ea6063f54e05cf6f5eb6a038","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"emerge","repoFamily":"gentoo"},"publication":{"ref":"ghcr.io/tuna-os/guppy:kde","repository":"ghcr.io/tuna-os/guppy","tag":"kde"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:d24d45ebac4cfacadf50eea8dac343b63a3ca8580f2bddedba74b559c3ee2ecf","engineRevision":null,"indexDigest":"sha256:7dd66dadf26cc7c30c89f7c5efa08ef8976541c4548a4f868c5a6f767455bfb1","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:6b93367926419519b21056ca6c5a068eddb428e5ea6063f54e05cf6f5eb6a038"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde","hardwareScope":"generic","platform":"linux/amd64","variant":"guppy"},"targetKey":"guppy:kde:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3485621410,"desktop":"tuna","digest":"sha256:98590fb3384fb48d19365bc6cdd91e4e43441ec5af929128ffab01b0d69446a6","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"emerge","repoFamily":"gentoo"},"publication":{"ref":"ghcr.io/tuna-os/guppy:tuna","repository":"ghcr.io/tuna-os/guppy","tag":"tuna"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:58fff36ca6629f9a6105f51a0c99ec2cbbc1c52fc3c80797c1e4f6d8e23c20ad","engineRevision":null,"indexDigest":"sha256:502497b84e739235992ca2cd53bb6a57ea2ecc13287c12bc0ba342c410d5f555","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:98590fb3384fb48d19365bc6cdd91e4e43441ec5af929128ffab01b0d69446a6"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"tuna","hardwareScope":"generic","platform":"linux/amd64","variant":"guppy"},"targetKey":"guppy:tuna:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3046774477,"desktop":"xfce","digest":"sha256:f752f7a6d3fe0896e502b9969abde9cc88fa86a6c864fd06375a617e3fd9d734","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"emerge","repoFamily":"gentoo"},"publication":{"ref":"ghcr.io/tuna-os/guppy:xfce","repository":"ghcr.io/tuna-os/guppy","tag":"xfce"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:a633771500554813092348dd79cdae2c9c7006ad4e29f2c33d8ea68a8898fb27","engineRevision":null,"indexDigest":"sha256:e532f1663990f2ca2f2ed42b354bf9298f3b203b863fca7f74f9670122e62fae","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:f752f7a6d3fe0896e502b9969abde9cc88fa86a6c864fd06375a617e3fd9d734"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce","hardwareScope":"generic","platform":"linux/amd64","variant":"guppy"},"targetKey":"guppy:xfce:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":884517630,"desktop":"","digest":"sha256:c7b6da3cde27c72c8c10eeec73013f118d34c7a65a84137c2a97637bd21338ad","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/hummingbird:base","repository":"ghcr.io/tuna-os/hummingbird","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:82a695f11b704964f400c10bbc7027915ebfe3d92102274ca918e34f5ca5d03f","engineRevision":null,"indexDigest":"sha256:20f9dcef6657af91fd1c36d42843f949fc7295e73e5f5057796ac8350ef1ffcf","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:c7b6da3cde27c72c8c10eeec73013f118d34c7a65a84137c2a97637bd21338ad"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base","hardwareScope":"generic","platform":"linux/amd64","variant":"hummingbird"},"targetKey":"hummingbird:base:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2045543778,"desktop":"cosmic","digest":"sha256:e9f4aa72eecf924932903bd9bf93beb8ca488634892e2807f429a3cafa8dd358","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/hummingbird:cosmic","repository":"ghcr.io/tuna-os/hummingbird","tag":"cosmic"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:c9a997b1545ce3beb1e5e25cfc2b7b3e8301a4aa611f044764f32b069725e680","engineRevision":null,"indexDigest":"sha256:6a06f06c92e99c75aa84c23626c2fb1fedf6cdd972f4cc764fdcf0d5ef98c370","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:e9f4aa72eecf924932903bd9bf93beb8ca488634892e2807f429a3cafa8dd358"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"cosmic","hardwareScope":"generic","platform":"linux/amd64","variant":"hummingbird"},"targetKey":"hummingbird:cosmic:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1846347011,"desktop":"gnome","digest":"sha256:e65a4a2469cbab0bfef43a4d16e58fd8f1ef5d1b9996f7501a7b15e3444130c1","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/hummingbird:gnome","repository":"ghcr.io/tuna-os/hummingbird","tag":"gnome"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:f73a9228347ef15afd8a64430d17263ce0b4397d2960d6a5b53e98d85ef6be00","engineRevision":null,"indexDigest":"sha256:db8fa8767be0b65c1c56e5db93ca8ec8dbda5e1f219fd953fd373749cda0fcab","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:e65a4a2469cbab0bfef43a4d16e58fd8f1ef5d1b9996f7501a7b15e3444130c1"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome","hardwareScope":"generic","platform":"linux/amd64","variant":"hummingbird"},"targetKey":"hummingbird:gnome:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1935200656,"desktop":"tuna","digest":"sha256:a6f9fd77f2874f66ef3edcd80c9d438c6cb5743b1997b19ac2836eeae9dcc831","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/hummingbird:tuna","repository":"ghcr.io/tuna-os/hummingbird","tag":"tuna"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:c7a5195303ac8e15385165822f133f51a0fd3d5801fdd8e1eadd70c31269c422","engineRevision":null,"indexDigest":"sha256:88d415c61c310ea7b8c775b586539e828f0fc18a21846035d90e883804a8f9aa","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:a6f9fd77f2874f66ef3edcd80c9d438c6cb5743b1997b19ac2836eeae9dcc831"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"tuna","hardwareScope":"generic","platform":"linux/amd64","variant":"hummingbird"},"targetKey":"hummingbird:tuna:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1689234516,"desktop":"","digest":"sha256:652a938a88ac91f05f3a90d5005f58ec1d2962af605207b7566353985823cb94","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"pacman","repoFamily":"arch"},"publication":{"ref":"ghcr.io/tuna-os/marlin:base","repository":"ghcr.io/tuna-os/marlin","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:163b079f6ee11d7c290f0bd8891e640792d47df0bcf547e6ff3e1691c42b83f4","engineRevision":null,"indexDigest":"sha256:2e1314123f9a1bd62ee9683a7334d1d87b77e8fbe7fba972010c5ac63d7831fd","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:652a938a88ac91f05f3a90d5005f58ec1d2962af605207b7566353985823cb94"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base","hardwareScope":"generic","platform":"linux/amd64","variant":"marlin"},"targetKey":"marlin:base:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1537047534,"desktop":"","digest":"sha256:fe6966864443d260637fd32c5ef5b3c6d6042eba5498a9250a486f66e0581dd0","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"pacman","repoFamily":"arch"},"publication":{"ref":"ghcr.io/tuna-os/marlin:base","repository":"ghcr.io/tuna-os/marlin","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:e29b60bede7ee097f956818fa8c1e6b23f7d07608ed5a080294a2c9da6b87123","engineRevision":null,"indexDigest":"sha256:2e1314123f9a1bd62ee9683a7334d1d87b77e8fbe7fba972010c5ac63d7831fd","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:fe6966864443d260637fd32c5ef5b3c6d6042eba5498a9250a486f66e0581dd0"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"base","hardwareScope":"generic","platform":"linux/arm64","variant":"marlin"},"targetKey":"marlin:base:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3329954040,"desktop":"cosmic","digest":"sha256:aeb7fe07b2ff14e5fa8702854026b1c771d482742323b24fe222738be0eff34a","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"pacman","repoFamily":"arch"},"publication":{"ref":"ghcr.io/tuna-os/marlin:cosmic-cachyos","repository":"ghcr.io/tuna-os/marlin","tag":"cosmic-cachyos"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:95d51b499ba008b4f605928030998a484ee7bb15f9115705a7766b31ffd97bff","engineRevision":null,"indexDigest":"sha256:951b647bf9ab53806836091169bfbe90f3e3cc6e1cec1d1ee2d2cc437c93cbc9","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:aeb7fe07b2ff14e5fa8702854026b1c771d482742323b24fe222738be0eff34a"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"cosmic-cachyos","hardwareScope":"generic","platform":"linux/amd64","variant":"marlin"},"targetKey":"marlin:cosmic-cachyos:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3843696637,"desktop":"cosmic","digest":"sha256:bd747c8e518935f45f945959f7e3468696fc3c6c88e31a6bc138f436a5664e88","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"pacman","repoFamily":"arch"},"publication":{"ref":"ghcr.io/tuna-os/marlin:cosmic-nvidia","repository":"ghcr.io/tuna-os/marlin","tag":"cosmic-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"inherited-live-overlay-stale","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:fc7598dcf5f42f7f5d48513377189d46b03f680d6bc504edac4233a71bef6253","engineRevision":null,"indexDigest":"sha256:a605d4ee59f880acd2ea9c7910a990a8534b8b54fd7d3446d8e22c4a12e6ee11","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:bd747c8e518935f45f945959f7e3468696fc3c6c88e31a6bc138f436a5664e88"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"cosmic-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"marlin"},"targetKey":"marlin:cosmic-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2594387878,"desktop":"cosmic","digest":"sha256:3ccbb72e63212ffd2b045ef01f5a91170c17375178b89f83470cbb09b8a55a9f","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"pacman","repoFamily":"arch"},"publication":{"ref":"ghcr.io/tuna-os/marlin:cosmic","repository":"ghcr.io/tuna-os/marlin","tag":"cosmic"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:4728da446e8679e89ae8a01b6d80877c44327e448a45058c4e86f8891bc825a3","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43654380939,"sha":"ae345a0a74724a88d7378fdfc93df599744d715b","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-15T01:35:40Z","reason":null,"receiptDigest":"sha256:5fc21622debdc9b82033ff67ad0f59018629760365246602b977b30ed63aaed3","receiptImageDigest":"sha256:44cd3761f44c234edee43028c5cfe9ad97f11985e460941e075663c77bf44c25","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:3e5a7fff45fe6ba2cc4a1b9c18569107ded43b792d241a25dd7a660fda6ee055","engineRevision":"sha256:53f9d21b2cbc2d87cfb012ce613f6e9b7e94374c80ca20ead678d2ecadedc550","indexDigest":"sha256:070db8cdd86926ae5866acce6604437ce6b2e3ad16fa4facc245dd95193f1cfc","installerRevision":"sha256:4170e55bcf2ae01ec21ffd2c17a52228e4ffc779f6a4802a498fb3c78a06aa99","liveOverlayBaseDigest":"sha256:44cd3761f44c234edee43028c5cfe9ad97f11985e460941e075663c77bf44c25","liveOverlayDigest":"sha256:df3c19e40ab4da865d03c79dc87d7aa4c6623b4f7201ed908a9f3e39d065c65f","platformManifestDigest":"sha256:44cd3761f44c234edee43028c5cfe9ad97f11985e460941e075663c77bf44c25"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"cosmic","hardwareScope":"generic","platform":"linux/amd64","variant":"marlin"},"targetKey":"marlin:cosmic:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3346495192,"desktop":"gnome","digest":"sha256:d31621cedc87dbc932eda5b7c03b8fe29d7dcafc442dbc1fe2fab0cf9d436061","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"pacman","repoFamily":"arch"},"publication":{"ref":"ghcr.io/tuna-os/marlin:gnome-cachyos","repository":"ghcr.io/tuna-os/marlin","tag":"gnome-cachyos"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:995e95b8c68303598a1ba72a7726dadc000305b93311cc0b237a088b1207c578","engineRevision":null,"indexDigest":"sha256:68f569d32e7d0eb12b666a56e57ec2f06662883a815b18d6c24ee1b3000754e5","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:d31621cedc87dbc932eda5b7c03b8fe29d7dcafc442dbc1fe2fab0cf9d436061"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome-cachyos","hardwareScope":"generic","platform":"linux/amd64","variant":"marlin"},"targetKey":"marlin:gnome-cachyos:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3860824384,"desktop":"gnome","digest":"sha256:7c6eaccd9bb841dad1f821b37e6d8ea7dddb6cd643bd8c8633a03dfbbc0c47ba","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"pacman","repoFamily":"arch"},"publication":{"ref":"ghcr.io/tuna-os/marlin:gnome-nvidia","repository":"ghcr.io/tuna-os/marlin","tag":"gnome-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"inherited-live-overlay-stale","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:65e8b2abcee358efb90d720c8392f71d7d9bf0c3281af3d8f65b248c02ddc2f0","engineRevision":null,"indexDigest":"sha256:ca275b58f5e3a9a52a0dffca4c875849cf8fac0edd31dd8ba2c31ac187337e80","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:7c6eaccd9bb841dad1f821b37e6d8ea7dddb6cd643bd8c8633a03dfbbc0c47ba"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"marlin"},"targetKey":"marlin:gnome-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2590307458,"desktop":"gnome","digest":"sha256:925a1fda44d4e2e35699b0f979d9a9c7b590ede4ebd39f22c923c76c31f35553","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"pacman","repoFamily":"arch"},"publication":{"ref":"ghcr.io/tuna-os/marlin:gnome","repository":"ghcr.io/tuna-os/marlin","tag":"gnome"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:d25cd3b19f1a07a325e531a9aa6a76c8154f848028f305e6234aa5ad3ccd85a9","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":42193686727,"sha":"e4ea9748a0f9bea4d800465f51fec9e72c96b42c","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-06T10:52:25Z","reason":null,"receiptDigest":"sha256:b498c186bd64b6de251b70dddb329ad90021f53d85d795009cb68f6667085dd8","receiptImageDigest":"sha256:b71d6ab6e652624676803bfc2f04b985a88c48aa138be84eef42fe5a222d83eb","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:9e1990c1a2fc2615bce8eba94ebe29bbf949278310626b7e77364b553faa7080","engineRevision":"sha256:ca5a07efa6b4dbb145d15c32a777de34c3d9a984f83f6fe8e236ffe5a9038aad","indexDigest":"sha256:244496340ec984f13ce038ca195ad724f5505cfb7cc415af80776ea8def5d0d1","installerRevision":"sha256:ff28c254d0f0c3fc303cdcd2d7cae1632a55e6f92f1f887c4c6f00559d82417b","liveOverlayBaseDigest":"sha256:b71d6ab6e652624676803bfc2f04b985a88c48aa138be84eef42fe5a222d83eb","liveOverlayDigest":"sha256:8317c1621a3a569553317f157a742cb19973e17cd4eb861168eba4e1a401ae61","platformManifestDigest":"sha256:b71d6ab6e652624676803bfc2f04b985a88c48aa138be84eef42fe5a222d83eb"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome","hardwareScope":"generic","platform":"linux/amd64","variant":"marlin"},"targetKey":"marlin:gnome:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2528792166,"desktop":"gnome","digest":"sha256:ff23747e1f08e71058223b07492dd5979d62a33f90b9dd9d36de90e6a35ec0a0","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"pacman","repoFamily":"arch"},"publication":{"ref":"ghcr.io/tuna-os/marlin:gnome","repository":"ghcr.io/tuna-os/marlin","tag":"gnome"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:f0a12a64f099590d49f414a3ff0d2f7604f47545344a8b2ed835e7d44cc7d158","engineRevision":null,"indexDigest":"sha256:cb8859f32384850c85226bcb97f5ff8a9dcfeb0f57f823088e2546754e92a27a","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:ff23747e1f08e71058223b07492dd5979d62a33f90b9dd9d36de90e6a35ec0a0"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"gnome","hardwareScope":"generic","platform":"linux/arm64","variant":"marlin"},"targetKey":"marlin:gnome:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3313368374,"desktop":"kde","digest":"sha256:67f1628e932cfa16164d5430192f81a97c84c8c5c26c31b581d5ee4e3482c83e","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"pacman","repoFamily":"arch"},"publication":{"ref":"ghcr.io/tuna-os/marlin:kde-cachyos","repository":"ghcr.io/tuna-os/marlin","tag":"kde-cachyos"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:78fb8b88461864ea15f6e5d0c18bdc6ee1d89e669788e13af27865946bac4bef","engineRevision":null,"indexDigest":"sha256:ab4cb020e83b93f2b76a84eaee605de8a01e8432cad6b559ebf3582e2d936af5","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:67f1628e932cfa16164d5430192f81a97c84c8c5c26c31b581d5ee4e3482c83e"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde-cachyos","hardwareScope":"generic","platform":"linux/amd64","variant":"marlin"},"targetKey":"marlin:kde-cachyos:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3823504047,"desktop":"kde","digest":"sha256:7c6aca2caa6de424b33dd39243861a0849d114f59b20e54cd229d3d433281b2b","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"pacman","repoFamily":"arch"},"publication":{"ref":"ghcr.io/tuna-os/marlin:kde-nvidia","repository":"ghcr.io/tuna-os/marlin","tag":"kde-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"inherited-live-overlay-stale","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:17696bcd1271c7ad7e0ceb7dbf2330360dfa0aeadd23f857159e049446f3c8d6","engineRevision":null,"indexDigest":"sha256:05112490da08977a89250eba77ff43c10a604fbc0d11d39c7db66e9006bcf425","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:7c6aca2caa6de424b33dd39243861a0849d114f59b20e54cd229d3d433281b2b"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"marlin"},"targetKey":"marlin:kde-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2545945658,"desktop":"kde","digest":"sha256:652a990f64eeaa4f5e0ab5ae06a3a77133ecc8ea903d1f2774ab53ede51dc145","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"pacman","repoFamily":"arch"},"publication":{"ref":"ghcr.io/tuna-os/marlin:kde","repository":"ghcr.io/tuna-os/marlin","tag":"kde"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:1a3da76fd9b2c792ac73c96fdf2ff33f076736f7a039b3fa9a673ed4931f9f6c","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43802703619,"sha":"79f5979d951f65ebc6a95dc27b0db8320834bbf3","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-16T06:10:04Z","reason":null,"receiptDigest":"sha256:09d2041d9c546a524828316280459548fa17addf14546cd8d1a7f3eb40d65b04","receiptImageDigest":"sha256:f7b72883eab4c4644d73b51c7dbaa9644efa66bf9ef28169f68928e9d06199e9","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:20d4a69f0f4081728b42e8e6f8d6d5f4a78c03b59acd1ecde582b249495ad76b","engineRevision":"sha256:53f9d21b2cbc2d87cfb012ce613f6e9b7e94374c80ca20ead678d2ecadedc550","indexDigest":"sha256:2077b434805afbaae5cc0cb170c476d7287e09c47c51f5403ce7fda72b7d921e","installerRevision":"sha256:4c76e9ca635c52693ee432fffb17573fe05dd5bf7f136761c2749b6a57788a16","liveOverlayBaseDigest":"sha256:f7b72883eab4c4644d73b51c7dbaa9644efa66bf9ef28169f68928e9d06199e9","liveOverlayDigest":"sha256:a09b058122aeec06172454adf9762972e1747d9332dbfb27ef244f7a175928ee","platformManifestDigest":"sha256:f7b72883eab4c4644d73b51c7dbaa9644efa66bf9ef28169f68928e9d06199e9"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde","hardwareScope":"generic","platform":"linux/amd64","variant":"marlin"},"targetKey":"marlin:kde:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2813537564,"desktop":"niri","digest":"sha256:a54111578cc21747e9a9cafa551dbcc650b4dc94d5ff7385be09aaa9392b2209","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"pacman","repoFamily":"arch"},"publication":{"ref":"ghcr.io/tuna-os/marlin:niri-cachyos","repository":"ghcr.io/tuna-os/marlin","tag":"niri-cachyos"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:d37b9154baf4070aa0b83c55503e72edbdb9e09159c0df016e87aaaa8bab7f8e","engineRevision":null,"indexDigest":"sha256:83af640ba4bba7ae0bcf8bee09ce300f422984ad20a5de3d62faa8812eb810e6","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:a54111578cc21747e9a9cafa551dbcc650b4dc94d5ff7385be09aaa9392b2209"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"niri-cachyos","hardwareScope":"generic","platform":"linux/amd64","variant":"marlin"},"targetKey":"marlin:niri-cachyos:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3326704881,"desktop":"niri","digest":"sha256:1f5d7b3fde3e1d3a9a1aa1bba002933d3cf99055bc620a8f1c5cb20dec41bb0e","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"pacman","repoFamily":"arch"},"publication":{"ref":"ghcr.io/tuna-os/marlin:niri-nvidia","repository":"ghcr.io/tuna-os/marlin","tag":"niri-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"inherited-live-overlay-stale","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:f31dd19123dd7dca009d0ddc416bd646725b03c42eadef7019adcf4391b84104","engineRevision":null,"indexDigest":"sha256:51b52a49beeb0ce7aacc25816bb51f0c1a39583c8ccfada320e44c9fc655f5a0","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:1f5d7b3fde3e1d3a9a1aa1bba002933d3cf99055bc620a8f1c5cb20dec41bb0e"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"niri-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"marlin"},"targetKey":"marlin:niri-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2081460685,"desktop":"niri","digest":"sha256:198c5cf6e805ed2509f728c9ba628b1654f96d1c7766c18a6958156d4501069f","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"pacman","repoFamily":"arch"},"publication":{"ref":"ghcr.io/tuna-os/marlin:niri","repository":"ghcr.io/tuna-os/marlin","tag":"niri"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:9debc653ba97368d9395b912d44df977a15d647192bfb6f57d9e4f31e7cd194f","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":44587507502,"sha":"c95c720eadb2df56753c2281a6cd002be4b133e4","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-19T20:27:52Z","reason":null,"receiptDigest":"sha256:e75dee133728be9fb1828156177749b822f60f8bcc70fc3ddf96b0ead9f58104","receiptImageDigest":"sha256:e8156e79b7d276286f7ee79d52a552981c86a6b3a92a160a158b385041e449a7","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:35541b3ec08ea0116c14f9e1fa2f8c5894dc7f1c312916694d1a13262ce59540","engineRevision":"sha256:b7373922a826a803b410da2a7f8a6aaaa4a928cc09ebca363bef70074c590d1a","indexDigest":"sha256:75b1aa364add48686132276cf5e93b5b21f444a8c41cafd9b167a28fae3b2241","installerRevision":"sha256:2c2ead817afe45a81dab766fb8f2cd7b6aca1175ab1f195fc7bbfc5696490a05","liveOverlayBaseDigest":"sha256:e8156e79b7d276286f7ee79d52a552981c86a6b3a92a160a158b385041e449a7","liveOverlayDigest":"sha256:7f516c51c761891ee5d96ecabdf3cea298f56fd70a25c993bf65ea161db2a843","platformManifestDigest":"sha256:e8156e79b7d276286f7ee79d52a552981c86a6b3a92a160a158b385041e449a7"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"niri","hardwareScope":"generic","platform":"linux/amd64","variant":"marlin"},"targetKey":"marlin:niri:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2342427887,"desktop":"pantheon","digest":"sha256:4c86f4f784154bdfeed84f275c8e482b16ed6812cb5e91e8fd761c18b6af287c","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"pacman","repoFamily":"arch"},"publication":{"ref":"ghcr.io/tuna-os/marlin:pantheon","repository":"ghcr.io/tuna-os/marlin","tag":"pantheon"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:76d19ec26170335e253d62b01a064635f9f5effdc0aeca344b6ad23e1aae20e0","engineRevision":null,"indexDigest":"sha256:b5ab5ffe0eb7b541f110b4f266eae2a6825f3611c6b89a702d27a56e2917fae8","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:4c86f4f784154bdfeed84f275c8e482b16ed6812cb5e91e8fd761c18b6af287c"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"pantheon","hardwareScope":"generic","platform":"linux/amd64","variant":"marlin"},"targetKey":"marlin:pantheon:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2912077064,"desktop":"tuna","digest":"sha256:8cdfaf3cf7a9983be667527f3cd6558dcc3d3e61aaa4cb76e92ff34faee77f34","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"pacman","repoFamily":"arch"},"publication":{"ref":"ghcr.io/tuna-os/marlin:tuna","repository":"ghcr.io/tuna-os/marlin","tag":"tuna"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:a261a043a944bc6c3b6bc132dccd22ab4f439edd4d9415b42e776629996c8fff","engineRevision":null,"indexDigest":"sha256:81cc1e79b633eec85dbb45757b18c54116748461d92c470c680873212f39a3cc","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:8cdfaf3cf7a9983be667527f3cd6558dcc3d3e61aaa4cb76e92ff34faee77f34"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"tuna","hardwareScope":"generic","platform":"linux/amd64","variant":"marlin"},"targetKey":"marlin:tuna:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2642022163,"desktop":"xfce","digest":"sha256:033b240578cd0adecef86e47c1a3e0cb29a4e300264bf50f9c6c1d6df80a9240","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"pacman","repoFamily":"arch"},"publication":{"ref":"ghcr.io/tuna-os/marlin:xfce-cachyos","repository":"ghcr.io/tuna-os/marlin","tag":"xfce-cachyos"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:5e42d451ab599cf5c88e1cbf2bf26d249629c0cbf90044117c60cf281e204861","engineRevision":null,"indexDigest":"sha256:300bcf08cb82836973727de34fd900fa4da6c3d1f5d9b478f32613d72c62a95a","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:033b240578cd0adecef86e47c1a3e0cb29a4e300264bf50f9c6c1d6df80a9240"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce-cachyos","hardwareScope":"generic","platform":"linux/amd64","variant":"marlin"},"targetKey":"marlin:xfce-cachyos:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3155412729,"desktop":"xfce","digest":"sha256:a6a625ed622b51144c16c72d0a93c0bdcdbc5f9196cd9e60f9cda106b66aabc6","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"pacman","repoFamily":"arch"},"publication":{"ref":"ghcr.io/tuna-os/marlin:xfce-nvidia","repository":"ghcr.io/tuna-os/marlin","tag":"xfce-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"inherited-live-overlay-stale","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:d63f521ac629de41de0115a4639a5e6fed6350eb215ee938d8342992c24bcb6c","engineRevision":null,"indexDigest":"sha256:140713a09e6c779ef655589536d8cdd95199d9345ed25daa24591042ac801c33","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:a6a625ed622b51144c16c72d0a93c0bdcdbc5f9196cd9e60f9cda106b66aabc6"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"marlin"},"targetKey":"marlin:xfce-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1905586288,"desktop":"xfce","digest":"sha256:28e4e4313f23a962f1678699296d2de0a30680a30ded5a809a23fddff0ce7d8e","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"pacman","repoFamily":"arch"},"publication":{"ref":"ghcr.io/tuna-os/marlin:xfce","repository":"ghcr.io/tuna-os/marlin","tag":"xfce"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:cac2b2b5c6adaf68d15f2c800764ddd0b3ce08781ebffff129d5fc1ad5bdd89a","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43782928046,"sha":"b4b771786b6f009a82ccff7f421d8575ff09038d","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-16T02:48:46Z","reason":null,"receiptDigest":"sha256:32c353b0e77f389e601e09602015d310834afc58a49dca94f168b85d58cd3d9d","receiptImageDigest":"sha256:15121a4a975e48eeca8ffdd746e6785094ae818b6b2d9541c818dffe3b40f404","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:08cfc29fa70e8d25aebc8a21de7cecb4f49ab934db9b8d0d2a5c865d272e4b72","engineRevision":"sha256:53f9d21b2cbc2d87cfb012ce613f6e9b7e94374c80ca20ead678d2ecadedc550","indexDigest":"sha256:e2159afc578488f992f5fdc1db8f7717d943f4b28c1ee0e47284bb4ad98dae45","installerRevision":"sha256:1333f2fb7c44f20be82cee46cbc23b0eebc19a8be7e3f31f7e8739036ff772a3","liveOverlayBaseDigest":"sha256:15121a4a975e48eeca8ffdd746e6785094ae818b6b2d9541c818dffe3b40f404","liveOverlayDigest":"sha256:6bbb42ad6c761ff742647c6dd73d07c321c87efcb5fdcac9691ac8679d0a5140","platformManifestDigest":"sha256:15121a4a975e48eeca8ffdd746e6785094ae818b6b2d9541c818dffe3b40f404"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce","hardwareScope":"generic","platform":"linux/amd64","variant":"marlin"},"targetKey":"marlin:xfce:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1706884480,"desktop":"","digest":"sha256:eb5a42c61359c373c38663dee4866f70807c1690f34f924cc9f587dd68430a89","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"zypper","repoFamily":"opensuse"},"publication":{"ref":"ghcr.io/tuna-os/sailfin:base","repository":"ghcr.io/tuna-os/sailfin","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:152d74672ea2f13319ce749fd0e0635388b689fc9c9c01805f27efc2a49e1196","engineRevision":null,"indexDigest":"sha256:6f950bbdf9ef9f538953d33d2e3adddf2aa3b900afee5c3e97d13d44c0323151","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:eb5a42c61359c373c38663dee4866f70807c1690f34f924cc9f587dd68430a89"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base","hardwareScope":"generic","platform":"linux/amd64","variant":"sailfin"},"targetKey":"sailfin:base:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1731748812,"desktop":"","digest":"sha256:edcc8ea10a753813f31abd1bbb9740bdfb51aaaaf3b39a5be6a7770ce9997748","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"zypper","repoFamily":"opensuse"},"publication":{"ref":"ghcr.io/tuna-os/sailfin:base","repository":"ghcr.io/tuna-os/sailfin","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:817519f85258de7a493246bf2971632279104086ae51a3e8263585324692b34a","engineRevision":null,"indexDigest":"sha256:6f950bbdf9ef9f538953d33d2e3adddf2aa3b900afee5c3e97d13d44c0323151","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:edcc8ea10a753813f31abd1bbb9740bdfb51aaaaf3b39a5be6a7770ce9997748"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"base","hardwareScope":"generic","platform":"linux/arm64","variant":"sailfin"},"targetKey":"sailfin:base:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2087706215,"desktop":"cosmic","digest":"sha256:9be4e4cbe810457e0e4a58eb0a30f33eb384166d1dcd47513f368113cb8bf70c","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"zypper","repoFamily":"opensuse"},"publication":{"ref":"ghcr.io/tuna-os/sailfin:cosmic","repository":"ghcr.io/tuna-os/sailfin","tag":"cosmic"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:0836bae7eff93cf7d1bfb1101e003c4f975f3984afc02b20b89b3c3e8bc69dae","engineRevision":null,"indexDigest":"sha256:5ecde16af3b7ad123bf0cfd6b93a196986c53d8481697a93b9f238a86e8d7a72","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:9be4e4cbe810457e0e4a58eb0a30f33eb384166d1dcd47513f368113cb8bf70c"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"cosmic","hardwareScope":"generic","platform":"linux/amd64","variant":"sailfin"},"targetKey":"sailfin:cosmic:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2085083837,"desktop":"cosmic","digest":"sha256:8d9d10d9ff458c43541286c2d192df4c5477c11ee1caa00cd15f5b88396c4f7f","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"zypper","repoFamily":"opensuse"},"publication":{"ref":"ghcr.io/tuna-os/sailfin:cosmic","repository":"ghcr.io/tuna-os/sailfin","tag":"cosmic"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:615323d95e3bc7c815e01510657d2b80b8e40ca3d2d06236b711cb8778aa458b","engineRevision":null,"indexDigest":"sha256:5ecde16af3b7ad123bf0cfd6b93a196986c53d8481697a93b9f238a86e8d7a72","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:8d9d10d9ff458c43541286c2d192df4c5477c11ee1caa00cd15f5b88396c4f7f"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"cosmic","hardwareScope":"generic","platform":"linux/arm64","variant":"sailfin"},"targetKey":"sailfin:cosmic:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2131696626,"desktop":"gnome","digest":"sha256:d21e294a5444eb9151fa11460554080177d7fe4120a2a3ec29e6d1059d3870e8","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"zypper","repoFamily":"opensuse"},"publication":{"ref":"ghcr.io/tuna-os/sailfin:gnome","repository":"ghcr.io/tuna-os/sailfin","tag":"gnome"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:6a80a046ca5cceede2bf284c5b75f55b1725b9d4ec2847cbba4ffb8566b2ce1b","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43156118769,"sha":"d29b5e92b1b5340de08079bf223e3cd18a93ba11","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-12T06:15:55Z","reason":null,"receiptDigest":"sha256:30b0bfaade815d07faee41f0c9d8737ff908e344e49280782f1ced05e63e88de","receiptImageDigest":"sha256:c847dcdc74d0521adec00c2fac7020fdcc4b6ea27e9c239df6cccf859be2c014","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:15b2a2e874dcd12697a4bf803c73bb0517300be4491736b988051d0cf9730913","engineRevision":"sha256:0d7d21ccf19fb0b6f8578f34bcc085578ee698ea2db6f075e255ea992599d26a","indexDigest":"sha256:3c2556edc8e56a5de29e57868d3820107e4e7efc7f4fecb4c5600dddd023b0db","installerRevision":"sha256:ff28c254d0f0c3fc303cdcd2d7cae1632a55e6f92f1f887c4c6f00559d82417b","liveOverlayBaseDigest":"sha256:c847dcdc74d0521adec00c2fac7020fdcc4b6ea27e9c239df6cccf859be2c014","liveOverlayDigest":"sha256:b8120174d410b850c045f0cfa7c88a247204e2e3ecbdbc089568d24cd5ca49c6","platformManifestDigest":"sha256:c847dcdc74d0521adec00c2fac7020fdcc4b6ea27e9c239df6cccf859be2c014"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome","hardwareScope":"generic","platform":"linux/amd64","variant":"sailfin"},"targetKey":"sailfin:gnome:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2142670809,"desktop":"gnome","digest":"sha256:596007d291c3fb2a2f1d959473dea3c2e88a95e380340dd463f14fdc68c374f8","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"zypper","repoFamily":"opensuse"},"publication":{"ref":"ghcr.io/tuna-os/sailfin:gnome","repository":"ghcr.io/tuna-os/sailfin","tag":"gnome"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:8359b71d0dc35e1970c3077be13f0dc34f82cb55fc79ddd9bac129a3d71ccdfa","engineRevision":null,"indexDigest":"sha256:a4566ce9d91393fdfe3c436c3882326e36fdc27e69a0d96235ea92d995b64f5f","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:596007d291c3fb2a2f1d959473dea3c2e88a95e380340dd463f14fdc68c374f8"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"gnome","hardwareScope":"generic","platform":"linux/arm64","variant":"sailfin"},"targetKey":"sailfin:gnome:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2541681900,"desktop":"kde","digest":"sha256:955f526efea38fed39e50780c85e89c64bfd367c1c82569fcafad2931351a696","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"zypper","repoFamily":"opensuse"},"publication":{"ref":"ghcr.io/tuna-os/sailfin:kde","repository":"ghcr.io/tuna-os/sailfin","tag":"kde"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:bf8d0093135867cfb1de2285de56d56e31e893eccba628db1b59096ffb4ef95c","engineRevision":null,"indexDigest":"sha256:3f4f923573753303f443e03d5128ae18d0c3c67930633c98ca5aa6e0bc90277a","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:955f526efea38fed39e50780c85e89c64bfd367c1c82569fcafad2931351a696"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde","hardwareScope":"generic","platform":"linux/amd64","variant":"sailfin"},"targetKey":"sailfin:kde:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2542671387,"desktop":"kde","digest":"sha256:15fcf08ec610442534b310ff0f4f61a60f5a9c197992942bf3bb3bb5f0cdf687","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"zypper","repoFamily":"opensuse"},"publication":{"ref":"ghcr.io/tuna-os/sailfin:kde","repository":"ghcr.io/tuna-os/sailfin","tag":"kde"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:ad53cd60e79c9b8238693c16fe022584cc997ac24bce235b4b88b0ac951e20ac","engineRevision":null,"indexDigest":"sha256:3f4f923573753303f443e03d5128ae18d0c3c67930633c98ca5aa6e0bc90277a","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:15fcf08ec610442534b310ff0f4f61a60f5a9c197992942bf3bb3bb5f0cdf687"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"kde","hardwareScope":"generic","platform":"linux/arm64","variant":"sailfin"},"targetKey":"sailfin:kde:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1901664400,"desktop":"niri","digest":"sha256:e415ab0d0aa48d1764b6a165d793125fa1b04dbc2f0b6fd396a18ab0103f7a2d","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"zypper","repoFamily":"opensuse"},"publication":{"ref":"ghcr.io/tuna-os/sailfin:niri","repository":"ghcr.io/tuna-os/sailfin","tag":"niri"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:68fd3ddc4a4ee7a7cc9c2a8cb835a432b0ae5a30f3033ee645b562f893428c5d","engineRevision":null,"indexDigest":"sha256:3ee9fe6c9830768a7774781af0b0c7652e79c2a2cedb5bf683b6d1c91918c6ca","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:e415ab0d0aa48d1764b6a165d793125fa1b04dbc2f0b6fd396a18ab0103f7a2d"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"niri","hardwareScope":"generic","platform":"linux/amd64","variant":"sailfin"},"targetKey":"sailfin:niri:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1921093446,"desktop":"niri","digest":"sha256:c50beaef5ab785812e6696dd267d87b0ac0f2958cba610a6e3a5849ce78ac9a1","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"zypper","repoFamily":"opensuse"},"publication":{"ref":"ghcr.io/tuna-os/sailfin:niri","repository":"ghcr.io/tuna-os/sailfin","tag":"niri"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:5565623b4a109e7258a0aedbe84b3709b7cd6a6e62d8c398add87a2df8d8093f","engineRevision":null,"indexDigest":"sha256:3ee9fe6c9830768a7774781af0b0c7652e79c2a2cedb5bf683b6d1c91918c6ca","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:c50beaef5ab785812e6696dd267d87b0ac0f2958cba610a6e3a5849ce78ac9a1"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"niri","hardwareScope":"generic","platform":"linux/arm64","variant":"sailfin"},"targetKey":"sailfin:niri:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2128104001,"desktop":"tuna","digest":"sha256:cf1b174b731153cc0eef7dcfc0e38b258ef9153447b0b7be504c8f25dec2bcec","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"zypper","repoFamily":"opensuse"},"publication":{"ref":"ghcr.io/tuna-os/sailfin:tuna","repository":"ghcr.io/tuna-os/sailfin","tag":"tuna"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:3814ff6f093e6c4ccbf6b6ed13798c2bb7fa8f867d8ffac7f3f835d95a7e7426","engineRevision":null,"indexDigest":"sha256:ea995580df1c0f6d58ea54b1a40342ebcc4b2b5b00dffa0361e4ed10198d96d8","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:cf1b174b731153cc0eef7dcfc0e38b258ef9153447b0b7be504c8f25dec2bcec"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"tuna","hardwareScope":"generic","platform":"linux/amd64","variant":"sailfin"},"targetKey":"sailfin:tuna:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1950857731,"desktop":"xfce","digest":"sha256:943b10e937d62fe282afa1392b017c98af1014532642755dc38b438ef5fcef87","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"zypper","repoFamily":"opensuse"},"publication":{"ref":"ghcr.io/tuna-os/sailfin:xfce","repository":"ghcr.io/tuna-os/sailfin","tag":"xfce"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:131cd9695784132078f77662da014a4cb9dce0b3721941be8374c0664a69aafd","engineRevision":null,"indexDigest":"sha256:4992b4b61f04353f7930322b54eacc8ee4614111accde9558b64b556992a0760","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:943b10e937d62fe282afa1392b017c98af1014532642755dc38b438ef5fcef87"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce","hardwareScope":"generic","platform":"linux/amd64","variant":"sailfin"},"targetKey":"sailfin:xfce:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1963160325,"desktop":"xfce","digest":"sha256:b6fb871964231de6adb9ff6619df24df97b28a4ea9869681989c663a9a03d2fb","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"zypper","repoFamily":"opensuse"},"publication":{"ref":"ghcr.io/tuna-os/sailfin:xfce","repository":"ghcr.io/tuna-os/sailfin","tag":"xfce"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:547d7eb9297e36db6be043716a645cf7299f11bfe6fbe001fe5614c9f57dd7cb","engineRevision":null,"indexDigest":"sha256:4992b4b61f04353f7930322b54eacc8ee4614111accde9558b64b556992a0760","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:b6fb871964231de6adb9ff6619df24df97b28a4ea9869681989c663a9a03d2fb"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"xfce","hardwareScope":"generic","platform":"linux/arm64","variant":"sailfin"},"targetKey":"sailfin:xfce:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1581469956,"desktop":"","digest":"sha256:8698fbdaa86cbc7244261b59dcb461acbbccaeee9ba03b06082720ccedae0ce3","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:base-hwe","repository":"ghcr.io/tuna-os/skipjack","tag":"base-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:0682f717e7e83ecdf94ca0764ad20a8ddfdaa86bdd8c51cca15fb05f44b3fc63","engineRevision":null,"indexDigest":"sha256:526c951ff484f6b2d6cca2d59ae3cadb87c062821608c6a016a8ec402b16afaf","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:8698fbdaa86cbc7244261b59dcb461acbbccaeee9ba03b06082720ccedae0ce3"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"base-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"skipjack"},"targetKey":"skipjack:base-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1481018590,"desktop":"","digest":"sha256:c802ddf37ee49f741a914b192681b89b6f6992c9761dc449ed16b06378e76a7f","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:base-hwe","repository":"ghcr.io/tuna-os/skipjack","tag":"base-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:0643df32eb0a0420fdddc77bdc1ea1813658c14f5a9a9891d6fce8f4d02ed886","engineRevision":null,"indexDigest":"sha256:526c951ff484f6b2d6cca2d59ae3cadb87c062821608c6a016a8ec402b16afaf","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:c802ddf37ee49f741a914b192681b89b6f6992c9761dc449ed16b06378e76a7f"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"base-hwe","hardwareScope":"generic","platform":"linux/arm64","variant":"skipjack"},"targetKey":"skipjack:base-hwe:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2218511742,"desktop":"","digest":"sha256:731fa31ae7e391de7ce809d862295466ebd1d542491ee8a70f147f11c7e15872","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:base-nvidia","repository":"ghcr.io/tuna-os/skipjack","tag":"base-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:65e8af30f57c9c305e7d48a156a5cacd079186aeac5f526a769f27eb8ca9f074","engineRevision":null,"indexDigest":"sha256:6e19339a1b8366c60e92a52dddea6d01555983dfc0923b8a0611d3ae91d42bb5","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:731fa31ae7e391de7ce809d862295466ebd1d542491ee8a70f147f11c7e15872"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"base-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"skipjack"},"targetKey":"skipjack:base-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1554280056,"desktop":"","digest":"sha256:d8dbab95c9362231e8d096c15a5c1920677281b6c7773182a0396f9e4b394c9a","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:base","repository":"ghcr.io/tuna-os/skipjack","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:7eae0bfc2e07465f1147ba40fc1014796c948a68d4c1f7d83b3e4bd523325047","engineRevision":null,"indexDigest":"sha256:2266e1b908aca887f7d3f2027f0075e76c53f33168f2c45252f969fda89b2e2d","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:d8dbab95c9362231e8d096c15a5c1920677281b6c7773182a0396f9e4b394c9a"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"base","hardwareScope":"generic","platform":"linux/amd64","variant":"skipjack"},"targetKey":"skipjack:base:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1449495019,"desktop":"","digest":"sha256:06caa9a2cfbfb0c0779e3c28c4d06b6a25b80aabb7bf650204573d5b462df7c5","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:base","repository":"ghcr.io/tuna-os/skipjack","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:a5bf1e177c895ece2dcfb32fc9190a77389a0855b2e25b7cd20b2344a76903cb","engineRevision":null,"indexDigest":"sha256:2266e1b908aca887f7d3f2027f0075e76c53f33168f2c45252f969fda89b2e2d","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:06caa9a2cfbfb0c0779e3c28c4d06b6a25b80aabb7bf650204573d5b462df7c5"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"base","hardwareScope":"generic","platform":"linux/arm64","variant":"skipjack"},"targetKey":"skipjack:base:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2027319431,"desktop":"cosmic","digest":"sha256:5371984cbb3736347151f9b92ba53632205e4ce072bdd1d111e61e2756c139ad","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:cosmic-hwe","repository":"ghcr.io/tuna-os/skipjack","tag":"cosmic-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:fcbacfa5de4a040cfcf3da5675fb3de6cddbfb35eb45aaee3962d520efdefed8","engineRevision":null,"indexDigest":"sha256:6706ecf886365dbc384ed9e63cfca71f1ac12c19a32ed0bffad72ad525d4f944","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:5371984cbb3736347151f9b92ba53632205e4ce072bdd1d111e61e2756c139ad"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"cosmic-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"skipjack"},"targetKey":"skipjack:cosmic-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2665152760,"desktop":"cosmic","digest":"sha256:9356248da72d4340ddac2e80b15008435d48791d2253df97555541f43f45162f","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:cosmic-nvidia","repository":"ghcr.io/tuna-os/skipjack","tag":"cosmic-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"inherited-live-overlay-stale","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:629357d9e17e1d13b490f143431845a58d1ded686b98aaabe6dc761c0f4c3289","engineRevision":null,"indexDigest":"sha256:e2d24b2ded9139ec985dfd3781ccdb996ce26bdf8a3d99df977c98b3ae72ea0d","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:9356248da72d4340ddac2e80b15008435d48791d2253df97555541f43f45162f"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"cosmic-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"skipjack"},"targetKey":"skipjack:cosmic-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2029776429,"desktop":"cosmic","digest":"sha256:851baa3af25178fe42e50e23e2a91efb6276dc15fa3b5b67fa0f6ef17fa55528","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:cosmic","repository":"ghcr.io/tuna-os/skipjack","tag":"cosmic"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:c5a158dc2034256531b893cc13cc90fdd7148bb37db0a80d2e15e968cb488e8c","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43183962314,"sha":"ae253e6c4d77a80f61b71588b192be14645fe7ae","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-12T10:16:05Z","reason":null,"receiptDigest":"sha256:094c21a5087a031cd1f9f96839d239a6aa4115964fa75c3cb4a0efdc58cacd99","receiptImageDigest":"sha256:410a93564c8eab089d00b3c109017c4ef2baa225ab1adc6c7da971a128497067","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:772eb4f3a062bee018d7f6c3d96195deeac494aecf58672eee7f45906c014814","engineRevision":"sha256:0d7d21ccf19fb0b6f8578f34bcc085578ee698ea2db6f075e255ea992599d26a","indexDigest":"sha256:4f9592f673f3fb86133e37658b7eccca6688900bc6eef7cbf55a3b346d1b545d","installerRevision":"sha256:735ea3881ba71bf42d24fdd495f6e31cc6e9c595e024e1f9565fa11fb9e4c22c","liveOverlayBaseDigest":"sha256:410a93564c8eab089d00b3c109017c4ef2baa225ab1adc6c7da971a128497067","liveOverlayDigest":"sha256:0badbeb2aa3f2ec83d0369b51504dbf3e5a550d43abc1434725d40a0a8639da3","platformManifestDigest":"sha256:410a93564c8eab089d00b3c109017c4ef2baa225ab1adc6c7da971a128497067"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"cosmic","hardwareScope":"generic","platform":"linux/amd64","variant":"skipjack"},"targetKey":"skipjack:cosmic:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2422890508,"desktop":"gnome","digest":"sha256:5fc74f9ea9ca92d70e70d06219236b5a44011bfbab9f4b2fa8301ef0e6576c4c","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:gnome-hwe","repository":"ghcr.io/tuna-os/skipjack","tag":"gnome-hwe"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:12d82aeea8f16ef2ea4bba0c733b7726193c42507c09faf0014dee2ed528bac9","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43156104464,"sha":"d29b5e92b1b5340de08079bf223e3cd18a93ba11","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-12T06:26:19Z","reason":null,"receiptDigest":"sha256:d47c04b794c9b4ea35aa56ddd10a8f2d8988a894f5948404428afe96d5e78a91","receiptImageDigest":"sha256:0b6b3e023ea9b92b99b79024db89a890e8f75e91245a0d2708037b0f6dfaa148","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:0ecfaedb02ae31049c6c891f65600de52de4a6f4e69eceeb3f4c83bae7be67be","engineRevision":"sha256:0d7d21ccf19fb0b6f8578f34bcc085578ee698ea2db6f075e255ea992599d26a","indexDigest":"sha256:5c9579b9dd4d1524b2cc741c3bfc83a6c43815fe2fccb7b9c6ee11cc3c5d2ac6","installerRevision":"sha256:ff28c254d0f0c3fc303cdcd2d7cae1632a55e6f92f1f887c4c6f00559d82417b","liveOverlayBaseDigest":"sha256:0b6b3e023ea9b92b99b79024db89a890e8f75e91245a0d2708037b0f6dfaa148","liveOverlayDigest":"sha256:90e6df75917bd45e40ebcda96fcdb4dd1915fd9e1b4ea0c4dbabdc2b5a1ad1bb","platformManifestDigest":"sha256:0b6b3e023ea9b92b99b79024db89a890e8f75e91245a0d2708037b0f6dfaa148"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"gnome-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"skipjack"},"targetKey":"skipjack:gnome-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2422892110,"desktop":"gnome","digest":"sha256:14ee199571603f8762fc00d932c46a18238d54eeb526534138cf65f31326b44f","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:gnome-hwe","repository":"ghcr.io/tuna-os/skipjack","tag":"gnome-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:c90762389500637ccc47435a21c01391a891e26738b108c305ca63e631b2c3a7","engineRevision":null,"indexDigest":"sha256:369e40977fd0fdc096eb1a79343910ba1f9cd1cc2c172a95fb8f5808ff7a5ca6","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:14ee199571603f8762fc00d932c46a18238d54eeb526534138cf65f31326b44f"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"gnome-hwe","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"skipjack"},"targetKey":"skipjack:gnome-hwe:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3060757921,"desktop":"gnome","digest":"sha256:eeaa1a1d0185670893baf448b5b80e72d3f77c2b7106f6a0faceca9d562974d9","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:gnome-nvidia","repository":"ghcr.io/tuna-os/skipjack","tag":"gnome-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"inherited-live-overlay-stale","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:2ad0580aec43b9f5a62b5cd2421004773477d792d7d9fa1b8d345a83c3f1afe0","engineRevision":null,"indexDigest":"sha256:88ce2933260d748c3cf786f0d559f4825a69577bce6e2eadddda170fd2c8f504","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:eeaa1a1d0185670893baf448b5b80e72d3f77c2b7106f6a0faceca9d562974d9"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"gnome-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"skipjack"},"targetKey":"skipjack:gnome-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2425504919,"desktop":"gnome","digest":"sha256:ed77defd729e548f8a4efb0553bf774d23d5f15b30180aa39cb5eb08991e8693","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:gnome","repository":"ghcr.io/tuna-os/skipjack","tag":"gnome"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:bb68387f392860560a0320552c5046bf3fac0d335441991c8bbf09cb45ecf0ee","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":42936641805,"sha":"bc990cb4a2598e9386945fdf8174f10675cc29a1","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-11T03:07:30Z","reason":null,"receiptDigest":"sha256:5017c5b42e6a3749919c5fdc384992876e9ed274fbdf13240454df7f9a2dab72","receiptImageDigest":"sha256:5edcb582bc2a86d932aab2b8ca3c6d27ecb88608573cda3883fcbfc15922177c","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:0ba29e87e0401d4c181a8d843f78f973ed8f210778f9ea6f9bab417a80f06f4b","engineRevision":"sha256:5f2b637d06bf2d954e71bff4f362586e880ffa183c7e841789334ccf09786d17","indexDigest":null,"installerRevision":"sha256:ff28c254d0f0c3fc303cdcd2d7cae1632a55e6f92f1f887c4c6f00559d82417b","liveOverlayBaseDigest":"sha256:5edcb582bc2a86d932aab2b8ca3c6d27ecb88608573cda3883fcbfc15922177c","liveOverlayDigest":"sha256:7c8908dbb6aa9adc291b6b7732bf338ad64ba40141d12db26b1f1a9deb581b8c","platformManifestDigest":"sha256:5edcb582bc2a86d932aab2b8ca3c6d27ecb88608573cda3883fcbfc15922177c"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"gnome","hardwareScope":"generic","platform":"linux/amd64","variant":"skipjack"},"targetKey":"skipjack:gnome:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2425504464,"desktop":"gnome","digest":"sha256:4d57ed0fe4949caa7fa9955f051801af4cc71c30fddf9fc4775be5346d80864a","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:gnome","repository":"ghcr.io/tuna-os/skipjack","tag":"gnome"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:44cbd43b974e08608324dcfefcbb967d6fddda2472c89b9047fa77ee81f9f785","engineRevision":null,"indexDigest":"sha256:59e240b1d52ea99e3d87a2c77a70b0b76e236d6f49eae32e6400fd450c4a9cc7","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:4d57ed0fe4949caa7fa9955f051801af4cc71c30fddf9fc4775be5346d80864a"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"gnome","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"skipjack"},"targetKey":"skipjack:gnome:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3112330585,"desktop":"kde","digest":"sha256:60c937f3e4216bdcfafa0f4265745da15d025884fbe4c8e05c4c72e2094e5d70","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:kde-hwe","repository":"ghcr.io/tuna-os/skipjack","tag":"kde-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:be6ee68766551b432e55b519992da70acdd88fc8d97cc4525c99d734e007380b","engineRevision":null,"indexDigest":"sha256:81664333c9371dd09d38424e1176253a5d379dc89f300a68ccfa55c89af39ad8","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:60c937f3e4216bdcfafa0f4265745da15d025884fbe4c8e05c4c72e2094e5d70"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"kde-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"skipjack"},"targetKey":"skipjack:kde-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2978057801,"desktop":"kde","digest":"sha256:b0e744ab593e731859152757e204c0ad2a0268dfa5fce9ba30d8428e5fee9458","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:kde-hwe","repository":"ghcr.io/tuna-os/skipjack","tag":"kde-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:fc329cc8ceaa2088a799998c13937d53bf2b1f6286a5ac6643aead706ba54198","engineRevision":null,"indexDigest":"sha256:81664333c9371dd09d38424e1176253a5d379dc89f300a68ccfa55c89af39ad8","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:b0e744ab593e731859152757e204c0ad2a0268dfa5fce9ba30d8428e5fee9458"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"kde-hwe","hardwareScope":"generic","platform":"linux/arm64","variant":"skipjack"},"targetKey":"skipjack:kde-hwe:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3749647893,"desktop":"kde","digest":"sha256:b367de7ee79ec530692819ad644a182bd3bfb0cfd4064a9e372b49aeecbc774a","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:kde-nvidia","repository":"ghcr.io/tuna-os/skipjack","tag":"kde-nvidia"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","inheritedFrom":"skipjack:kde:linux/amd64","isoDigest":"sha256:a8b15543bc8a3aa0b1a42a3100b4dff4e0357c7c1835724f834402a35614f72e","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43829340725,"sha":"68c1cdc59889e62ec39f914e7d6015ebc8e0b775","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-16T10:50:51Z","reason":null,"receiptDigest":"sha256:e53d066cc7b89e2581fb023033d25036d11ce076907840d6e7bcf4c57084782c","receiptImageDigest":"sha256:0b91089799a352821a912b39a23c1b6f18947f16c9585f041a64a263428a027c","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:7591fb7c45c42ce74bd6c22595041b6a6b61deb10059ca32bba6baabe1bcf724","engineRevision":"sha256:53f9d21b2cbc2d87cfb012ce613f6e9b7e94374c80ca20ead678d2ecadedc550","indexDigest":"sha256:622cea95e4202febaa945dc7671b2c7e49686fb20d2f7016b51e4e7c62903918","installerRevision":"sha256:4c76e9ca635c52693ee432fffb17573fe05dd5bf7f136761c2749b6a57788a16","liveOverlayBaseDigest":"sha256:b367de7ee79ec530692819ad644a182bd3bfb0cfd4064a9e372b49aeecbc774a","liveOverlayDigest":"sha256:45a466c8a84d7bec66c096b379661c9643d72f16815731501633e0a5b8f8218c","platformManifestDigest":"sha256:b367de7ee79ec530692819ad644a182bd3bfb0cfd4064a9e372b49aeecbc774a"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"kde-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"skipjack"},"targetKey":"skipjack:kde-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3116687162,"desktop":"kde","digest":"sha256:5286aa117efce3847a58139b21aff641e19bee00a1a1493834cb02d65004956e","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:kde","repository":"ghcr.io/tuna-os/skipjack","tag":"kde"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:a8b15543bc8a3aa0b1a42a3100b4dff4e0357c7c1835724f834402a35614f72e","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43829340725,"sha":"68c1cdc59889e62ec39f914e7d6015ebc8e0b775","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-16T10:50:51Z","reason":null,"receiptDigest":"sha256:e53d066cc7b89e2581fb023033d25036d11ce076907840d6e7bcf4c57084782c","receiptImageDigest":"sha256:0b91089799a352821a912b39a23c1b6f18947f16c9585f041a64a263428a027c","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:6d0362cb09b0fa17d5ad36c9252fcb9d3c8185f9e795fa5879a914e0bc72c3f8","engineRevision":"sha256:53f9d21b2cbc2d87cfb012ce613f6e9b7e94374c80ca20ead678d2ecadedc550","indexDigest":"sha256:93dc54f219b49b03cec457786dd6dd4f283c9a0287a0108eb1a5cf876300a8d0","installerRevision":"sha256:4c76e9ca635c52693ee432fffb17573fe05dd5bf7f136761c2749b6a57788a16","liveOverlayBaseDigest":"sha256:0b91089799a352821a912b39a23c1b6f18947f16c9585f041a64a263428a027c","liveOverlayDigest":"sha256:593d93571801a085bb6c7ed79c2a35b50fda4a47c9950268b9560bf364ced252","platformManifestDigest":"sha256:0b91089799a352821a912b39a23c1b6f18947f16c9585f041a64a263428a027c"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"kde","hardwareScope":"generic","platform":"linux/amd64","variant":"skipjack"},"targetKey":"skipjack:kde:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2981807828,"desktop":"kde","digest":"sha256:3885e5e36157c2f316487ac9795c214f4a909e44f2d6c370e2cf7dd669e931c9","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:kde","repository":"ghcr.io/tuna-os/skipjack","tag":"kde"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:161b98a933600d323ad4cb280b77821a98898060e718686c81724dee16c9322d","engineRevision":null,"indexDigest":"sha256:6c9919598aa0759b8bb53447c752c2212c56337e83146b871d5d59cabca00d97","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:3885e5e36157c2f316487ac9795c214f4a909e44f2d6c370e2cf7dd669e931c9"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"kde","hardwareScope":"generic","platform":"linux/arm64","variant":"skipjack"},"targetKey":"skipjack:kde:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1895369500,"desktop":"niri","digest":"sha256:3eb17c7d90d72e84e41ab7dbe69228086cff9061b10ce16e2d9e5d214a20efc6","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:niri-hwe","repository":"ghcr.io/tuna-os/skipjack","tag":"niri-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:317414e4bb4d8ce6455e2e60a91cea32ee1321d7d8949ebf35a722fae81b4bb9","engineRevision":null,"indexDigest":"sha256:5db0ea71d28e70557c15e5f5423af72f9fe107d0cfe37012d85cf5347aaa0e85","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:3eb17c7d90d72e84e41ab7dbe69228086cff9061b10ce16e2d9e5d214a20efc6"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"niri-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"skipjack"},"targetKey":"skipjack:niri-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1777736814,"desktop":"niri","digest":"sha256:7208436519dc80eb2193f7da8fe2694516bc032622342136a9a1551be919bebd","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:niri-hwe","repository":"ghcr.io/tuna-os/skipjack","tag":"niri-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:66dba3a82f8c245ca264deaec42f759f9a170d411f083bb5848ce15ada3a62ab","engineRevision":null,"indexDigest":"sha256:5db0ea71d28e70557c15e5f5423af72f9fe107d0cfe37012d85cf5347aaa0e85","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:7208436519dc80eb2193f7da8fe2694516bc032622342136a9a1551be919bebd"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"niri-hwe","hardwareScope":"generic","platform":"linux/arm64","variant":"skipjack"},"targetKey":"skipjack:niri-hwe:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2531418358,"desktop":"niri","digest":"sha256:a20aa76668f517231e384905d330e22ee7d848da535336ea257e2dd1cf7926b9","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:niri-nvidia","repository":"ghcr.io/tuna-os/skipjack","tag":"niri-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:02405163f2d8cdde171ac5a4f58a4740bd9fb9276f9d3fa5929a377449cde009","engineRevision":null,"indexDigest":"sha256:9b464b74a326e9ba8baf3663140f8df19c6985dda81df1074433f42bd318857a","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:a20aa76668f517231e384905d330e22ee7d848da535336ea257e2dd1cf7926b9"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"niri-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"skipjack"},"targetKey":"skipjack:niri-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1895132332,"desktop":"niri","digest":"sha256:64c3af7cf61078514fc7b08144bd8fcfca74397d4663a3de3d62ff4d1511566d","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:niri","repository":"ghcr.io/tuna-os/skipjack","tag":"niri"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:7150ef42a2ab1d94e77cb2d15dc5937d7bd709da6012dfcb38fc367cd5b69f11","engineRevision":null,"indexDigest":"sha256:aefea496311784efb2ee3eeeb8489381b54d2916ade0e8bcc74ea02f5b5b0e27","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:64c3af7cf61078514fc7b08144bd8fcfca74397d4663a3de3d62ff4d1511566d"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"niri","hardwareScope":"generic","platform":"linux/amd64","variant":"skipjack"},"targetKey":"skipjack:niri:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1777402297,"desktop":"niri","digest":"sha256:d0f67e56ab5a9833e7400e2ba5c8ba2fc4817f12263e41e94adc49170e3d84b6","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:niri","repository":"ghcr.io/tuna-os/skipjack","tag":"niri"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:b24b137dfc5313c5a5cb4707c29467fae195d6bd7165872c929c14b10e38d6cb","engineRevision":null,"indexDigest":"sha256:aefea496311784efb2ee3eeeb8489381b54d2916ade0e8bcc74ea02f5b5b0e27","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:d0f67e56ab5a9833e7400e2ba5c8ba2fc4817f12263e41e94adc49170e3d84b6"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"niri","hardwareScope":"generic","platform":"linux/arm64","variant":"skipjack"},"targetKey":"skipjack:niri:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1832941045,"desktop":"tuna","digest":"sha256:0aae0607638f1511f35ce01324e331a27babf77a3e954ebd8aa49df9aade34f4","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:tuna","repository":"ghcr.io/tuna-os/skipjack","tag":"tuna"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:2908910764758742eab19f466c4f73a455773e424bf60f98e799ec580a5b89eb","engineRevision":null,"indexDigest":"sha256:41be101667d652215a66724c9fec498fb6114b3fca388d3b963624a185f661ae","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:0aae0607638f1511f35ce01324e331a27babf77a3e954ebd8aa49df9aade34f4"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"tuna","hardwareScope":"generic","platform":"linux/amd64","variant":"skipjack"},"targetKey":"skipjack:tuna:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1689936629,"desktop":"xfce","digest":"sha256:e9596b3288e0639d62ceb3e563829668e0238cdc4e0ff2dcbd77f370be370c1e","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:xfce","repository":"ghcr.io/tuna-os/skipjack","tag":"xfce"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:6fd30f211fb1ffe99a22f975d7a1625133c4c162704656eecd2dcbe2080d9245","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":44803765481,"sha":"5823657f78d515f3ae5525c4a2b81ad42af9f78b","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-21T00:12:09Z","reason":null,"receiptDigest":"sha256:058a2b79a7563c0cdab007c76df049088a40c514ba9dad3b6ab07852e5a92e03","receiptImageDigest":"sha256:860ec630c3f6174f398fd43d2a448041b3d706a757e93c84e9d09f23e45d0096","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:64daaa9a48028bbd8c82c02756c1f0459503288db719a69f683e07cff367a411","engineRevision":"sha256:b7373922a826a803b410da2a7f8a6aaaa4a928cc09ebca363bef70074c590d1a","indexDigest":null,"installerRevision":"sha256:1333f2fb7c44f20be82cee46cbc23b0eebc19a8be7e3f31f7e8739036ff772a3","liveOverlayBaseDigest":"sha256:860ec630c3f6174f398fd43d2a448041b3d706a757e93c84e9d09f23e45d0096","liveOverlayDigest":"sha256:5ce82993c8f9713690bc2e0c0cfed580b18df41ca909490bce65207d71605c6c","platformManifestDigest":"sha256:860ec630c3f6174f398fd43d2a448041b3d706a757e93c84e9d09f23e45d0096"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"xfce","hardwareScope":"generic","platform":"linux/amd64","variant":"skipjack"},"targetKey":"skipjack:xfce:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1883151476,"desktop":"","digest":"sha256:e45652a2690c28cc1cbbe7b7d71c80f1325a6382ababa6ad926e10f3b572f8bb","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/stingray:base","repository":"ghcr.io/tuna-os/stingray","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:2fda5672a614e836db83ee38373bf0e7abeebbaf7cd3e47bf4d16b3f88825eb1","engineRevision":null,"indexDigest":"sha256:e7aeec5cef955abef147800c656c69af8a336d5f3089227de0b1632339b509eb","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:e45652a2690c28cc1cbbe7b7d71c80f1325a6382ababa6ad926e10f3b572f8bb"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base","hardwareScope":"generic","platform":"linux/amd64","variant":"stingray"},"targetKey":"stingray:base:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1936559441,"desktop":"","digest":"sha256:99f5b48d1980646270e04246d0310a8d66a19eff41b924b09690034db8938bf9","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/stingray:base","repository":"ghcr.io/tuna-os/stingray","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:dd78d17b8ce7095f3f2137b27431bd4f0b3518d4728d0a18bbf2b5e7632e6e29","engineRevision":null,"indexDigest":"sha256:e7aeec5cef955abef147800c656c69af8a336d5f3089227de0b1632339b509eb","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:99f5b48d1980646270e04246d0310a8d66a19eff41b924b09690034db8938bf9"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"base","hardwareScope":"generic","platform":"linux/arm64","variant":"stingray"},"targetKey":"stingray:base:linux/arm64"},{"availability":{"available":false,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":false,"compressedSize":0,"desktop":"cosmic","digest":null,"hasSdBoot":false,"kernelVer":"","layerCount":0,"pkgManager":"","repoFamily":""},"publication":{"ref":"ghcr.io/tuna-os/stingray:cosmic","repository":"ghcr.io/tuna-os/stingray","tag":"cosmic"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"missing-platform-descriptor","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":null,"engineRevision":null,"indexDigest":null,"installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":null},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"cosmic","hardwareScope":"generic","platform":"linux/amd64","variant":"stingray"},"targetKey":"stingray:cosmic:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2471603350,"desktop":"gnome","digest":"sha256:7cfcfaedeb1e43cda5faf812eee53e12f7f2579015f2c6af4221d644d83a7887","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/stingray:gnome","repository":"ghcr.io/tuna-os/stingray","tag":"gnome"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:71e3ea9b9423ccee0f95c005a9e4740bec88e457247efff6c545578dd04c85e9","engineRevision":null,"indexDigest":"sha256:2c39edc412b40ccd9f5f58550156ef52c29dc9ebabc2ff10482b6515555cb2a2","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:7cfcfaedeb1e43cda5faf812eee53e12f7f2579015f2c6af4221d644d83a7887"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome","hardwareScope":"generic","platform":"linux/amd64","variant":"stingray"},"targetKey":"stingray:gnome:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2519191461,"desktop":"gnome","digest":"sha256:823ffb3935dfed58ce0c3485584dc7398d2c4e8b0d83614626b3cdefd5c3ff6f","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/stingray:gnome","repository":"ghcr.io/tuna-os/stingray","tag":"gnome"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:22e54da128c67b609bb886c6f88e4d8a00a68f3df46f45f03ddc086b3eafef5f","engineRevision":null,"indexDigest":"sha256:2c39edc412b40ccd9f5f58550156ef52c29dc9ebabc2ff10482b6515555cb2a2","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:823ffb3935dfed58ce0c3485584dc7398d2c4e8b0d83614626b3cdefd5c3ff6f"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"gnome","hardwareScope":"generic","platform":"linux/arm64","variant":"stingray"},"targetKey":"stingray:gnome:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2193206888,"desktop":"kde","digest":"sha256:5ea38cd38e1a3598abcaa49adc6c16b22d7fe225578e14836250c075a74594e8","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/stingray:kde","repository":"ghcr.io/tuna-os/stingray","tag":"kde"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:155300b51e44577ffe480367a814ae0c3982cd8f1f8fb50e5366be779986adef","engineRevision":null,"indexDigest":"sha256:1a4ab0a1748a3b4c22924e9c7f51188c575f720cd055e95fe3f46f90ee46fd6c","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:5ea38cd38e1a3598abcaa49adc6c16b22d7fe225578e14836250c075a74594e8"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde","hardwareScope":"generic","platform":"linux/amd64","variant":"stingray"},"targetKey":"stingray:kde:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2243210827,"desktop":"kde","digest":"sha256:2525f6d5241552d23a8a948ec720527b09f33df7440b2ecbc9ba43ba57ef84f3","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/stingray:kde","repository":"ghcr.io/tuna-os/stingray","tag":"kde"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:82bc433b757235640fcba9f522ea38c61ef6ead984d884e1d23a3f4d87c32bad","engineRevision":null,"indexDigest":"sha256:1a4ab0a1748a3b4c22924e9c7f51188c575f720cd055e95fe3f46f90ee46fd6c","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:2525f6d5241552d23a8a948ec720527b09f33df7440b2ecbc9ba43ba57ef84f3"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"kde","hardwareScope":"generic","platform":"linux/arm64","variant":"stingray"},"targetKey":"stingray:kde:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2449484293,"desktop":"tuna","digest":"sha256:711000a2fc10c6e2f8c512cb4f606c249b8d55f584b76669d32a3212a722307d","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/stingray:tuna","repository":"ghcr.io/tuna-os/stingray","tag":"tuna"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:691daf27c53a22a7d740a3b5ad8cafdfb8537624baa21977f647447cdc92b8a0","engineRevision":null,"indexDigest":"sha256:6851052d92eaa1e17203c1fcd1110e684ba81b5e60a7b4a14b11f21ca50116d0","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:711000a2fc10c6e2f8c512cb4f606c249b8d55f584b76669d32a3212a722307d"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"tuna","hardwareScope":"generic","platform":"linux/amd64","variant":"stingray"},"targetKey":"stingray:tuna:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1945691556,"desktop":"xfce","digest":"sha256:a4969c2c8bc5e3a69280692a7a510d669eaf86763263475145d7be884a331405","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/stingray:xfce","repository":"ghcr.io/tuna-os/stingray","tag":"xfce"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:c1dc956337d9ece7612b71af36512a8e822969275f0eb84dc85f60586de48f34","engineRevision":null,"indexDigest":"sha256:3c76760f0cd0265a4553305ac9fd0d959616db237a95d40ead877f06d61b5885","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:a4969c2c8bc5e3a69280692a7a510d669eaf86763263475145d7be884a331405"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce","hardwareScope":"generic","platform":"linux/amd64","variant":"stingray"},"targetKey":"stingray:xfce:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1998177600,"desktop":"xfce","digest":"sha256:2981d8a327cf7b5e688b719e35af64fbe710257bd7f9cccedbb831ec3a521fb8","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/stingray:xfce","repository":"ghcr.io/tuna-os/stingray","tag":"xfce"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:e4f854b9a28fcd29c5c0139987bbe27a70781879c185e283a85a72e373690693","engineRevision":null,"indexDigest":"sha256:3c76760f0cd0265a4553305ac9fd0d959616db237a95d40ead877f06d61b5885","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:2981d8a327cf7b5e688b719e35af64fbe710257bd7f9cccedbb831ec3a521fb8"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"xfce","hardwareScope":"generic","platform":"linux/arm64","variant":"stingray"},"targetKey":"stingray:xfce:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1674814253,"desktop":"","digest":"sha256:c088cce379271bf1b0144b5e32df009f6cafd8976ae9665a6fa201048b0951e5","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/wahoo:base","repository":"ghcr.io/tuna-os/wahoo","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:54f1813a53321fa700e118c5d07cea29a681f1862d6141e015516940ed04cb29","engineRevision":null,"indexDigest":"sha256:1afcea922a326979768980581ad54a3e4aaf4f1580be5b9e12df01f1a770b9ff","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:c088cce379271bf1b0144b5e32df009f6cafd8976ae9665a6fa201048b0951e5"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"base","hardwareScope":"generic","platform":"linux/amd64","variant":"wahoo"},"targetKey":"wahoo:base:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1527993226,"desktop":"","digest":"sha256:c762084ad6ce005a266640448deb6fa825674885124d0cef43d878890c8ec3b8","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/wahoo:base","repository":"ghcr.io/tuna-os/wahoo","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:4574d25e08e7b12c77df8e73a89b35252c0c01a9403a31fe86dd4c4320a4eabf","engineRevision":null,"indexDigest":"sha256:1afcea922a326979768980581ad54a3e4aaf4f1580be5b9e12df01f1a770b9ff","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:c762084ad6ce005a266640448deb6fa825674885124d0cef43d878890c8ec3b8"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"base","hardwareScope":"generic","platform":"linux/arm64","variant":"wahoo"},"targetKey":"wahoo:base:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2111635624,"desktop":"cosmic","digest":"sha256:fce2bc32d886d0a5db1f2808f9037d125dbccebd16d7d1f14c6ae530664c71de","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/wahoo:cosmic","repository":"ghcr.io/tuna-os/wahoo","tag":"cosmic"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:cfd4cf6aed0d9a3930d232ade806d73c877244d49058e2b2933426f255f7d9c3","engineRevision":null,"indexDigest":"sha256:401986e9bef32129281a62dc88a1be40c473d30bd2b32996b22a83927292ca4b","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:fce2bc32d886d0a5db1f2808f9037d125dbccebd16d7d1f14c6ae530664c71de"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"cosmic","hardwareScope":"generic","platform":"linux/amd64","variant":"wahoo"},"targetKey":"wahoo:cosmic:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1949327417,"desktop":"cosmic","digest":"sha256:a3831de9a70efa3310e34dd9fb799fc9d2fc24ad103340092f32bb2efbbe580b","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/wahoo:cosmic","repository":"ghcr.io/tuna-os/wahoo","tag":"cosmic"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:2386d2a829b3a541ac3de4816929c03952ac0598c8e4c598d224d3441a64ae18","engineRevision":null,"indexDigest":"sha256:401986e9bef32129281a62dc88a1be40c473d30bd2b32996b22a83927292ca4b","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:a3831de9a70efa3310e34dd9fb799fc9d2fc24ad103340092f32bb2efbbe580b"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"cosmic","hardwareScope":"generic","platform":"linux/arm64","variant":"wahoo"},"targetKey":"wahoo:cosmic:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2125348959,"desktop":"gnome","digest":"sha256:af5928771467224f102b9784b3920a24b8f8a89bc9fd1f80d2a72e68273cb7e1","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/wahoo:gnome","repository":"ghcr.io/tuna-os/wahoo","tag":"gnome"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:4a569a81506efffc94ecefba29fa4a8be26798a534c23def7d8a6b00be7b7ec4","engineRevision":null,"indexDigest":"sha256:a2e65bc895bfb54e68427781910a4ce77b918e6f85477850a750f0bdfdbfaa63","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:af5928771467224f102b9784b3920a24b8f8a89bc9fd1f80d2a72e68273cb7e1"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"gnome","hardwareScope":"generic","platform":"linux/amd64","variant":"wahoo"},"targetKey":"wahoo:gnome:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1970399312,"desktop":"gnome","digest":"sha256:34e4a508fa15e7396e1c01d64823a6cb37093c836a569046641b2335822ab180","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/wahoo:gnome","repository":"ghcr.io/tuna-os/wahoo","tag":"gnome"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:729069d9856b42393b54f5feccfcd01d8574a5df28321b1b9154f70f874d3d64","engineRevision":null,"indexDigest":"sha256:a2e65bc895bfb54e68427781910a4ce77b918e6f85477850a750f0bdfdbfaa63","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:34e4a508fa15e7396e1c01d64823a6cb37093c836a569046641b2335822ab180"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"gnome","hardwareScope":"generic","platform":"linux/arm64","variant":"wahoo"},"targetKey":"wahoo:gnome:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2932847069,"desktop":"kde","digest":"sha256:4da9db0ba48f26514a084bab7a770015046a2b7a1387594e6924c142563e3054","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/wahoo:kde","repository":"ghcr.io/tuna-os/wahoo","tag":"kde"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:162bfd00e4d4c682609cade47048fd8b575ca119afd9abe41666aab154a2646e","engineRevision":null,"indexDigest":"sha256:4b0746d25abb09aaf26e00b7b9da4e363230d209d2c121d9b03ec2d61501c967","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:4da9db0ba48f26514a084bab7a770015046a2b7a1387594e6924c142563e3054"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"kde","hardwareScope":"generic","platform":"linux/amd64","variant":"wahoo"},"targetKey":"wahoo:kde:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2748007726,"desktop":"kde","digest":"sha256:460dead7f46b373513d7640a23d162ee73171983cd733fba3a754c7b9e885a5d","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/wahoo:kde","repository":"ghcr.io/tuna-os/wahoo","tag":"kde"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:aec73d828b523f724e5344d6992138e4f42b7f195040c3a53dfdde8987243987","engineRevision":null,"indexDigest":"sha256:4b0746d25abb09aaf26e00b7b9da4e363230d209d2c121d9b03ec2d61501c967","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:460dead7f46b373513d7640a23d162ee73171983cd733fba3a754c7b9e885a5d"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"kde","hardwareScope":"generic","platform":"linux/arm64","variant":"wahoo"},"targetKey":"wahoo:kde:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1969959653,"desktop":"tuna","digest":"sha256:810541fb8304a4ef762682611ccea5c0b58c9a745f6852723e0c8123ce29bad5","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/wahoo:tuna","repository":"ghcr.io/tuna-os/wahoo","tag":"tuna"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:a56e26abc2ebac8f2655bbc75999ed8b40b5a0685c33f5b53d0d259c05223a6a","engineRevision":null,"indexDigest":"sha256:2af29dea9a238a4527f909c0fc13109a018e9e1ccfead26f5649622b60a80428","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:810541fb8304a4ef762682611ccea5c0b58c9a745f6852723e0c8123ce29bad5"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"tuna","hardwareScope":"generic","platform":"linux/amd64","variant":"wahoo"},"targetKey":"wahoo:tuna:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":460275238,"desktop":"","digest":"sha256:7ea98257786efe269f3c4f7d5fdf41ae4e5f247e5762f51be9351ccbe12706e6","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apk","repoFamily":""},"publication":{"ref":"ghcr.io/tuna-os/wolffish:base","repository":"ghcr.io/tuna-os/wolffish","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:5e9923db11b6dcb9d25623eb2ed91c376ab59eeea5e8ca18c456583c74c8004f","engineRevision":null,"indexDigest":"sha256:da7e96f8293e150b627cb5da77ef3108337c14f1f83acfde9d4c79902f3a27a1","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:7ea98257786efe269f3c4f7d5fdf41ae4e5f247e5762f51be9351ccbe12706e6"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base","hardwareScope":"generic","platform":"linux/amd64","variant":"wolffish"},"targetKey":"wolffish:base:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1321397810,"desktop":"cosmic","digest":"sha256:9da5436da8d1a92b07bf032bc8c3b82e8bd30d456d5b2144422d2ebd29d5b0db","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apk","repoFamily":""},"publication":{"ref":"ghcr.io/tuna-os/wolffish:cosmic","repository":"ghcr.io/tuna-os/wolffish","tag":"cosmic"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:9797abc5ec2f43dc112725e988a07e02942c23a2c141f1c8914bdcc585e8b28c","engineRevision":null,"indexDigest":"sha256:558aeca44622abcae34345179cd77473299d49bf6713782c828e9f15d04ffe35","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:9da5436da8d1a92b07bf032bc8c3b82e8bd30d456d5b2144422d2ebd29d5b0db"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"cosmic","hardwareScope":"generic","platform":"linux/amd64","variant":"wolffish"},"targetKey":"wolffish:cosmic:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1191000738,"desktop":"gnome","digest":"sha256:2ed625daab25208ad5f4503ab3d7eae98d60e7e58bc3486ef6ce07293b866f85","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apk","repoFamily":""},"publication":{"ref":"ghcr.io/tuna-os/wolffish:gnome","repository":"ghcr.io/tuna-os/wolffish","tag":"gnome"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:8893649cb414dc0a9a4ea6ad10bbab429a40b660e48187918eca4f3c214c2c0e","engineRevision":null,"indexDigest":"sha256:f83eaf9693c6ad517aa7ed858a1a89bbb046a35f2818ad1ed425f0f6cf43a908","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:2ed625daab25208ad5f4503ab3d7eae98d60e7e58bc3486ef6ce07293b866f85"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome","hardwareScope":"generic","platform":"linux/amd64","variant":"wolffish"},"targetKey":"wolffish:gnome:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1350310726,"desktop":"kde","digest":"sha256:7580a8940ca0dbf4e291b8a768d19c065637eb31adacbfe0a1e7aca9ca90fc11","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apk","repoFamily":""},"publication":{"ref":"ghcr.io/tuna-os/wolffish:kde","repository":"ghcr.io/tuna-os/wolffish","tag":"kde"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:476deff830d8433d13e683af1808c3dba438b99af51e757dfc83baee53f1e604","engineRevision":null,"indexDigest":"sha256:5f41014584b43c9346e701054e7bf0665cdef0dff67cf6da720418bd3ce098c6","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:7580a8940ca0dbf4e291b8a768d19c065637eb31adacbfe0a1e7aca9ca90fc11"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde","hardwareScope":"generic","platform":"linux/amd64","variant":"wolffish"},"targetKey":"wolffish:kde:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1145532878,"desktop":"niri","digest":"sha256:5717b048ebcc91b71fe1091fb331f0119d1d1186ab7566694bd9d5b190d382c6","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apk","repoFamily":""},"publication":{"ref":"ghcr.io/tuna-os/wolffish:niri","repository":"ghcr.io/tuna-os/wolffish","tag":"niri"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:ac2581522285cc9ecd0580548ab3dbe9b79157a6431061734d03a2f9f1da000e","engineRevision":null,"indexDigest":"sha256:37c42e79e38c9ee95408b0a1516629def95ff9e70ca42379ddd9ec01f94527a7","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:5717b048ebcc91b71fe1091fb331f0119d1d1186ab7566694bd9d5b190d382c6"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"niri","hardwareScope":"generic","platform":"linux/amd64","variant":"wolffish"},"targetKey":"wolffish:niri:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1124211928,"desktop":"tuna","digest":"sha256:3823e9a842a7b1614427648e225e38a9cf590b2381f46272531b2039275aa4cf","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apk","repoFamily":""},"publication":{"ref":"ghcr.io/tuna-os/wolffish:tuna","repository":"ghcr.io/tuna-os/wolffish","tag":"tuna"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:e0447e39cebcea10b0bf781c23522a63f12909a5f6d7094243c88b9d3d0b5625","engineRevision":null,"indexDigest":"sha256:78def03c85536509706d7ae3acb0ab76f39676167a408818c363d8d8f2f2e7e5","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:3823e9a842a7b1614427648e225e38a9cf590b2381f46272531b2039275aa4cf"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"tuna","hardwareScope":"generic","platform":"linux/amd64","variant":"wolffish"},"targetKey":"wolffish:tuna:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1067657978,"desktop":"xfce","digest":"sha256:1471c5e0cb08dc66455d3571e8811cf23b189e2ac96a8580ae627f3e204a86df","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apk","repoFamily":""},"publication":{"ref":"ghcr.io/tuna-os/wolffish:xfce","repository":"ghcr.io/tuna-os/wolffish","tag":"xfce"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:5cb0a7189fe948187aeba3c825c66259b3125c0f6968a2f4710a1321500340db","engineRevision":null,"indexDigest":"sha256:04b7cc81ab7826d72209b726144d3f7dc59d97ae85397edeffa4c0effe00ee5a","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:1471c5e0cb08dc66455d3571e8811cf23b189e2ac96a8580ae627f3e204a86df"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce","hardwareScope":"generic","platform":"linux/amd64","variant":"wolffish"},"targetKey":"wolffish:xfce:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1563672359,"desktop":"","digest":"sha256:b0f8ebde18653747bbde2b1beb7384a6b798c07e21f4466f7e8aaf9f380e1e2d","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:base-hwe","repository":"ghcr.io/tuna-os/yellowfin","tag":"base-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:81798ec575e61a1c025c9b2e07861e6b1740f4665d147cab2ab299ee96825f66","engineRevision":null,"indexDigest":"sha256:947e45c8d06c53ed808f2f71dd01c193217d6efb0a2e69e0e2e471649755ca5c","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:b0f8ebde18653747bbde2b1beb7384a6b798c07e21f4466f7e8aaf9f380e1e2d"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"yellowfin"},"targetKey":"yellowfin:base-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1558589425,"desktop":"","digest":"sha256:99b668a143598078651eb0bdeb2e47efc1f4f65c7c9211b035b92a36e9d84cf7","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:base-hwe","repository":"ghcr.io/tuna-os/yellowfin","tag":"base-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:16cd63957bcd34507a3cdb186fb7f852871ab2e0974455934a0fcac759636ea5","engineRevision":null,"indexDigest":"sha256:947e45c8d06c53ed808f2f71dd01c193217d6efb0a2e69e0e2e471649755ca5c","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:99b668a143598078651eb0bdeb2e47efc1f4f65c7c9211b035b92a36e9d84cf7"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"base-hwe","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"yellowfin"},"targetKey":"yellowfin:base-hwe:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1465797919,"desktop":"","digest":"sha256:c66a89da59556cfe5c96f817e829ffe8e47d52aabd948c4e9d205977b36cac2d","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:base-hwe","repository":"ghcr.io/tuna-os/yellowfin","tag":"base-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:96525ebe82ef998353b6024d68fa00a592e1f2b4bcba5b8b94b6fb12fd5e1bfd","engineRevision":null,"indexDigest":"sha256:947e45c8d06c53ed808f2f71dd01c193217d6efb0a2e69e0e2e471649755ca5c","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:c66a89da59556cfe5c96f817e829ffe8e47d52aabd948c4e9d205977b36cac2d"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"base-hwe","hardwareScope":"generic","platform":"linux/arm64","variant":"yellowfin"},"targetKey":"yellowfin:base-hwe:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2198124308,"desktop":"","digest":"sha256:9606811428c2f56e21ba509636b414bee1b75853ab748eafc1a5560bb993eae8","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:base-nvidia","repository":"ghcr.io/tuna-os/yellowfin","tag":"base-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:ab56979793f9cacf7515c9bc4a5e08d39322f81bc5e51315c2c1da6dd97f1e01","engineRevision":null,"indexDigest":"sha256:64e46b43678f337ce31e8b49d19375321524eb31b76be3ce703ace209d41beaf","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:9606811428c2f56e21ba509636b414bee1b75853ab748eafc1a5560bb993eae8"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"yellowfin"},"targetKey":"yellowfin:base-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1530557608,"desktop":"","digest":"sha256:10781e05762bdc03fd6c4246dea8d57657a3c392e810c93e471f9b5e5bd87c27","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:base","repository":"ghcr.io/tuna-os/yellowfin","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:b3bd85d154348246c92f5f9220316473a41e0d06dde962c3217fd64342a4a13f","engineRevision":null,"indexDigest":"sha256:07f21cb7788c083651530edd61c050b6370fffa281c1f9e45773823eb22ee8f2","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:10781e05762bdc03fd6c4246dea8d57657a3c392e810c93e471f9b5e5bd87c27"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base","hardwareScope":"generic","platform":"linux/amd64","variant":"yellowfin"},"targetKey":"yellowfin:base:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1529062622,"desktop":"","digest":"sha256:ff06d4114517bcde28c76d10c07766bdc7d342904fedddbe0f59550218bfa8e7","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:base","repository":"ghcr.io/tuna-os/yellowfin","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:3660ac36931899a6fd87f9171c3552da53d76690159f1e8fe7a9bc4f3ecc28c4","engineRevision":null,"indexDigest":"sha256:07f21cb7788c083651530edd61c050b6370fffa281c1f9e45773823eb22ee8f2","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:ff06d4114517bcde28c76d10c07766bdc7d342904fedddbe0f59550218bfa8e7"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"base","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"yellowfin"},"targetKey":"yellowfin:base:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1428537911,"desktop":"","digest":"sha256:485b27101d7b056a29fb14ee0cf13f9405431ae6018ff88a7ae95146b268da6d","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:base","repository":"ghcr.io/tuna-os/yellowfin","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:a25e1f66b6d5720a7f87a21f66196a7506b8eb8b044974b86f2b8feb8ff4b422","engineRevision":null,"indexDigest":"sha256:07f21cb7788c083651530edd61c050b6370fffa281c1f9e45773823eb22ee8f2","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:485b27101d7b056a29fb14ee0cf13f9405431ae6018ff88a7ae95146b268da6d"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"base","hardwareScope":"generic","platform":"linux/arm64","variant":"yellowfin"},"targetKey":"yellowfin:base:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2004446462,"desktop":"cosmic","digest":"sha256:0891c2463c3ce4d599eabd7138f6842678d5b16e252adc03a8bdadc7de4cd17d","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:cosmic-hwe","repository":"ghcr.io/tuna-os/yellowfin","tag":"cosmic-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:b46ec0dd783ed52957074fdaa97f14dad618b96fd2e81b382795659b414f5cba","engineRevision":null,"indexDigest":"sha256:6c93ca98ee9c634db1972416a6d563bd1a2a8bb170e34d2ad669e3a436d67030","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:0891c2463c3ce4d599eabd7138f6842678d5b16e252adc03a8bdadc7de4cd17d"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"cosmic-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"yellowfin"},"targetKey":"yellowfin:cosmic-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2640060257,"desktop":"cosmic","digest":"sha256:5d59e2ecd746102e3b63a9478211235815b4144322f1a90ded0fb06135e83458","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:cosmic-nvidia","repository":"ghcr.io/tuna-os/yellowfin","tag":"cosmic-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"inherited-live-overlay-stale","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:90380717500d0125f42132706fe48632dfe9e216bc4ee2e60ffb393c15d04158","engineRevision":null,"indexDigest":"sha256:d36edde48d5730845d0f32d4c0b46ffdc873ee4a34410a18b191332ae195a20f","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:5d59e2ecd746102e3b63a9478211235815b4144322f1a90ded0fb06135e83458"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"cosmic-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"yellowfin"},"targetKey":"yellowfin:cosmic-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2010707646,"desktop":"cosmic","digest":"sha256:191b4f2e7e539b5a7cc5f43045ab134a44888b7a75c66b3d798cef32a86753bb","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:cosmic","repository":"ghcr.io/tuna-os/yellowfin","tag":"cosmic"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:43495acf00ac32d4e2c074b0322108c74c08604a612798197345dde2f7f79b11","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43429623777,"sha":"d9caeb74007553b3fce16ae846e0863eab7da36f","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-13T14:31:27Z","reason":null,"receiptDigest":"sha256:cdfe079183527408416e772a2d4f0fd0f5cf8cf7244bd277f74e93d00d9d58a6","receiptImageDigest":"sha256:3bb7ec5fc63b27f9468967a8fe6df90f72c705a88f9707754186ada5377a5e1a","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:6642fe37b5f7058165cb3738e7da0245ed51f0a1e4c46a788988a758d7957bc5","engineRevision":"sha256:399389ecea74de0b9fe8495766a6e33a3592675e2106600f90ea44ae023a1bdd","indexDigest":"sha256:894b9d7f05c49ab7cb588239fe6e64a174c9c94d6331667f06d4186835a17260","installerRevision":"sha256:735ea3881ba71bf42d24fdd495f6e31cc6e9c595e024e1f9565fa11fb9e4c22c","liveOverlayBaseDigest":"sha256:3bb7ec5fc63b27f9468967a8fe6df90f72c705a88f9707754186ada5377a5e1a","liveOverlayDigest":"sha256:4083156e51717d96ab8f101b5acb55c6209d278fba64c830b619e078cc0db1af","platformManifestDigest":"sha256:3bb7ec5fc63b27f9468967a8fe6df90f72c705a88f9707754186ada5377a5e1a"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"cosmic","hardwareScope":"generic","platform":"linux/amd64","variant":"yellowfin"},"targetKey":"yellowfin:cosmic:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2401764737,"desktop":"gnome","digest":"sha256:3dce1bee39d593ccbb54e2a7739785b61160254461d60457f183b810507c61a4","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:gnome-hwe","repository":"ghcr.io/tuna-os/yellowfin","tag":"gnome-hwe"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:b89810de251bd5e795e348a33929209a1ae14ec6d0587ba16cf8b1f8d4f9bc47","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43435708021,"sha":"d9caeb74007553b3fce16ae846e0863eab7da36f","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-13T15:41:35Z","reason":null,"receiptDigest":"sha256:813854e8ba9646f8ba52fa4f2bbdec5a1dcb44619950f036511424952c5f20c0","receiptImageDigest":"sha256:e604d63099bacd621e26ea04fcb8973d1a25fa2d2c0692bf1cac14ffd886fdec","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:4f5c8e12f8a9cbab0f599b739266a73b8e9ee0de44707c8cc190128156c08fba","engineRevision":"sha256:399389ecea74de0b9fe8495766a6e33a3592675e2106600f90ea44ae023a1bdd","indexDigest":"sha256:fb5515e8352c50d057ccf957fe9b548f415a507c44ede0f93001eb8932f0d6f9","installerRevision":"sha256:ff28c254d0f0c3fc303cdcd2d7cae1632a55e6f92f1f887c4c6f00559d82417b","liveOverlayBaseDigest":"sha256:e604d63099bacd621e26ea04fcb8973d1a25fa2d2c0692bf1cac14ffd886fdec","liveOverlayDigest":"sha256:b648c9756f292c5bfde83600a9a5a420dbf900762e76928235e902130fc9ac21","platformManifestDigest":"sha256:e604d63099bacd621e26ea04fcb8973d1a25fa2d2c0692bf1cac14ffd886fdec"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"yellowfin"},"targetKey":"yellowfin:gnome-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2397014149,"desktop":"gnome","digest":"sha256:e5389838c911e9ab9d3de41635f1ab5bfd3864e7d4ddd0ee5c75afb578bb9887","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:gnome-hwe","repository":"ghcr.io/tuna-os/yellowfin","tag":"gnome-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:010346828d767329f8009042554c37ade95d2ef86e766ee2fe0ae50990c81812","engineRevision":null,"indexDigest":"sha256:d2372794cf035a90f189ecf43790390953fbef86916354e07f7ddbec8b81837e","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:e5389838c911e9ab9d3de41635f1ab5bfd3864e7d4ddd0ee5c75afb578bb9887"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"gnome-hwe","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"yellowfin"},"targetKey":"yellowfin:gnome-hwe:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3036806989,"desktop":"gnome","digest":"sha256:f7aef1c40f21750c2713b1c5b5e5508896925c53b4d35f5bf55ed11bef63d8cb","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:gnome-nvidia","repository":"ghcr.io/tuna-os/yellowfin","tag":"gnome-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"inherited-live-overlay-stale","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:c9bc59c9c44af846baa4c7946e2792113eda6ad48d3fb09e0e515cfc50881688","engineRevision":null,"indexDigest":"sha256:3ef596230c5c6870a29790aa5170c98ba11c0f3900a3221984c37e64c668ce5e","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:f7aef1c40f21750c2713b1c5b5e5508896925c53b4d35f5bf55ed11bef63d8cb"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"yellowfin"},"targetKey":"yellowfin:gnome-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2405648101,"desktop":"gnome","digest":"sha256:f0d9dfa5729149d300f468cafc89ae5cfc63195155b230b0c37636f5f76a1bd2","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:gnome","repository":"ghcr.io/tuna-os/yellowfin","tag":"gnome"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:ed605fb99c95707e2b52f87f3e981029d555d8337016d71d6d0291c9fb82a6f7","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":42433495020,"sha":"47d73427cbc09559c2112b649701207a40e4cb71","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-08T03:11:11Z","reason":null,"receiptDigest":"sha256:27ca38794686c4a40fee4ebf80ac5d42bc4ecbf73e9999915f96fef0a07049ed","receiptImageDigest":"sha256:04aa1acf6115143eaa0674d04edb6f3cc5c4222e4fe01831b238324748b5a786","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:1f0e8b00eb48b0960a5e983ad7b556ec1c223934c9c08ee6cac4cc3649df610c","engineRevision":"sha256:2b47b4b078edd5172b4d920a4863d269fd45a5905c1bfb859e91ab9c071c23f5","indexDigest":null,"installerRevision":"sha256:ff28c254d0f0c3fc303cdcd2d7cae1632a55e6f92f1f887c4c6f00559d82417b","liveOverlayBaseDigest":"sha256:04aa1acf6115143eaa0674d04edb6f3cc5c4222e4fe01831b238324748b5a786","liveOverlayDigest":"sha256:99585c88442b91202f314e4e151f49b93c1419d252720401436b5269c3918a17","platformManifestDigest":"sha256:04aa1acf6115143eaa0674d04edb6f3cc5c4222e4fe01831b238324748b5a786"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome","hardwareScope":"generic","platform":"linux/amd64","variant":"yellowfin"},"targetKey":"yellowfin:gnome:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2402373028,"desktop":"gnome","digest":"sha256:c68fb95ccfa95f150f3f9addcdfe284692f7daaab57c402847c3e006c7d727b0","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:gnome","repository":"ghcr.io/tuna-os/yellowfin","tag":"gnome"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:a7c6946498c0846be32c6de78893e8130426132dd6f46497c5573de41bc4834b","engineRevision":null,"indexDigest":"sha256:8c9efe6b2be56e342e3a4b82acfb77bdfc416a771c2ebe2b426ba035944db030","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:c68fb95ccfa95f150f3f9addcdfe284692f7daaab57c402847c3e006c7d727b0"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"gnome","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"yellowfin"},"targetKey":"yellowfin:gnome:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3089689807,"desktop":"kde","digest":"sha256:18588cd6ea7c915b42c72828f803264d5e754ad2f69312e1089612952a0f1c0b","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:kde-hwe","repository":"ghcr.io/tuna-os/yellowfin","tag":"kde-hwe"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:35b361c992ed2f6eddb2252fec0b6adc096dd266fb24878e234a4a0d5323e728","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43800951249,"sha":"5e451a3bdea49104ca88f81af7ef3e9ef704af44","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-16T06:21:36Z","reason":null,"receiptDigest":"sha256:fb1294fcf69bb9b29ca9211b06eb21c569bd21d9e51640862a04c4c73cff3641","receiptImageDigest":"sha256:9d23845656fe3c3d53840eecbdbf851092686d6d89067ca6e01c2dcbcd8d3a49","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:24dd93fda5f571e4bb30e576a43ae5438245d24627f67b92e865339a8fd3befd","engineRevision":"sha256:53f9d21b2cbc2d87cfb012ce613f6e9b7e94374c80ca20ead678d2ecadedc550","indexDigest":"sha256:33b280759d58305076f64a7893f3abedbd1b848642261897fbf4cc1e8f5bbe42","installerRevision":"sha256:63d65eb8e758a7625d711004d3043110dac4757b847a57b5166718c8827b2322","liveOverlayBaseDigest":"sha256:9d23845656fe3c3d53840eecbdbf851092686d6d89067ca6e01c2dcbcd8d3a49","liveOverlayDigest":"sha256:d41f3cfff202fdf0b01219954c386616a1ecb4fe085689bb32c0591bd521358c","platformManifestDigest":"sha256:9d23845656fe3c3d53840eecbdbf851092686d6d89067ca6e01c2dcbcd8d3a49"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"yellowfin"},"targetKey":"yellowfin:kde-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3083028511,"desktop":"kde","digest":"sha256:6a34e6d90d52d5135ec6d273df3e22623f6b84fa8ab49805d61d0e49f288ef74","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:kde-hwe","repository":"ghcr.io/tuna-os/yellowfin","tag":"kde-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:725df7ad3c2b73470197e73ae291238e2d5df28db06d9da82ae08db414fed63a","engineRevision":null,"indexDigest":"sha256:c0d714838b370e3273468d656f87e2d1705f505e923d3538b31132bde96d1b30","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:6a34e6d90d52d5135ec6d273df3e22623f6b84fa8ab49805d61d0e49f288ef74"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"kde-hwe","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"yellowfin"},"targetKey":"yellowfin:kde-hwe:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2960417638,"desktop":"kde","digest":"sha256:298a373e1a10a08b9ae7675a7a580685ff34e8faf80ea640e13bfad795cb3a32","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:kde-hwe","repository":"ghcr.io/tuna-os/yellowfin","tag":"kde-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:ae6367de549446b1faef354b4b6625d6ab1cf2a70848c46ed4955aabb02d73b6","engineRevision":null,"indexDigest":"sha256:c0d714838b370e3273468d656f87e2d1705f505e923d3538b31132bde96d1b30","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:298a373e1a10a08b9ae7675a7a580685ff34e8faf80ea640e13bfad795cb3a32"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"kde-hwe","hardwareScope":"generic","platform":"linux/arm64","variant":"yellowfin"},"targetKey":"yellowfin:kde-hwe:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3730262574,"desktop":"kde","digest":"sha256:bd564c8d61bc4757e8ce80ebcf9b2fa5dafa5bdd87c03ef33bcc88e7dcefb766","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:kde-nvidia","repository":"ghcr.io/tuna-os/yellowfin","tag":"kde-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"inherited-live-overlay-stale","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:4a54c7d7cdd1c343f82a2fd471e4dbe61b17d52e917455779be47de639e7aaf2","engineRevision":null,"indexDigest":"sha256:6378d8df3dc29b5146882f4c01adeb92d1cdb2b11cd6f78b8c4447b40f881a6a","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:bd564c8d61bc4757e8ce80ebcf9b2fa5dafa5bdd87c03ef33bcc88e7dcefb766"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"yellowfin"},"targetKey":"yellowfin:kde-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3096997007,"desktop":"kde","digest":"sha256:b5932ebcc7146e6e91025702491b4fef3c28f397cdcdc884bfc965537f3032e6","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:kde","repository":"ghcr.io/tuna-os/yellowfin","tag":"kde"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:be967696ff080299dd0466895e889b80e5121b55f7434b8f07e8445b77c264dc","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43656483731,"sha":"c7c19fc023191d3f1fe54f7b0e8d8087b23ad2a4","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-15T02:31:06Z","reason":null,"receiptDigest":"sha256:484e267667d7e1d07e0d4756875d23617cb967a324a6309d9bf64e6b5cba0fac","receiptImageDigest":"sha256:e23433e450e23c338a4982027486bfbc4d0f433fe3c84d89f13fb07da922c22c","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:da6d14960001841f00754942943e478052fc7abcc3c563bb4cffae925a02d2d1","engineRevision":"sha256:53f9d21b2cbc2d87cfb012ce613f6e9b7e94374c80ca20ead678d2ecadedc550","indexDigest":"sha256:47555f0aaf900c26894676df31579e422408734379197d66359e42611862a3b4","installerRevision":"sha256:393513f6ce1008c0ad4453ed631bed8376f78b0a540d2093c78af0d5d05c184d","liveOverlayBaseDigest":"sha256:e23433e450e23c338a4982027486bfbc4d0f433fe3c84d89f13fb07da922c22c","liveOverlayDigest":"sha256:db1ff14f2e500baf0731ca25e6624b62f20e31f57af8857e7fcc0fcd7aaf1c1d","platformManifestDigest":"sha256:e23433e450e23c338a4982027486bfbc4d0f433fe3c84d89f13fb07da922c22c"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde","hardwareScope":"generic","platform":"linux/amd64","variant":"yellowfin"},"targetKey":"yellowfin:kde:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3091733681,"desktop":"kde","digest":"sha256:8518444eb5b5dfb1be8f1b120807d0201f795e87e40189c9df17ae50e3379673","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:kde","repository":"ghcr.io/tuna-os/yellowfin","tag":"kde"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:79c26c27883e3f891b14c814db58bdf2e112bcf6b06a58060afe96d1e5db2ddf","engineRevision":null,"indexDigest":"sha256:c71853c97ba431a99630b7723a2f693a62b40b295d04dbd4d64695819ea95334","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:8518444eb5b5dfb1be8f1b120807d0201f795e87e40189c9df17ae50e3379673"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"kde","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"yellowfin"},"targetKey":"yellowfin:kde:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2967410681,"desktop":"kde","digest":"sha256:2b28b0cc755aeb622473be8025348fed84220c399fd56efd1c4d3647863d8334","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:kde","repository":"ghcr.io/tuna-os/yellowfin","tag":"kde"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:c6f8f024640ef3dd42aa132a7ac3957db70654af89f79fb156c0183fb7bdf63a","engineRevision":null,"indexDigest":"sha256:c71853c97ba431a99630b7723a2f693a62b40b295d04dbd4d64695819ea95334","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:2b28b0cc755aeb622473be8025348fed84220c399fd56efd1c4d3647863d8334"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"kde","hardwareScope":"generic","platform":"linux/arm64","variant":"yellowfin"},"targetKey":"yellowfin:kde:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1869092124,"desktop":"niri","digest":"sha256:98da57f9e66aedefa10721603d7fa92efb23c21a3c50bad080286388287f51c8","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:niri-hwe","repository":"ghcr.io/tuna-os/yellowfin","tag":"niri-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:bb7ddeea8a6338680ebd68929625d0a403b16f70e8de4b77fe1022a6f2dc3f62","engineRevision":null,"indexDigest":"sha256:aa05a49f8320a50a82ca27849efe27d2090bd4b7f32ef6cf368cdf7c15a963d8","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:98da57f9e66aedefa10721603d7fa92efb23c21a3c50bad080286388287f51c8"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"niri-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"yellowfin"},"targetKey":"yellowfin:niri-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1878307978,"desktop":"niri","digest":"sha256:915f946f9be2942fb17b0a667c963b605c9e160028b22d613498c36622185443","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:niri-hwe","repository":"ghcr.io/tuna-os/yellowfin","tag":"niri-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:c7fc5deef7cae98eaa5b3dbb4c42d1a39640242f226d8af2ca1cf3944516c654","engineRevision":null,"indexDigest":"sha256:aa05a49f8320a50a82ca27849efe27d2090bd4b7f32ef6cf368cdf7c15a963d8","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:915f946f9be2942fb17b0a667c963b605c9e160028b22d613498c36622185443"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"niri-hwe","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"yellowfin"},"targetKey":"yellowfin:niri-hwe:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1757857190,"desktop":"niri","digest":"sha256:580dafd1a101583a92b342d990e05c4c76499e345facb942d1df355ecfb8c3d8","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:niri-hwe","repository":"ghcr.io/tuna-os/yellowfin","tag":"niri-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:29da10f2314bd6c503596e1669d67b22faa1e80fadb7ccfc827019c665e71f64","engineRevision":null,"indexDigest":"sha256:aa05a49f8320a50a82ca27849efe27d2090bd4b7f32ef6cf368cdf7c15a963d8","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:580dafd1a101583a92b342d990e05c4c76499e345facb942d1df355ecfb8c3d8"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"niri-hwe","hardwareScope":"generic","platform":"linux/arm64","variant":"yellowfin"},"targetKey":"yellowfin:niri-hwe:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2505891616,"desktop":"niri","digest":"sha256:3b1b778fcd298a1782992f67f8b4b68418f95254913a935e3cf74f9b6d521abd","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:niri-nvidia","repository":"ghcr.io/tuna-os/yellowfin","tag":"niri-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:10e8264031c54266e31594977790c8b4debc723a0efdcb11f83a47c090ac6e7b","engineRevision":null,"indexDigest":"sha256:af73cf3892ff91db2c57c89f0fa3bad6a0c42c0f93a05bb16a0d6271ae30eba9","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:3b1b778fcd298a1782992f67f8b4b68418f95254913a935e3cf74f9b6d521abd"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"niri-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"yellowfin"},"targetKey":"yellowfin:niri-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1872043091,"desktop":"niri","digest":"sha256:bde2afcc7f4ed8f888286cab88cbe673083c8a5790d3bb6002fe3854e238b867","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:niri","repository":"ghcr.io/tuna-os/yellowfin","tag":"niri"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:68c1b98f3166c47d3ca97728346a7e985c0267540716995b274764bd98880b31","engineRevision":null,"indexDigest":"sha256:23abf5d961b0115cca21ef048de36ed8b6ce93c1a83ba02280d0e2dd8069d8bd","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:bde2afcc7f4ed8f888286cab88cbe673083c8a5790d3bb6002fe3854e238b867"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"niri","hardwareScope":"generic","platform":"linux/amd64","variant":"yellowfin"},"targetKey":"yellowfin:niri:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1881393476,"desktop":"niri","digest":"sha256:a4f9d83e5abe950f413df2ba5cbc6279db5bcf938f1e7d8ca94bb69b4f3a9621","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:niri","repository":"ghcr.io/tuna-os/yellowfin","tag":"niri"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:983de340dc538310835448bc811a41998336f5d21a8650fac0970af649919422","engineRevision":null,"indexDigest":"sha256:23abf5d961b0115cca21ef048de36ed8b6ce93c1a83ba02280d0e2dd8069d8bd","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:a4f9d83e5abe950f413df2ba5cbc6279db5bcf938f1e7d8ca94bb69b4f3a9621"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"niri","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"yellowfin"},"targetKey":"yellowfin:niri:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1761048450,"desktop":"niri","digest":"sha256:2bba22b34f1fcfcf8090310c18d44a53dc7c53204340e9a41dd6b80e4d8e8753","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:niri","repository":"ghcr.io/tuna-os/yellowfin","tag":"niri"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:5b48991a503ab0eec0a94d29ba8da357e3ea0ce35e24c097a471a682c3c45c6e","engineRevision":null,"indexDigest":"sha256:23abf5d961b0115cca21ef048de36ed8b6ce93c1a83ba02280d0e2dd8069d8bd","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:2bba22b34f1fcfcf8090310c18d44a53dc7c53204340e9a41dd6b80e4d8e8753"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"niri","hardwareScope":"generic","platform":"linux/arm64","variant":"yellowfin"},"targetKey":"yellowfin:niri:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1812055642,"desktop":"tuna","digest":"sha256:3eb960e588d68d711297c8bc9481718d140c205d4f16e7b6b43be69f1e3ef960","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:tuna","repository":"ghcr.io/tuna-os/yellowfin","tag":"tuna"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:4335dd78aa9fbd5b24ce6f3f72b2efb71d52136d5cbc0c6b2fc55ad55d9feda6","engineRevision":null,"indexDigest":"sha256:81e393dc3870cb314f5669c256e77f538ef468ae69583f3a372c94a51f710713","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:3eb960e588d68d711297c8bc9481718d140c205d4f16e7b6b43be69f1e3ef960"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"tuna","hardwareScope":"generic","platform":"linux/amd64","variant":"yellowfin"},"targetKey":"yellowfin:tuna:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1666719911,"desktop":"xfce","digest":"sha256:c431dff97f05335eb707c855febc44c208a042ba5fc55966131f8346cfa8f449","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:xfce-hwe","repository":"ghcr.io/tuna-os/yellowfin","tag":"xfce-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:c9af6cfa8f447752fa24b82f948d72f98da40915b9d96f1bfe668b8e137e992e","engineRevision":null,"indexDigest":"sha256:1beff8ea0378956761c7aba01c6a2ffa0d3f72ea64ea5a800933209c1d9d46dd","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:c431dff97f05335eb707c855febc44c208a042ba5fc55966131f8346cfa8f449"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"yellowfin"},"targetKey":"yellowfin:xfce-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1667419634,"desktop":"xfce","digest":"sha256:56de14ca46d4befc945772d5ba06271138ba4457990682679ae73018eb10d173","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:xfce-hwe","repository":"ghcr.io/tuna-os/yellowfin","tag":"xfce-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:ea272f8a65084e53bacdae8a6dee1c4da6361964b1a5e894717962eaccfee03d","engineRevision":null,"indexDigest":"sha256:1beff8ea0378956761c7aba01c6a2ffa0d3f72ea64ea5a800933209c1d9d46dd","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:56de14ca46d4befc945772d5ba06271138ba4457990682679ae73018eb10d173"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"xfce-hwe","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"yellowfin"},"targetKey":"yellowfin:xfce-hwe:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2301223629,"desktop":"xfce","digest":"sha256:8908b18927d8ac3aeca44a1cc5bca137a697e0e66de0bea8b8c0bb76ed087f58","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:xfce-nvidia","repository":"ghcr.io/tuna-os/yellowfin","tag":"xfce-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"inherited-live-overlay-stale","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:fe204b460027575d45dafcecf2bde507890a11714111aa4efa99cd285c6d47c4","engineRevision":null,"indexDigest":"sha256:e5e8cad6b490c402d7f41003ff7da8b852a4f384f5a402ecd944c69d2724c7dc","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:8908b18927d8ac3aeca44a1cc5bca137a697e0e66de0bea8b8c0bb76ed087f58"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"yellowfin"},"targetKey":"yellowfin:xfce-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1670722572,"desktop":"xfce","digest":"sha256:f5efb2bcfee7355dd0870aad52396550f280d2d91eb16874a97e2c9e50eeae79","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:xfce","repository":"ghcr.io/tuna-os/yellowfin","tag":"xfce"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:359c3029bdd829b18b88927f3844bde37d4f4f6b7a1a8421801cd4c820d9437a","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":44803712242,"sha":"5823657f78d515f3ae5525c4a2b81ad42af9f78b","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-20T22:16:01Z","reason":null,"receiptDigest":"sha256:5ae36b52acf2a1559d70fbcddd4c740c69841839e6d76ccc49f4a8a7c2487eac","receiptImageDigest":"sha256:4f4c38d84666a18097c0b5d8cc2fe9829059d7ff23bf9da5f823ed3fd8beffc5","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:ec19283e4e43e8a9f6c75a4453c38860b8296da8bdd574f0bfff7dbdf192bbd8","engineRevision":"sha256:b7373922a826a803b410da2a7f8a6aaaa4a928cc09ebca363bef70074c590d1a","indexDigest":null,"installerRevision":"sha256:1333f2fb7c44f20be82cee46cbc23b0eebc19a8be7e3f31f7e8739036ff772a3","liveOverlayBaseDigest":"sha256:4f4c38d84666a18097c0b5d8cc2fe9829059d7ff23bf9da5f823ed3fd8beffc5","liveOverlayDigest":"sha256:1e58c332712d84e9eb80f8672e2303441c6e823696b64ebb68ac745cb8110ea5","platformManifestDigest":"sha256:4f4c38d84666a18097c0b5d8cc2fe9829059d7ff23bf9da5f823ed3fd8beffc5"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce","hardwareScope":"generic","platform":"linux/amd64","variant":"yellowfin"},"targetKey":"yellowfin:xfce:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1671217920,"desktop":"xfce","digest":"sha256:ea731a06445fb39c7a8d0c0f5b6809631d14bfb102d7be86824e71f5f2adb864","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:xfce","repository":"ghcr.io/tuna-os/yellowfin","tag":"xfce"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:2747076dca53a9d262a21908445cda38f76560190b6ff88aee92d02ee7186487","engineRevision":null,"indexDigest":"sha256:93127fa0c1385277a123cb443723871962121b3ccbb20ab0098584fc05f69a26","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:ea731a06445fb39c7a8d0c0f5b6809631d14bfb102d7be86824e71f5f2adb864"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"xfce","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"yellowfin"},"targetKey":"yellowfin:xfce:linux/amd64/v2"}]};

let catalogSnapshot = DEFAULT_CATALOG_SNAPSHOT;
let catalogSnapshotPromise = null;

// A catalog status is not sufficient evidence. This is a consumer-side minimum
// provenance gate; the producer must still validate the underlying strict receipt.
// Two shapes pass: a browser-profile claim, or a projection of a committed
// BrowserIsoQualificationReceipt/v1 (tunaOS generate-catalog-snapshot.py). The
// receipt has no browser profile; its producer run binds it to the browser
// route. A linux/arm64 entry may cite the linux/amd64 receipt of its flavor.
function catalogQualification(entry) {
  const q = entry?.qualification || { status: "unqualified", reason: "untested-snapshot" };
  if (q.status !== "qualified") return q;
  const ri = entry?.resolvedInputs || {};
  const digest = (v) => typeof v === "string" && /^sha256:[0-9a-f]{64}$/.test(v);
  const browser = q.browser || {};
  const positive = (v) => typeof v === "number" && Number.isFinite(v) && v > 0;
  const common = entry?.availability?.available === true &&
    [ri.platformManifestDigest, q.receiptDigest, q.isoDigest].every(digest) && q.buildOrigin === "browser" &&
    typeof q.qualifiedAt === "string" && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/.test(q.qualifiedAt) &&
    Number.isFinite(Date.parse(q.qualifiedAt)) && new Date(q.qualifiedAt).toISOString() === q.qualifiedAt.replace("Z", ".000Z");
  const pinned = [ri.liveOverlayDigest, ri.liveOverlayBaseDigest, ri.installerRevision, ri.engineRevision].every(digest) &&
    ri.liveOverlayBaseDigest === ri.platformManifestDigest;
  let complete;
  if (q.receiptSchema === "BrowserIsoQualificationReceipt/v1") {
    const p = q.producer || {};
    const run = (v) => Number.isSafeInteger(v) && v > 0;
    const platform = entry?.target?.platform;
    // An nvidia target inherits its sibling's receipt (tunaOS iso_delivery
    // `inherits`): the receipt proves the sibling's image, so the digest match
    // below does not apply; the target builds its own image on its own overlay
    // (`pinned` checks the overlay's base). inheritedFrom must be exactly the
    // same variant's non-nvidia sibling on linux/amd64.
    const parts = String(entry?.target?.flavor || "").split("-");
    const at = parts.indexOf("nvidia");
    const sibling = at < 0 ? "" : parts.filter((_, i) => i !== at).join("-");
    const inherits = "inheritedFrom" in q;
    const inheritsOk = inherits && platform === "linux/amd64" && sibling !== "" &&
      q.inheritedFrom === `${entry.target.variant}:${sibling}:linux/amd64`;
    // Receipts from before the move to the tuna-os/media-writer monorepo were
    // attested by tuna-os/iso-builder's ci.yml and stay valid.
    const producer = (p.repository === "tuna-os/media-writer" && p.workflow === ".github/workflows/iso-builder-ci.yml") ||
      (p.repository === "tuna-os/iso-builder" && p.workflow === ".github/workflows/ci.yml");
    complete = common && digest(q.receiptImageDigest) && q.receiptPlatform === "linux/amd64" &&
      (!inherits || inheritsOk) && producer &&
      p.ref === "refs/heads/main" && typeof p.sha === "string" && /^[0-9a-f]{40}$/.test(p.sha) &&
      run(p.runId) && run(p.runAttempt) &&
      (platform === "linux/amd64" ? pinned && (inherits || q.receiptImageDigest === ri.platformManifestDigest)
        : platform === "linux/arm64");
  } else {
    complete = common && pinned && digest(q.browserBuildReceiptDigest) &&
      typeof browser.name === "string" && browser.name.trim() !== "" &&
      !browser.name.trim().toLowerCase().startsWith("native") &&
      !["unknown", "none", "null", "n/a", "placeholder", "unspecified"].includes(browser.name.trim().toLowerCase()) &&
      typeof browser.version === "string" && /^[1-9][0-9]*(?:\.[0-9]+)*$/.test(browser.version.trim()) &&
      positive(browser.memory_gib) && positive(browser.free_disk_gib);
  }
  return complete ? q : { ...q, status: "unqualified", reason: "incomplete-qualification-provenance" };
}

// TEST-ONLY seam for the @full CI spec. A target the catalog marks unqualified
// may be built for diagnostics when the page was loaded with a grant installed
// by Playwright `addInitScript` (a JS global; no URL parameter, storage key or
// UI control can set it). The grant must name the exact image and, when given,
// platform of the operation. The build is labelled "diagnostic-unqualified",
// never becomes "qualified", and never receives a qualificationId.
function diagnosticUnqualifiedGrant(op) {
  if (globalThis.__TBOX_STRICT_OBSERVED__) return null;
  const g = globalThis.__TBOX_DIAGNOSTIC_UNQUALIFIED__;
  if (!g || g.kind !== "diagnostic-unqualified" || typeof g.image !== "string" || g.image === "") return null;
  if (!sameImageRef(op?.request?.image, g.image)) return null;
  if (g.platform !== undefined && op.request.target?.platform !== g.platform) return null;
  if (op.catalogEntry?.availability?.available !== true) return null;
  return g;
}

// The retained plain observation stays bounded to Skipjack GNOME. A both-mode
// run (plain then LUKS on the same retained ISO, the qualification-receipt
// route) may name one TunaOS linux/amd64 target. Either way the page labels
// the build not-assessed and sends no qualificationId.
const STRICT_OBSERVED_BOTH_IMAGE = /^tuna-os\/[a-z0-9]+(?:-[a-z0-9]+)*:[a-z0-9]+(?:[.-][a-z0-9]+)*$/;

function strictObservedGrant(op) {
  const g = globalThis.__TBOX_STRICT_OBSERVED__;
  if (globalThis.__TBOX_DIAGNOSTIC_UNQUALIFIED__ || !g || g.kind !== "strict-observed" ||
      g.route !== "retained-iso-roundtrip" || typeof g.image !== "string" ||
      !(g.installMode === "plain" ? g.image === "tuna-os/skipjack:gnome"
        : g.installMode === "both" && STRICT_OBSERVED_BOTH_IMAGE.test(g.image)) ||
      g.platform !== "linux/amd64" ||
      !sameImageRef(op?.request?.image, g.image) || op.request.target?.platform !== g.platform ||
      op.catalogEntry?.availability?.available !== true) return null;
  return g;
}

function loadCatalogSnapshot() {
  if (catalogSnapshotPromise) return catalogSnapshotPromise;
  catalogSnapshotPromise = fetch("catalog-snapshot.json", { tboxMetadataOnly: true })
    .then((r) => (r.ok ? r.json() : DEFAULT_CATALOG_SNAPSHOT))
    .then((doc) => {
      if (doc && doc.schemaVersion === 1 && doc.kind === "catalog-snapshot" && Array.isArray(doc.targets)) {
        catalogSnapshot = doc;
        refreshConfiguredChoices();
        renderEditions();
      }
      return catalogSnapshot;
    })
    .catch(() => catalogSnapshot);
  return catalogSnapshotPromise;
}

globalThis.tboxGetCatalogSnapshot = () => catalogSnapshot;
globalThis.tboxSetCatalogSnapshot = (doc) => {
  if (doc && doc.schemaVersion === 1 && doc.kind === "catalog-snapshot" && Array.isArray(doc.targets)) {
    catalogSnapshot = doc;
    catalogSnapshotPromise = Promise.resolve(doc);
    refreshConfiguredChoices();
    renderEditions();
    invalidateOperation("catalog-updated");
  }
  return catalogSnapshot;
};

// Configuration defaults are declarations, not installed app inventory.
const FLATPAK_DEFAULTS = Object.fromEntries(BUILDER_CONFIG.desktops.map(d => [d.id, d.default_flatpaks]));
const CURATED_SETS = BUILDER_CONFIG.curated_app_sets;

function parseCuratedSet(text) {
  const ids = [...text.matchAll(/^flatpak "([^"]+)"/gm)].map((m) => m[1]);
  for (const m of text.matchAll(/^\[Flatpak Preinstall ([^\]\s]+)\]([^[]*)/gm)) {
    if (!/^IsRuntime\s*=\s*true/im.test(m[2])) ids.push(m[1]);
  }
  return ids.filter((id) => validFlatpakId(id));
}

function curatedSetsFor(desktop) {
  return {
    matched: CURATED_SETS.filter((s) => s.desktops.includes(desktop)),
    other: CURATED_SETS.filter((s) => !s.desktops.includes(desktop)),
  };
}

function renderCuratedSets(desktop) {
  const sel = $("curatedset");
  if (!sel) return;
  const { matched, other } = curatedSetsFor(desktop);
  sel.innerHTML = "";
  const group = (label, sets) => {
    if (!sets.length) return;
    const g = document.createElement("optgroup");
    g.label = label;
    for (const s of sets) g.appendChild(new Option(s.label, s.id));
    sel.appendChild(g);
  };
  if (matched.length) {
    group(`For ${DESKTOPS[desktop]?.name || desktop}`, matched);
    group("Other desktops", other);
  } else {
    group("All sets", other);
  }
  const first = matched[0] || other[0];
  sel.value = first?.id || "";
  if ($("curated")) $("curated").disabled = !first;
}

async function loadCuratedSet() {
  const set = CURATED_SETS.find((s) => s.id === $("curatedset").value) || CURATED_SETS[0];
  if (!set) return;
  $("curated").disabled = true;
  try {
    const r = await fetch(set.url);
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const ids = parseCuratedSet(await r.text());
    for (const id of ids) fpAdd(id);
    log(`added ${ids.length} apps from the ${set.label} set`);
    syncOperationOptions();
    updateShare();
  } catch (e) {
    log("curated set fetch failed: " + e);
  } finally {
    $("curated").disabled = false;
  }
}

const $ = (id) => document.getElementById(id);

function askNotify() {
  if ("Notification" in window && Notification.permission === "default") {
    Notification.requestPermission().catch(() => {});
  }
}
function notify(title, body) {
  if (!("Notification" in window)) return;
  if (Notification.permission !== "granted" || !document.hidden) return;
  try { new Notification(title, { body, icon: "mark-192.png" }); } catch {}
}

// ── Flatpak checklist + Flathub search ──────────────────────────────────
const fpDefaults = globalThis.TboxFlatpakDefaults.create();
const fpItems = new Map(); // appId -> { checked, name, summary, icon, arches }
let fpSearchVersion = 0;
let fpSearchController = null;
let fpHits = [];

function fpMetadata(hit = {}) {
  let icon = "";
  try {
    const url = new URL(hit.icon);
    if (url.protocol === "https:" && ["dl.flathub.org", "flathub.org"].includes(url.hostname)
        && !url.username && !url.password) icon = url.href;
  } catch {}
  return {
    name: typeof hit.name === "string" ? hit.name : "",
    summary: typeof hit.summary === "string" ? hit.summary : "",
    icon,
    arches: Array.isArray(hit.arches) ? hit.arches.filter(a => typeof a === "string") : null,
  };
}

function fpAdd(id, name = "", checked = true, metadata = {}) {
  if (!fpItems.has(id)) fpItems.set(id, { checked, ...fpMetadata({ ...metadata, name }) });
  else {
    const item = fpItems.get(id);
    item.checked = checked;
    if (name) Object.assign(item, fpMetadata({ ...metadata, name }));
  }
  fpDefaults.edit(fpCollect());
  fpRender();
}

function fpCollect() {
  return [...fpItems.entries()].filter(([, v]) => v.checked).map(([k]) => k);
}

function fpCardContent(parent, id, item, selected) {
  const fallback = document.createElement("span");
  fallback.className = "app-icon app-icon-fallback";
  fallback.textContent = "▦";
  fallback.setAttribute("aria-hidden", "true");
  if (item.icon) {
    const img = document.createElement("img");
    img.className = "app-icon";
    img.alt = "";
    img.loading = "lazy";
    img.referrerPolicy = "no-referrer";
    img.src = item.icon;
    img.onerror = () => img.replaceWith(fallback);
    parent.appendChild(img);
  } else parent.appendChild(fallback);
  const copy = document.createElement("span");
  copy.className = "app-copy";
  for (const [tag, className, text] of [
    ["strong", "", item.name || id],
    ["span", "app-summary", item.summary || "App details have not been loaded."],
    ["small", "", `Flathub · ${id}`],
    ["span", "app-state", selected ? "Selected" : "Add app"],
  ]) {
    const el = document.createElement(tag);
    el.className = className;
    el.textContent = text;
    copy.appendChild(el);
  }
  const arch = currentPlatform() === "linux/arm64" ? "aarch64" : "x86_64";
  const availability = document.createElement("small");
  availability.textContent = item.arches
    ? (item.arches.includes(arch) ? `Listed for ${arch}` : `Not listed for ${arch}`)
    : "Computer compatibility not checked";
  copy.appendChild(availability);
  parent.appendChild(copy);
}

function fpRender() {
  const box = $("fplist");
  if (!box) return;
  box.innerHTML = "";
  for (const [id, v] of fpItems) {
    const label = document.createElement("label");
    label.className = "app-card";
    label.dataset.appId = id;
    const cb = Object.assign(document.createElement("input"), { type: "checkbox", checked: v.checked });
    cb.setAttribute("aria-label", `Include ${v.name || id}`);
    cb.onchange = () => {
      v.checked = cb.checked;
      fpDefaults.edit(fpCollect());
      label.querySelector(".app-state").textContent = v.checked ? "Selected" : "Not selected";
      fpUpdateCount(); fpRenderResults(); syncOperationOptions(); updateShare();
    };
    label.appendChild(cb);
    fpCardContent(label, id, v, v.checked);
    if (!v.checked) label.querySelector(".app-state").textContent = "Not selected";
    box.appendChild(label);
  }
  fpUpdateCount();
  fpRenderResults();
  syncOperationOptions();
  updateShare();
  if ($("apps-options")?.open) fpHydrateSelected();
}
const fpMetadataAttempted = new Set();
let fpHydrating = false;
async function fpHydrateSelected() {
  if (fpHydrating) return;
  fpHydrating = true;
  updateShim();
  const relay = SHIM;
  const worker = async () => {
    while ($("apps-options")?.open) {
      const id = [...fpItems.keys()].find(id => !fpItems.get(id).name && !fpMetadataAttempted.has(id));
      if (!id) break;
      fpMetadataAttempted.add(id);
      try {
        const r = await fetch(relay + "/flathub/search", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ query: id, filters: [] }),
        });
        if (!r.ok) continue;
        const data = await r.json();
        const hit = Array.isArray(data.hits) && data.hits.find(hit => hit && hit.app_id === id);
        if (!hit || !fpItems.has(id)) continue;
        Object.assign(fpItems.get(id), fpMetadata(hit));
        // Preserve focused checkbox nodes when metadata arrives.
        const label = [...$("fplist").children].find(el => el.dataset.appId === id);
        if (label) {
          for (const el of [...label.children].slice(1)) el.remove();
          const item = fpItems.get(id);
          label.querySelector("input").setAttribute("aria-label", `Include ${item.name || id}`);
          fpCardContent(label, id, item, item.checked);
          if (!item.checked) label.querySelector(".app-state").textContent = "Not selected";
        }
      } catch { /* Keep the ID and explicit unknown metadata state. */ }
    }
  };
  try { await Promise.all([worker(), worker(), worker()]); }
  finally { fpHydrating = false; }
}
function fpUpdateCount() {
  const count = fpCollect().length;
  if ($("fpcount")) $("fpcount").textContent = `${count} selected`;
  if ($("fpempty")) $("fpempty").hidden = fpItems.size > 0;
}
function fpRenderResults() {
  const box = $("fpresults");
  box.innerHTML = "";
  for (const hit of fpHits) {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "app-card";
    const selected = Boolean(fpItems.get(hit.app_id)?.checked);
    b.setAttribute("aria-pressed", String(selected));
    b.setAttribute("aria-label", `${selected ? "Remove" : "Add"} ${hit.name || hit.app_id}`);
    fpCardContent(b, hit.app_id, fpMetadata(hit), selected);
    b.onclick = () => {
      fpAdd(hit.app_id, hit.name, !selected, hit);
      // Keep the search and keyboard position so several apps can be chosen.
      [...box.children].find(el => el.dataset.appId === hit.app_id)?.focus();
    };
    b.dataset.appId = hit.app_id;
    box.appendChild(b);
  }
}

let fpTimer = null;
async function fpSearch(q) {
  const version = ++fpSearchVersion;
  fpSearchController?.abort();
  fpSearchController = new AbortController();
  updateShim();
  fpHits = [];
  fpRenderResults();
  if (!q || q.length < 3) {
    $("fpstatus").textContent = "Type at least 3 characters to search.";
    return;
  }
  $("fpstatus").textContent = "Searching Flathub…";
  try {
    const r = await fetch(SHIM + "/flathub/search", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ query: q, filters: [] }),
      signal: fpSearchController.signal,
    });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const d = await r.json();
    if (version !== fpSearchVersion || $("fpsearch").value.trim() !== q) return;
    fpHits = (Array.isArray(d.hits) ? d.hits : []).filter(hit =>
      hit && typeof hit.app_id === "string" && validFlatpakId(hit.app_id)).slice(0, 8);
    fpRenderResults();
    $("fpstatus").textContent = fpHits.length ? `${fpHits.length} app${fpHits.length === 1 ? "" : "s"} found. Choose apps to include.` : "No apps found. Try another name.";
  } catch (e) {
    if (version !== fpSearchVersion || e.name === "AbortError") return;
    $("fpstatus").textContent = "Flathub search is unavailable. Your selections are safe; try searching again later.";
  }
}
const log = (m) => {
  const el = $("log");
  if (!el) return;
  el.textContent += m + "\n";
  el.scrollTop = 1e9;
};

let facts = null;
let wasmReady = null;
let wasmNativeIntrospect = null;
let wasmNativeBuildIso = null;
let wasmNativeBuildIsoWithResult = null;

// System packages (remora) + custom repo/setup commands (extra_run).
const pkgItems = new Map();  // pkg -> {checked, summary}
const repoCmds = [];         // extra_run lines

function pkgAdd(id, summary = "") {
  if (!pkgItems.has(id)) pkgItems.set(id, { checked: true, summary });
  pkgRender();
}
function pkgRender() {
  const box = $("pkglist");
  if (!box) return;
  box.innerHTML = "";
  for (const [id, v] of pkgItems) {
    const label = document.createElement("label");
    const cb = Object.assign(document.createElement("input"), { type: "checkbox", checked: v.checked });
    cb.onchange = () => { v.checked = cb.checked; syncOperationOptions(); updateShare(); };
    label.appendChild(cb);
    const span = document.createElement("span");
    span.textContent = id;
    label.appendChild(span);
    box.appendChild(label);
  }
  syncOperationOptions();
  updateShare();
}
function pkgCollect() { return [...pkgItems].filter(([, v]) => v.checked).map(([k]) => k); }

let pkgTimer = null;
async function pkgSearch(q) {
  updateShim();
  const fam = facts?.repoFamily || "fedora";
  if (!q || q.length < 2) { $("pkgresults").innerHTML = ""; return; }
  try {
    const r = await fetch(`${SHIM}/pkgsearch?q=${encodeURIComponent(q)}&family=${fam}`);
    const hits = await r.json();
    const box = $("pkgresults");
    box.innerHTML = "";
    for (const h of hits) {
      if (pkgItems.has(h.pkg)) continue;
      const b = document.createElement("button");
      b.type = "button";
      b.append("+ ");
      const name = document.createElement("b");
      name.textContent = h.pkg;
      b.append(name);
      if (h.summary) b.append(" — " + h.summary.slice(0, 60));
      const avail = document.createElement("span");
      avail.className = h.available ? "avail" : "unavail";
      avail.textContent = h.available ? `✓ ${fam}` : `not in ${fam}`;
      b.append(avail);
      b.onclick = () => { pkgAdd(h.pkg, h.summary); $("pkgresults").innerHTML = ""; $("pkgsearch").value = ""; };
      box.appendChild(b);
    }
  } catch {
    $("pkgresults").innerHTML = "<span style='font-size:.8rem;color:var(--dim)'>package search unavailable</span>";
  }
}

function repoRender() {
  const box = $("repolist");
  if (!box) return;
  box.innerHTML = "";
  repoCmds.forEach((cmd, i) => {
    const label = document.createElement("label");
    const rm = Object.assign(document.createElement("button"), { type: "button", textContent: "✕" });
    rm.className = "secondary";
    rm.setAttribute("aria-label", `Remove setup command ${i + 1}`);
    rm.style.cssText = "padding:0 .4rem;font-size:.75rem";
    rm.onclick = () => { repoCmds.splice(i, 1); repoRender(); };
    label.appendChild(rm);
    const code = document.createElement("code");
    code.textContent = cmd;
    label.appendChild(code);
    box.appendChild(label);
  });
  syncOperationOptions();
  updateShare();
}
function addRepo() {
  const kind = $("repokind").value;
  const ref = $("reporef").value.trim();
  if (!ref) return;
  const error = $("repo-error");
  if (!$("repo-trust").checked) {
    error.textContent = "Confirm you trust this source and have reviewed the command before adding it.";
    $("repo-trust").focus(); return;
  }
  try { globalThis.TboxSetupSafety.assertPortable(ref); }
  catch (e) { error.textContent=e.message; $("reporef").focus(); return; }
  if (kind !== "raw" && !/^[A-Za-z0-9][A-Za-z0-9._:/+-]*$/.test(ref)) {
    error.textContent="Use a repository identifier without spaces or shell syntax.";
    $("reporef").focus(); return;
  }
  error.textContent="";
  let cmd;
  switch (kind) {
    case "copr": cmd = `dnf -y copr enable ${ref}`; break;
    case "ppa": cmd = `add-apt-repository -y ppa:${ref}`; break;
    case "obs": cmd = `zypper -n ar -f obs://${ref} ${ref.replace(/[:/]/g, "_")}`; break;
    default: cmd = ref;
  }
  repoCmds.push(cmd);
  $("repo-trust").checked=false;
  $("reporef").value = "";
  repoRender();
}

let wasmMemory = null;
globalThis.tboxWasmMB = () => (wasmMemory ? wasmMemory.buffer.byteLength / 1048576 : -1);

globalThis.tboxJsHeapMB = () => {
  if (typeof performance !== "undefined" && performance.memory && performance.memory.usedJSHeapSize) {
    return performance.memory.usedJSHeapSize / 1048576;
  }
  return -1;
};

// sha256 over the exact tbox.wasm bytes instantiated (a tee of the same
// response body). The engine cannot hash its own code, so this host
// measurement is what it records as engine_digest in live-source.json.
let wasmEngineDigest = null;

async function sha256Response(response) {
  const digest = await crypto.subtle.digest("SHA-256", await response.arrayBuffer());
  return "sha256:" + [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

function defaultLoadWasm() {
  if (wasmReady) return wasmReady;
  const go = new Go();
  wasmReady = fetch("tbox.wasm")
    .then((response) => {
      if (!response.ok) throw new Error(`tbox.wasm: HTTP ${response.status}`);
      const measured = sha256Response(response.clone());
      return Promise.all([WebAssembly.instantiateStreaming(response, go.importObject), measured]);
    })
    .then(([r, digest]) => {
      wasmEngineDigest = digest;
      wasmMemory = r.instance.exports.mem || go.mem || null;
      go.run(r.instance);
      wasmNativeIntrospect = globalThis.tboxIntrospect || null;
      wasmNativeBuildIso = globalThis.tboxBuildIso || null;
      wasmNativeBuildIsoWithResult = globalThis.tboxBuildIsoWithResult || null;
      observeEngineResets();
      log("engine loaded (tacklebox wasm)");
    });
  return wasmReady;
}
function loadWasm() {
  return defaultLoadWasm();
}
window.loadWasm = loadWasm;

let lastProgressAt = 0;
// Plain words for the engine's stages: the people reading them are waiting
// for a USB stick, not following the build.
globalThis.tboxOnProgress = (stage, i, n) => {
  const system = GUIDED && !manualImageMode ? BUILDER_CONFIG.brand.name : "the system";
  $("stage").textContent = {
    resolve: `Looking up ${system}…`,
    unpack: `Downloading ${system} (part ${i} of ${n})`,
    overlay: "Preparing the live system…",
    initrd: "Preparing the startup files…",
    erofs: "Packing the system into the ISO…",
    esp: "Adding the boot files…",
    iso: "Writing the ISO file…",
  }[stage] || stage;
  if (Number.isFinite(n) && n > 0 && Number.isFinite(i) && i >= 0) {
    $("bar").max = n; $("bar").value = i;
  } else $("bar").removeAttribute("value");
  lastProgressAt = Date.now();
};

// `purebuild` is its own Go program in the tacklebox module, not a `tacklebox`
// subcommand: `tacklebox purebuild` does not exist. `go run` fetches and runs it.
const PUREBUILD_COMMAND = "go run github.com/tuna-os/tacklebox/cmd/purebuild@latest --request build-request.json";
const PUREBUILD_STEPS = "Save build-request.json, then run the command in the same folder (needs Go 1.26 or newer and access to the image registry). The ISO is written to ./tunaos-pure.iso.";
const WASM32_LIMIT_MB = 4096;
const WASM_WARN_MB = 3400;
const WASM_WEDGED_MB = 3900;
const WEDGE_AFTER_MS = 120_000;
const JSHEAP_WARN_MB = 1024;

function watchEngineMemory() {
  let warned = false;
  let jsWarned = false;
  let done = false;
  lastProgressAt = Date.now();
  const timer = setInterval(() => {
    if (done) return;
    const mb = globalThis.tboxWasmMB();
    const jsMb = globalThis.tboxJsHeapMB();

    if (jsMb > 0) {
      log(`heartbeat: wasm=${Math.round(mb)}MB js=${Math.round(jsMb)}MB`);
    }

    if (mb > 0) {
      if (!warned && mb >= WASM_WARN_MB) {
        warned = true;
        log(`warning: engine memory ${Math.round(mb)} MB of a ~${WASM32_LIMIT_MB} MB hard limit — large images can exhaust it`);
      }
      if (mb >= WASM_WEDGED_MB && Date.now() - lastProgressAt > WEDGE_AFTER_MS) {
        done = true;
        clearInterval(timer);
        const msg = `Out of memory — this image is too large for the browser engine (used ${Math.round(mb)} MB of its ~${WASM32_LIMIT_MB} MB limit).`;
        $("stage").textContent = msg;
        log(`error: ${msg}`);
        log("the engine cannot recover from this — reload the page to start over.");
        log("tracking: https://github.com/tuna-os/tacklebox/issues/156");
        const op = currentOp || rebuildCurrentOperation("failed");
        clearBuildResult();
        op.state = "failed";
        op.ready = false;
        op.error = msg;
        if ($("build")) $("build").disabled = true;
        if ($("postcard")) $("postcard").classList.add("hidden");
        renderFallbackCard(op, `${msg} Build this exact target on your own machine instead.`);
        notify("ISO build failed", "Image too large for the browser engine");
        return;
      }
    }

    if (jsMb > 0 && !jsWarned && jsMb >= JSHEAP_WARN_MB) {
      jsWarned = true;
      log(`warning: JS heap ${Math.round(jsMb)} MB — the download path may be buffering in renderer memory (tuna-os/iso-builder#47)`);
    }
  }, 5_000);
  return () => { done = true; clearInterval(timer); };
}

// "tuna-os/x:y" → ghcr via shim; "quay.io/a/b:c" → that registry direct.
function parseImage(raw) {
  let s = raw.trim();
  if (!s.includes("/")) {
    s = "tuna-os/" + s;
  }
  const firstSeg = s.split("/")[0];
  if (firstSeg.includes(".") || firstSeg.includes(":")) {
    const host = firstSeg;
    const rest = s.slice(host.length + 1);
    if (host === "ghcr.io") return { registry: SHIM, image: rest };
    return { registry: "https://" + host, image: rest };
  }
  return { registry: SHIM, image: s };
}

// The default relay fronts ghcr.io and nothing else (worker/cors-shim.js
// UPSTREAM, matching the SHIM initializer above). A user-overridden relay
// fronts an unknown registry, so refs fetched through it stay hostless:
// the request must never assert a host it cannot prove. The engine accepts
// both forms for fetch/compare (tacklebox NormalizeImageRef) but ships
// request.image verbatim into media-input.json/recipe.json, from which the
// installer derives the bootc origin — a hostless request produced a
// hostless origin that failed the strict FQ comparison (tuna-os/tunaOS#3797).
const DEFAULT_RELAY = "https://relay.tunaos.org";
function canonicalInstallRef(rawInput, registry, image) {
  const raw = String(rawInput || "").trim();
  const firstSeg = raw.split("/")[0] || "";
  if (raw.includes("/") && (firstSeg.includes(".") || firstSeg.includes(":"))) return raw;
  if (registry === DEFAULT_RELAY) return "ghcr.io/" + image;
  return image;
}

// Engine contract: "ghcr.io/tuna-os/x:y" and "tuna-os/x:y" are the same
// image (tacklebox NormalizeImageRef). Request/grant comparisons use this
// so the canonical request form still matches short grant pins.
function sameImageRef(a, b) {
  const strip = (s) => String(s || "").trim().replace(/^ghcr\.io\//, "");
  return strip(a) === strip(b);
}

// ── Image picker & unified BuildRequest v1 operation state ───────────────
const GUIDED = BUILDER_CONFIG.schema_version === 2;
let guidedPicker = null, guidedModel = null, guidedError = null, manualImageMode = false, guidedSelectionIdentity = null;
const DESKTOPS = Object.fromEntries(BUILDER_CONFIG.desktops.map(d => {
  const presentation=BUILDER_CONFIG.selection?.facets.find(f=>f.id==="desktop")?.values.find(v=>v.id===d.id);
  return [d.id,{...d,name:presentation?.label || d.name || d.id,description:presentation?.description || d.description}];
}));
const DDI_CHANNELS = BUILDER_CONFIG.ddi_channels || [];
let selectedDdi = null;
let selectionWasExplicit = false;
let VARIANTS = globalThis.TboxBuilderConfig.variants(BUILDER_CONFIG, catalogSnapshot);

const NATIVE_V3_VARIANTS = new Set(["skipjack", "wahoo"]);
const VALID_PLATFORMS = new Set(["linux/amd64", "linux/amd64/v2", "linux/amd64/v3", "linux/arm64"]);

// linux/amd64 is the platform a qualification receipt covers. The Alma
// x86-64-v2 builds stay selectable by explicit choice.
function defaultPlatformForVariant() {
  return "linux/amd64";
}

// A platform the catalog publishes for the variant is kept as chosen. Otherwise
// an x86-64-v2 choice falls back to the plain amd64 build, which runs there too.
function normalizePlatformForVariant(variantId, platform) {
  const p = VALID_PLATFORMS.has(platform) ? platform : defaultPlatformForVariant(variantId);
  if (!variantId) return p;
  const published = Array.isArray(catalogSnapshot?.targets) &&
    catalogSnapshot.targets.some((e) => e?.target?.variant === variantId && e.target.platform === p);
  if (!published && p === "linux/amd64/v2") return "linux/amd64";
  return p;
}

function cpuBaselineForTarget(variantId, platform) {
  if (platform === "linux/arm64") return "armv8-a";
  if (platform === "linux/amd64/v2") return "x86-64-v2";
  if (platform === "linux/amd64/v3") return "x86-64-v3";
  if (NATIVE_V3_VARIANTS.has(variantId)) return "x86-64-v3";
  return "x86-64";
}

function hardwareScopeForFlavor(flavor) {
  const parts = String(flavor || "").split("-");
  if (parts.includes("asahi")) return "apple-silicon";
  if (parts.includes("t2")) return "apple-t2";
  return "generic";
}

function platformSlug(platform) {
  return String(platform || "linux/amd64").replace(/^linux\//, "").replace(/\//g, "-");
}

function currentPlatform() {
  const el = $("platform");
  const vid = $("variant")?.value || "";
  if (!el || !VALID_PLATFORMS.has(el.value)) {
    return defaultPlatformForVariant(vid.replace(/^ddi:/, ""));
  }
  return el.value;
}

function findCatalogEntry(variantId, flavorId, platform) {
  if (!catalogSnapshot || !Array.isArray(catalogSnapshot.targets)) return null;
  const normPlat = normalizePlatformForVariant(variantId, platform);
  const exactKey = `${variantId}:${flavorId}:${normPlat}`;
  for (const entry of catalogSnapshot.targets) {
    if (entry.targetKey === exactKey) return entry;
    if (
      entry.target &&
      entry.target.variant === variantId &&
      entry.target.flavor === flavorId &&
      entry.target.platform === normPlat
    ) {
      return entry;
    }
  }
  const ref = `ghcr.io/tuna-os/${variantId}:${flavorId}`;
  for (const entry of catalogSnapshot.targets) {
    if (entry.publication?.ref === ref && entry.target?.platform === normPlat) {
      return entry;
    }
  }
  return null;
}

function parseCuratedTunaRef(raw) {
  const s = String(raw || "").trim();
  if (!s || !s.includes(":")) return null;
  let stripped = s;
  if (stripped.startsWith("ghcr.io/")) stripped = stripped.slice("ghcr.io/".length);
  if (stripped.startsWith("tuna-os/")) stripped = stripped.slice("tuna-os/".length);
  else if (stripped.includes("/")) return null;
  const idx = stripped.lastIndexOf(":");
  if (idx <= 0 || idx === stripped.length - 1) return null;
  const variant = stripped.slice(0, idx);
  const flavor = stripped.slice(idx + 1);
  if (!/^[a-z0-9-]+$/.test(variant) || !/^[a-z0-9-]+$/.test(flavor)) return null;
  return { variant, flavor };
}

function deepFreeze(obj) {
  if (!obj || typeof obj !== "object" || Object.isFrozen(obj)) return obj;
  Object.freeze(obj);
  for (const key of Object.keys(obj)) {
    deepFreeze(obj[key]);
  }
  return obj;
}

let operationSeq = 0;
let currentOp = null;
let activeBusyPhase = null;
let buildResultRevision = 0;
const observedResetFunctions = new WeakSet();
const pendingEngineResets = new Set();

function clearBuildResult() {
  buildResultRevision++;
  if (currentOp) {
    currentOp.buildResult = null;
    currentOp.outputDelivery = null;
    currentOp.buildAttempt = null;
  }
  if ($("postcard")) $("postcard").classList.add("hidden");
}

function observeEngineResets() {
  for (const name of ["tboxReset", "tboxResetAsync"]) {
    const reset = globalThis[name];
    if (typeof reset !== "function" || observedResetFunctions.has(reset)) continue;
    const wrapped = function (...args) {
      const busyRejection = error => String(error) === "tacklebox operation already in progress" ||
        String(error) === "Error: tacklebox operation already in progress";
      let result;
      try { result = Reflect.apply(reset, this, args); }
      catch (error) {
        if (!busyRejection(error)) clearBuildResult();
        throw error;
      }
      if (!result || typeof result.then !== "function") {
        clearBuildResult();
        return result; // preserve the legacy synchronous null return
      }
      // Do not leave a completed receipt usable while an async reset is
      // unresolved. An active build has no public result; it waits below.
      if (currentOp?.state === "completed") clearBuildResult();
      const pending = Promise.resolve(result).then(value => {
        clearBuildResult();
        return value;
      }, error => {
        // Busy rejection changes no engine state. Cleanup failure means a
        // reset was accepted and cleared state, so it invalidates the result.
        if (!busyRejection(error)) clearBuildResult();
        throw error;
      });
      pendingEngineResets.add(pending);
      pending.then(() => pendingEngineResets.delete(pending), () => pendingEngineResets.delete(pending));
      return pending;
    };
    observedResetFunctions.add(wrapped);
    globalThis[name] = wrapped;
  }
}

function isOperationBusy() {
  return Boolean(activeBusyPhase);
}

function syncInspectAction() {
  $("introspect").disabled = BUILDER_CONFIG.preview_only || isOperationBusy() || (!$("image").value.trim() && !selectedDdi);
}
function setOperationBusy(busy, phase = null) {
  activeBusyPhase = busy ? (phase || "busy") : null;
  guidedPicker?.setBusy(busy);
  for (const id of ["variant", "platform", "image", "introspect", "clearcache", "experience"]) {
    const el = $(id);
    if (el) el.disabled = Boolean(busy) || (id === "introspect" && BUILDER_CONFIG.preview_only);
  }
  syncInspectAction();
  if ($("fpnone")) $("fpnone").disabled = Boolean(busy);
  if ($("fpdefaults-restore")) $("fpdefaults-restore").disabled = !fpCanRestore();
  const box = $("editions");
  if (box) {
    for (const btn of box.querySelectorAll("button.edition")) {
      btn.disabled = Boolean(busy);
    }
  }
}

function buildRequestFromForm(existingOp = null) {
  updateShim();
  const rawInput = ($("image")?.value || "").trim();
  const vSel = ($("variant")?.value || "").replace(/^ddi:/, "");
  const defaultRef = rawInput;
  const { registry, image } = parseImage(defaultRef);
  const installImage = canonicalInstallRef(defaultRef, registry, image);
  const label = (($("label")?.value || BUILDER_CONFIG.output.volume_label).toUpperCase().replace(/[^A-Z0-9_]/g, "_")) || BUILDER_CONFIG.output.volume_label;
  const flatpaks = fpCollect();
  const packages = pkgCollect();
  const extraRun = repoCmds.slice();

  const parsedTuna = parseCuratedTunaRef(defaultRef);
  const isBaseFlavor = Boolean(parsedTuna && (parsedTuna.flavor === "base" || parsedTuna.flavor.startsWith("base-")));
  const plat = parsedTuna
    ? normalizePlatformForVariant(parsedTuna.variant, currentPlatform())
    : currentPlatform();
  const catalogEntry = (parsedTuna && !isBaseFlavor)
    ? findCatalogEntry(parsedTuna.variant, parsedTuna.flavor, plat)
    : null;

  let customImage = true;
  let target = undefined;
  let resolvedInputs = undefined;
  let qualification = { status: "unqualified", reason: "custom-image-unqualified" };
  let qualificationId = "";
  let outputFilename = `${BUILDER_CONFIG.output.filename_prefix}-${(defaultRef.split("/").pop() || "image").replace(/[:/]/g, "-")}.iso`;

  if (catalogEntry) {
    customImage = false;
    target = {
      variant: catalogEntry.target.variant,
      flavor: catalogEntry.target.flavor,
      platform: catalogEntry.target.platform,
      cpuBaseline: catalogEntry.target.cpuBaseline || cpuBaselineForTarget(catalogEntry.target.variant, catalogEntry.target.platform),
      hardwareScope: catalogEntry.target.hardwareScope || hardwareScopeForFlavor(catalogEntry.target.flavor),
    };
    const ri = catalogEntry.resolvedInputs || {};
    resolvedInputs = {
      platformManifestDigest: ri.platformManifestDigest || "",
      indexDigest: ri.indexDigest || "",
      configDigest: ri.configDigest || "",
      liveOverlayDigest: ri.liveOverlayDigest || "",
      liveOverlayBaseDigest: ri.liveOverlayBaseDigest || "",
      installerRevision: ri.installerRevision || "",
      engineRevision: ri.engineRevision || "",
    };
    qualification = catalogQualification(catalogEntry);
    if (qualification.status === "qualified" && qualification.receiptDigest &&
        !strictObservedGrant({ request: { image, target }, catalogEntry })) {
      qualificationId = qualification.receiptDigest;
    }
    outputFilename = `${BUILDER_CONFIG.output.filename_prefix}-${target.variant}-${target.flavor}-${platformSlug(target.platform)}.iso`;
  } else if (existingOp?.resolvedDigest) {
    resolvedInputs = {
      platformManifestDigest: existingOp.resolvedDigest,
    };
  }

  const request = {
    schemaVersion: 1,
    kind: "build-request",
    customImage,
    image: installImage,
    registry,
    ...(target ? { target } : {}),
    ...(resolvedInputs ? { resolvedInputs } : {}),
    options: {
      label,
      packages,
      flatpaks,
      extraRun,
      outputFilename,
    },
    catalogVersion: catalogSnapshot?.snapshotDigest || "",
    ...(qualificationId ? { qualificationId } : {}),
  };

  return {
    request: deepFreeze(request),
    catalogEntry,
    qualification,
    platform: target ? target.platform : plat,
    rawImage: rawInput,
  };
}

function rebuildCurrentOperation(state = "idle") {
  clearBuildResult();
  const built = buildRequestFromForm();
  currentOp = {
    id: ++operationSeq,
    state,
    ready: false,
    inspectedVia: null,
    storageBlocked: false,
    error: null,
    buildResult: null,
    outputDelivery: null,
    buildAttempt: null,
    ...built,
  };
  globalThis.tboxCurrentOperation = currentOp;
  renderMediumCard();
  return currentOp;
}

function syncOperationOptions() {
  if (!currentOp) {
    rebuildCurrentOperation("idle");
    return currentOp;
  }
  const built = buildRequestFromForm(currentOp);
  if (JSON.stringify(currentOp.request) !== JSON.stringify(built.request)) clearBuildResult();
  currentOp.request = built.request;
  globalThis.tboxCurrentOperation = currentOp;
  if (!$("fallbackcard")?.classList.contains("hidden")) {
    renderFallbackCard(currentOp);
  }
  return currentOp;
}

function operationMatchesForm(op) {
  if (!op || !op.request) return false;
  const rawInput = ($("image")?.value || "").trim();
  if (!rawInput) return false;
  const { registry, image } = parseImage(rawInput);
  if (!sameImageRef(op.request.image, image) || op.request.registry !== registry) return false;
  const parsedTuna = parseCuratedTunaRef(rawInput);
  const wantPlat = parsedTuna
    ? normalizePlatformForVariant(parsedTuna.variant, currentPlatform())
    : currentPlatform();
  if (op.request.target?.platform && op.request.target.platform !== wantPlat) return false;
  if (op.platform && op.platform !== wantPlat) return false;
  return true;
}

function invalidateOperation(reason = "selection-changed") {
  if ($("fpdefaults-restore")) $("fpdefaults-restore").disabled = true;
  if ($("fpdefaults-status")) $("fpdefaults-status").textContent = "Your app choices were kept. Check this image before accepting its defaults.";
  facts = null;
  const wasReadyOrInspected = Boolean(currentOp && (currentOp.ready || currentOp.state !== "idle"));
  rebuildCurrentOperation("idle");
  if ($("build")) $("build").disabled = true;
  if ($("postcard")) $("postcard").classList.add("hidden");
  if ($("facts")) {
    $("facts").classList.add("hidden");
    $("facts").innerHTML = "";
  }
  if (wasReadyOrInspected && $("buildcard") && !$("buildcard").classList.contains("hidden")) {
    $("stage").textContent = "Selection changed — inspect image to continue.";
  }
  if (!$("fallbackcard")?.classList.contains("hidden")) {
    renderFallbackCard(currentOp);
  }
  return reason;
}

function renderFallbackCard(op = currentOp, reasonText = "") {
  const card = $("fallbackcard");
  if (!card) return;
  const activeOp = op || rebuildCurrentOperation("idle");
  const reqJson = JSON.stringify(activeOp.request, null, 2);
  const cmd = PUREBUILD_COMMAND;
  if ($("fallbackcmd")) $("fallbackcmd").textContent = cmd;
  if ($("fallbackjson")) $("fallbackjson").textContent = reqJson;
  if ($("fallbackreason")) {
    $("fallbackreason").textContent = reasonText
      ? `${reasonText} ${PUREBUILD_STEPS}`
      : `Build this exact target locally, without browser memory or storage limits. ${PUREBUILD_STEPS}`;
  }
  card.classList.remove("hidden");
}

globalThis.tboxGetBuildRequest = () => {
  if (!currentOp || !operationMatchesForm(currentOp)) {
    return buildRequestFromForm(currentOp).request;
  }
  syncOperationOptions();
  return currentOp.request;
};

globalThis.tboxExportBuildRequestJSON = (request = globalThis.tboxGetBuildRequest()) => {
  globalThis.TboxSetupSafety.assertPortable(request);
  return JSON.stringify(request, null, 2);
};

function renderFactsBadges(fObj, op) {
  const f = $("facts");
  if (!f) return;
  f.classList.remove("hidden");
  f.innerHTML = "";
  const add = (label, value, tail = "", cls = "badge") => {
    const b = document.createElement("span");
    b.className = cls;
    if (label) b.append(label);
    const strong = document.createElement("b");
    strong.textContent = String(value);
    b.append(strong);
    if (tail) b.append(tail);
    f.appendChild(b);
  };
  add("desktop ", fObj.desktop || "none", "", "badge de");
  add("kernel ", fObj.kernelVer || "none");
  add("systemd-boot ", fObj.hasSdBoot ? "in image" : "not shipped");
  if (fObj.pkgManager) add("packaging ", fObj.pkgManager);
  if (typeof fObj.fileCount === "number" && fObj.fileCount > 0) {
    add("", fObj.fileCount.toLocaleString(), " files");
  }
  if (typeof fObj.layerCount === "number" && fObj.layerCount > 0) {
    add("layers ", fObj.layerCount);
  }
  if (typeof fObj.compressedSize === "number" && fObj.compressedSize > 0) {
    add("size ", (fObj.compressedSize / 1e9).toFixed(2), " GB");
  }
  if (op?.request?.target?.platform) {
    add("platform ", op.request.target.platform, "", "badge platform");
  }
  if (op?.qualification?.status) {
    const st = op.qualification.status;
    const rsn = op.qualification.reason ? ` (${op.qualification.reason})` : "";
    add("status ", st, rsn, "badge status");
  }
  if (op?.request?.resolvedInputs?.platformManifestDigest) {
    add("digest ", op.request.resolvedInputs.platformManifestDigest.slice(0, 19) + "…", "", "badge digest");
  }
}

function fpCanRestore() {
  return !isOperationBusy() && Boolean(currentOp?.appsDefaultsChecked) && operationMatchesForm(currentOp)
    && fpDefaults.snapshot().target === `${$("image").value.trim()}|${currentPlatform()}`;
}

function fpApplyDefaultState(state) {
  if (!state.defaults) return;
  if (!state.pending) {
    fpItems.clear();
    for (const id of state.selected) fpItems.set(id, { checked: true, ...fpMetadata() });
    fpRender();
  }
  const status = $("fpdefaults-status");
  if (status) status.textContent = `Defaults from ${state.defaults.source}. ` +
    (state.pending ? "Your app choices were kept. Use the button to replace them with these defaults." : "You can customize this request list below.") +
    ` Suggested IDs: ${state.defaults.ids.join(", ") || "none"}.` +
    " Suggestions do not prove that apps are installed or resolve their remote and branch.";
  if ($("fpdefaults-restore")) {
    $("fpdefaults-restore").disabled = !fpCanRestore();
    $("fpdefaults-restore").textContent = state.defaults.source === "image inspection" ? "Use inspected suggestions" : "Use deployment suggestions";
  }
}

function applyDetectedDesktopAndPackaging(fObj) {
  const key = `${$("image").value.trim()}|${currentPlatform()}`;
  const defaults = globalThis.TboxFlatpakDefaults.suggestions(fObj, FLATPAK_DEFAULTS[fObj.desktop] || []);
  currentOp.appsDefaultsChecked = true;
  fpApplyDefaultState(fpDefaults.inspect(key, defaults));
  renderCuratedSets(fObj.desktop);
  if (fObj.pkgManager) {
    $("pkgsearch").placeholder = `Search packages (${fObj.pkgManager} · ${fObj.repoFamily})…`;
    const kinds = { fedora: "copr", debian: "ppa", opensuse: "obs" };
    if (kinds[fObj.repoFamily]) $("repokind").value = kinds[fObj.repoFamily];
  }
}

function inspectionStillCurrent(op) {
  if (currentOp !== op) return false;
  if (!operationMatchesForm(op)) {
    log("The selected image is no longer available or has changed. Choose an image again.");
    return false;
  }
  return true;
}

async function inspect() {
  if (BUILDER_CONFIG.preview_only) return;
  if (isOperationBusy()) return;
  if (GUIDED && !manualImageMode && !validGuidedSelection()) { log("Choose an available image from the catalog before checking it."); return; }
  selectedDdi = null; // inspecting an image ref is the OCI path
  updateShim();
  const raw = $("image").value.trim();
  if (!raw.includes(":")) { log("image must be <repo>:<tag>"); return; }
  askNotify();

  const parsedTuna = parseCuratedTunaRef(raw);
  if (parsedTuna && $("platform")) {
    const normPlat = normalizePlatformForVariant(parsedTuna.variant, $("platform").value);
    if ($("platform").value !== normPlat) $("platform").value = normPlat;
  }

  const op = rebuildCurrentOperation("inspecting");
  const releaseLease = globalThis.tboxLayerCache?.acquireBuildLease?.(`inspect-${op.id}`) || (() => {});
  setOperationBusy(true, "inspect");
  $("buildcard").classList.remove("hidden");
  $("postcard").classList.add("hidden");
  $("build").disabled = true;
  let stopWatch = () => {};
  try {
    if (navigator.storage?.persist) navigator.storage.persist().catch(() => {});
    if (navigator.storage?.estimate) {
      const { quota, usage } = await navigator.storage.estimate();
      log(`storage quota ≈ ${((quota - usage) / 1e9).toFixed(1)} GB free`);
    }
    const quotaStatus = await checkStorageQuota(op);
    if (!inspectionStillCurrent(op)) return;

    const hasTestStub =
      (typeof window.tboxIntrospect === "function" && window.tboxIntrospect !== wasmNativeIntrospect) ||
      (typeof window.loadWasm === "function" && window.loadWasm !== loadWasm);

    if (!hasTestStub) {
      await loadCatalogSnapshot();
      if ((GUIDED && !manualImageMode && !validGuidedSelection()) || $("image").value.trim() !== raw) throw new Error("The selected image is no longer available in this catalog. Choose an image again.");
      if (!inspectionStillCurrent(op)) return;
      const refreshed = buildRequestFromForm(op);
      Object.assign(op, refreshed);
    }

    if (!hasTestStub && op.catalogEntry) {
      globalThis.tboxLayerCache?.setPrefetchEnabled?.(false);
      const entry = op.catalogEntry;
      let qual = op.qualification || { status: "unqualified", reason: "untested-snapshot" };
      if (qual.status !== "qualified" && diagnosticUnqualifiedGrant(op)) {
        qual = { status: "diagnostic-unqualified", reason: qual.reason || qual.status, gate: qual.status };
        op.qualification = qual;
        log(`DIAGNOSTIC, UNQUALIFIED BUILD for ${op.request.image} (${op.request.target.platform}): catalog gate said ${qual.gate} (${qual.reason}); this result is not a qualification`);
      }
      if (strictObservedGrant(op)) {
        qual = { status: "not-assessed", reason: qual.reason || qual.status, gate: qual.status };
        op.qualification = qual;
        delete op.request.qualificationId;
        log(`STRICT OBSERVED BUILD for ${op.request.image} (${op.request.target.platform}): catalog gate said ${qual.gate} (${qual.reason}); qualification is not assessed`);
      }
      log(`inspecting ${op.request.image} (${op.request.target.platform}) from catalog snapshot ${String(op.request.catalogVersion).slice(0, 19)}…`);

      if (entry.availability?.available && entry.facts) {
        facts = { ...entry.facts };
        renderFactsBadges(facts, op);
        applyDetectedDesktopAndPackaging(facts);
        syncOperationOptions();
      } else {
        facts = {
          desktop: entry.facts?.desktop || entry.target?.flavor || "none",
          kernelVer: entry.facts?.kernelVer || "none",
          hasSdBoot: Boolean(entry.facts?.hasSdBoot),
          pkgManager: entry.facts?.pkgManager || "",
          repoFamily: entry.facts?.repoFamily || "",
          layerCount: entry.facts?.layerCount || 0,
          compressedSize: entry.facts?.compressedSize || 0,
        };
        renderFactsBadges(facts, op);
        applyDetectedDesktopAndPackaging(facts);
        syncOperationOptions();
      }

      if ((qual.status === "qualified" || qual.status === "diagnostic-unqualified" || strictObservedGrant(op)) && !quotaStatus.blocked) {
        op.state = "ready";
        op.ready = true;
        op.inspectedVia = "catalog";
        $("stage").textContent = qual.status === "qualified"
          ? "Image inspected — ready to build."
          : qual.status === "not-assessed"
            ? "Image inspected — ready to build (observed, not assessed)."
            : "Image inspected — ready to build (diagnostic, unqualified build).";
        notify("Image inspected", `${raw}: ${facts.desktop} desktop, ready to build`);
        $("build").disabled = false;
        renderFallbackCard(op);
      } else {
        op.state = "blocked";
        op.ready = false;
        op.storageBlocked = quotaStatus.blocked;
        $("build").disabled = true;
        const reason = quotaStatus.blocked
          ? `insufficient browser storage (${quotaStatus.freeGB.toFixed(1)} GB free)`
          : `${qual.status}${qual.reason ? ` (${qual.reason})` : ""}`;
        $("stage").textContent = `Browser build unavailable: ${reason} — use local fallback below.`;
        log(`browser build gated for ${op.request.image} (${op.request.target.platform}): ${reason}`);
        renderFallbackCard(op, `Browser build is gated for this target (${reason}). Run the exact pinned target locally:`);
      }
      // A pinned installer image replaces the legacy layer build for this
      // cell: the medium card below is the path, not Build ISO.
      if (op.ready && globalThis.TboxWriteMedium?.installerForEntry(op.catalogEntry)) {
        $("build").disabled = true;
        $("stage").textContent = "Image inspected — this cell ships a prepared installer image. Use Download the installer image below.";
        log(`installer medium pinned for ${op.request.image}: legacy build off`);
      }
      renderMediumCard();
      updateShare();
      return;
    }

    await window.loadWasm();
    stopWatch = watchEngineMemory();
    const { registry, image } = parseImage(raw);
    log(`inspecting ${image} via ${registry}`);
    if (!hasTestStub) {
      globalThis.tboxLayerCache?.setPrefetchEnabled?.(true);
    }
    const inspectedFacts = JSON.parse(await window.tboxIntrospect(image, registry, op.platform, op.request));
    if (!inspectionStillCurrent(op)) return;
    facts = inspectedFacts;
    renderFactsBadges(facts, op);
    applyDetectedDesktopAndPackaging(facts);
    syncOperationOptions();
    if (quotaStatus.blocked) {
      op.state = "blocked";
      op.ready = false;
      op.storageBlocked = true;
      $("stage").textContent = `Browser build unavailable: insufficient storage (${quotaStatus.freeGB.toFixed(1)} GB free) — use local fallback below.`;
      $("build").disabled = true;
      renderFallbackCard(op, `Insufficient browser storage (${quotaStatus.freeGB.toFixed(1)} GB free). Build this exact target on your own machine instead.`);
    } else {
      op.state = "ready";
      op.ready = true;
      op.inspectedVia = "wasm";
      $("stage").textContent = "Image inspected — ready to build.";
      notify("Image inspected", `${raw}: ${facts.desktop} desktop, ready to build`);
      $("build").disabled = false;
      renderFallbackCard(op);
    }
    updateShare();
  } catch (e) {
    if (!inspectionStillCurrent(op)) return;
    op.state = "failed";
    op.ready = false;
    op.error = String(e);
    log("error: " + e);
    if (/digest mismatch/.test(String(e))) log("a downloaded layer does not match its digest — clear it under Advanced → Clear downloaded layers, then try again");
    $("stage").textContent = "Inspect failed.";
    renderFallbackCard(op, `Inspect failed in browser (${String(e)}). You can still run the local fallback:`);
    notify("Inspect failed", String(e).slice(0, 120));
  } finally {
    stopWatch();
    releaseLease();
    setOperationBusy(false, "inspect");
    $("build").disabled = currentOp !== op || !operationMatchesForm(op) || !op.ready;
    showCacheSize();
  }
}

async function isoSink(name) {
  const autodl = new URLSearchParams(location.search).get("autodl");
  if (window.showSaveFilePicker && !autodl) {
    try {
      const h = await showSaveFilePicker({ suggestedName: name, types: [{ description: "ISO image", accept: { "application/x-iso9660-image": [".iso"] } }] });
      return { kind: "picker", w: await h.createWritable() };
    } catch (e) {
      if (e.name === "AbortError") return null;
      throw e;
    }
  }
  try {
    const root = await navigator.storage.getDirectory();
    const fh = await root.getFileHandle("tbox-download.iso", { create: true });
    const w = await fh.createWritable();
    return { kind: "opfs", w, fh };
  } catch (e) {
    if (e.name === "QuotaExceededError") {
      throw new Error("OPFS storage quota exceeded — the build needs more space than the browser allows. " +
        "Free up origin storage or use a Chromium-based browser.");
    }
    throw e;
  }
}

const MIN_FREE_GB = 9.5;
async function checkStorageQuota(op = currentOp) {
  if (!navigator.storage?.estimate) return { freeGB: null, blocked: false };
  try {
    const { quota, usage } = await navigator.storage.estimate();
    if (!Number.isFinite(quota) || !Number.isFinite(usage)) return { freeGB: null, blocked: false };
    const freeGB = (quota - usage) / 1e9;
    if (freeGB < MIN_FREE_GB) {
      log(`warning: only ${freeGB.toFixed(1)} GB free of ${(quota / 1e9).toFixed(1)} GB quota — some editions may not fit`);
      if (freeGB < 4.0) {
        log(`error: insufficient storage (${freeGB.toFixed(1)} GB free). Free space or use a Chromium-based browser that reports more quota.`);
        renderFallbackCard(op, `Insufficient browser storage (${freeGB.toFixed(1)} GB free). Use the local CLI fallback:`);
        return { freeGB, blocked: true };
      }
    }
    return { freeGB, blocked: false };
  } catch {
    return { freeGB: null, blocked: false };
  }
}

async function finishIsoSink(s, name) {
  await s.w.close();
  if (s.kind !== "opfs") return { kind: "picker", status: "stream-closed" };

  const f = await s.fh.getFile();

  if (window.showSaveFilePicker) {
    let h;
    try {
      h = await showSaveFilePicker({ suggestedName: name, types: [{ description: "ISO image", accept: { "application/x-iso9660-image": [".iso"] } }] });
    } catch (e) {
      // A cancelled save is not success. An unavailable picker (for example,
      // lost transient activation after a long build) can still download.
      if (e.name === "AbortError") throw e;
      log("save picker unavailable; starting browser download: " + e);
    }
    if (h) {
      const w = await h.createWritable();
      await f.stream().pipeTo(w);
      return { kind: "picker", status: "stream-closed" };
    }
  }

  const url = URL.createObjectURL(f);
  const a = Object.assign(document.createElement("a"), { href: url, download: name });
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 120_000);
  // The page cannot observe persistence of an <a download>. The diagnostic
  // collector independently saves and hashes its download before joining it.
  return { kind: "download", status: "initiated" };
}

function showDeliveryStatus(delivery, bytes, seconds) {
  const saved = delivery.kind === "picker" && delivery.status === "stream-closed";
  const title = saved ? "ISO saved" : "ISO created — download started";
  const detail = saved
    ? "The file writer closed successfully."
    : "Check your browser downloads and wait for the file to finish saving. This page cannot confirm that it was saved.";
  $("stage").textContent = `${title} — ${(bytes / 1e9).toFixed(2)} GB created in ${seconds}s. ${detail}`;
  $("delivery-status").textContent = detail;
  notify(title, detail);
}

// The installer medium (tuna-os/tunaOS#4905, ADR 0018): CI builds the medium
// once and publishes it as an OCI image on ghcr.io. Cells that carry a pin
// offer a download here instead of a build: no layer cache, no second copy,
// and no Customize — the desktop's fixed Flatpak set is baked in.
function currentInstaller() {
  const entry = currentOp?.catalogEntry;
  const forEntry = globalThis.TboxWriteMedium?.installerForEntry;
  return typeof forEntry === 'function' ? forEntry(entry) : null;
}

function renderMediumCard() {
  const card = $("mediumcard");
  if (!card || !card.classList) return;
  const installer = typeof currentInstaller === "function" ? currentInstaller() : null;
  // add/remove, not toggle: the test-only VM harness stubs classList with
  // add/remove/contains.
  if (installer) card.classList.remove("hidden");
  else card.classList.add("hidden");
  for (const id of ["apps-options", "advanced-options"]) {
    const section = $(id);
    if (section) section.hidden = Boolean(installer);
  }
  if (!installer) return;
  $("medium-pin").textContent = `Installer image ${installer.ref} · digest ${installer.manifestDigest} · ` +
    `sha256 ${installer.sha256} · ${(installer.sizeBytes / 1e9).toFixed(1)} GB · ` +
    `receipt ${installer.receiptDigest} · signed ${installer.cosignIdentity}. ` +
    `The tab verifies the digest and receipt before it saves.`;
  const leaves = typeof guidedModel !== "undefined" ? guidedModel?.leaves : null;
  const leaf = leaves?.find((l) => l.entry === currentOp?.catalogEntry);
  const desktop = leaf?.facets.desktop?.[0];
  const ids = (BUILDER_CONFIG.desktops.find((d) => d.id === desktop)?.default_flatpaks) || [];
  $("medium-flatpaks").textContent = ids.length
    ? `Fixed apps for this desktop: ${ids.join(", ")}. Add more from Flathub after you install. No app or setting here changes the image.`
    : "This desktop ships no extra apps. Add more from Flathub after you install.";
  if ($("build")) $("build").disabled = true;
  if ($("medium-download")) $("medium-download").disabled = isOperationBusy();
}

async function checkMediumStorage(installer) {
  if (!navigator.storage?.estimate) return { freeBytes: null, blocked: false };
  try {
    const { quota, usage } = await navigator.storage.estimate();
    if (!Number.isFinite(quota) || !Number.isFinite(usage)) return { freeBytes: null, blocked: false };
    const freeBytes = quota - usage;
    const need = installer.sizeBytes * (window.showSaveFilePicker ? 1 : 2);
    if (freeBytes < need) {
      const msg = `Only ${(freeBytes / 1e9).toFixed(1)} GB free; this image needs ${(need / 1e9).toFixed(1)} GB.`;
      $("medium-stage").textContent = msg;
      log(`error: insufficient storage for the installer image (${msg})`);
      return { freeBytes, blocked: true };
    }
    return { freeBytes, blocked: false };
  } catch {
    return { freeBytes: null, blocked: false };
  }
}

let mediumAbort = null;
async function mediumDownload() {
  if (BUILDER_CONFIG.preview_only) return;
  if (isOperationBusy()) return;
  const installer = currentInstaller();
  if (!installer) return;
  askNotify();
  setOperationBusy(true, "medium");
  renderMediumCard();
  if ($("medium-download")) $("medium-download").disabled = true;
  if ($("medium-cancel")) $("medium-cancel").disabled = false;
  if ($("medium-result")) $("medium-result").textContent = "";
  const name = globalThis.TboxWriteMedium.mediumFileName(installer);
  let s = null;
  try {
    await window.loadWasm();
    const quota = await checkMediumStorage(installer);
    if (quota.blocked) return;
    s = await isoSink(name);
    if (!s) { $("medium-stage").textContent = "Save cancelled."; return; }
    mediumAbort = async () => { await s?.w?.abort?.().catch(() => {}); };
    $("medium-stage").textContent = `Fetching ${installer.ref}…`;
    const t0 = performance.now();
    const receipt = await globalThis.TboxWriteMedium.writeInstallerImage({
      installer,
      write: (u8) => s.w.write(u8),
      onProgress: ({ stage, done, total }) => {
        $("medium-stage").textContent = stage === "verify" ? "Verifying the image…" : `Fetching ${installer.ref}…`;
        const barEl = $("medium-bar");
        if (barEl && Number.isFinite(done) && Number.isFinite(total) && total > 0) {
          barEl.max = total;
          barEl.value = done;
        } else if (barEl) {
          barEl.removeAttribute("value");
        }
      },
    });
    const outputDelivery = await finishIsoSink(s, name);
    s = null;
    const dt = ((performance.now() - t0) / 1000).toFixed(1);
    currentOp.mediumReceipt = Object.freeze({ ...receipt, ref: installer.ref });
    $("medium-stage").textContent = `Saved ${name} — ${(receipt.bytesWritten / 1e9).toFixed(2)} GB in ${dt}s.`;
    $("medium-result").textContent = `Installer digest ${receipt.installerDigest}, raw sha256 ${receipt.rawSha256}. ` +
      `This file boots as an ISO and also works with dd.` +
      (outputDelivery.kind === "picker" ? "" : " Check your browser downloads and wait for the file to finish saving.");
    log(`installer image written: ${receipt.bytesWritten} bytes, digest ${receipt.installerDigest}`);
    notify("Installer image saved", name);
  } catch (e) {
    if (s?.w?.abort) await s.w.abort().catch(() => {});
    if (e?.name === "AbortError") {
      $("medium-stage").textContent = "Save cancelled — no completed save confirmed.";
    } else {
      $("medium-stage").textContent = "Download failed.";
      $("medium-result").textContent = String(e?.message || e);
      log("error: " + e);
    }
    notify("Installer download failed", String(e).slice(0, 120));
  } finally {
    mediumAbort = null;
    setOperationBusy(false, "medium");
    renderMediumCard();
    showCacheSize();
  }
}

function prepareDdi(ch) {
  if (BUILDER_CONFIG.preview_only) return;
  if (isOperationBusy()) return;
  clearBuildResult();
  selectedDdi = ch;
  $("image").value = "";
  $("buildcard").classList.remove("hidden");
  $("postcard").classList.add("hidden");
  $("facts").classList.add("hidden");
  $("stage").textContent = `${ch.name} — DDI channel, no inspection needed. Ready to build.`;
  $("build").disabled = false;
  updateShare();
}

async function buildDdi(ch) {
  if (BUILDER_CONFIG.preview_only) return;
  if (isOperationBusy()) return;
  clearBuildResult();
  askNotify();
  const releaseLease = globalThis.tboxLayerCache?.acquireBuildLease?.(`ddi-${ch.id}`) || (() => {});
  setOperationBusy(true, "build");
  $("build").disabled = true;
  $("postcard").classList.add("hidden");
  const label = ($("label").value || ch.id.toUpperCase()).toUpperCase().replace(/[^A-Z0-9_]/g, "_");
  let stopWatch = () => {};
  let s = null;
  try {
    if (typeof tboxBuildDdiIso !== "function") {
      throw new Error("this engine build has no DDI support (tboxBuildDdiIso missing) — hard-refresh to load the current tbox.wasm");
    }
    await window.loadWasm();
    stopWatch = watchEngineMemory();
    log("fetching systemd-boot (static asset)…");
    const sb = await fetch("systemd-bootx64.efi");
    if (!sb.ok) throw new Error(`systemd-boot asset: ${sb.status}`);
    const sdboot = new Uint8Array(await sb.arrayBuffer());
    const base = `${SHIM}/ddi/${ch.id}`;
    log(`building from DDI channel ${ch.id} via ${base}`);
    const name = `${ch.id}-live.iso`;
    s = await isoSink(name);
    if (!s) {
      log("Build cancelled by user.");
      $("stage").textContent = "Build cancelled.";
      return;
    }
    const t0 = performance.now();
    const bytes = await tboxBuildDdiIso({ base, stem: ch.stem, label, sdboot }, (u8) => s.w.write(u8));
    const outputDelivery = await finishIsoSink(s, name);
    const dt = ((performance.now() - t0) / 1000).toFixed(1);
    showDeliveryStatus(outputDelivery, bytes, dt);
    log(`iso written: ${bytes} bytes`);
    $("postcard").classList.remove("hidden");
  } catch (e) {
    if (s?.w?.abort) {
      await s.w.abort().catch(() => {});
    }
    $("postcard").classList.add("hidden");
    log("error: " + e);
    if (/QuotaExceededError|quota exceeded/i.test(String(e))) {
      $("stage").textContent = "Build failed — this browser ran out of storage space.";
    } else if (e.name === "AbortError") {
      $("stage").textContent = "Save cancelled — no completed save confirmed. Your setup is preserved; retry when ready.";
    } else if (/download stalled/i.test(String(e))) {
      $("stage").textContent = "Build failed — the download stopped. Reload the page and try again; parts already downloaded are kept.";
    } else {
      $("stage").textContent = "Build failed.";
    }
    notify(e.name === "AbortError" ? "Save cancelled" : "ISO build failed", String(e).slice(0, 120));
  } finally {
    stopWatch();
    releaseLease();
    setOperationBusy(false, "build");
    $("build").disabled = false;
  }
}

// presetSink: a sink the caller opened earlier (quick-start.js asks for the
// save location while the click still counts as a user gesture).
async function build(presetSink = null) {
  if (BUILDER_CONFIG.preview_only) return;
  if (GUIDED && !manualImageMode && !validGuidedSelection()) { log("Choose and check an available catalog image before building."); return; }
  if (selectedDdi) return buildDdi(selectedDdi);
  if (isOperationBusy()) return;
  clearBuildResult();
  updateShim();
  askNotify();

  if (!currentOp || !currentOp.ready || !operationMatchesForm(currentOp)) {
    log("error: target selection changed or was not inspected — inspect the selected image before building");
    $("stage").textContent = "Inspect required before building.";
    $("build").disabled = true;
    return;
  }

  syncOperationOptions();
  const op = currentOp;
  const req = op.request;
  const releaseLease = globalThis.tboxLayerCache?.acquireBuildLease?.(`build-${op.id}`) || (() => {});
  setOperationBusy(true, "build");
  $("build").disabled = true;
  $("postcard").classList.add("hidden");
  op.state = "building";
  op.error = null;
  const resultRevision = buildResultRevision;
  op.buildAttempt = resultRevision;

  const label = req.options.label;
  let initrd = null;
  const iurl = $("initrdurl").value.trim();
  let stopWatch = () => {};
  let s = null;
  try {
    stopWatch = watchEngineMemory();
    if (iurl) {
      log("fetching tbox initramfs…");
      const r = await fetch(iurl);
      if (!r.ok) throw new Error(`initrd fetch: ${r.status}`);
      initrd = new Uint8Array(await r.arrayBuffer());
      log(`initramfs: ${(initrd.length / 1e6).toFixed(1)} MB`);
    } else {
      log("initramfs: auto (tbox overlay appended to the image's own initramfs)");
    }
    const name = req.options.outputFilename || `${BUILDER_CONFIG.output.filename_prefix}-${($("image").value.split("/").pop() || "image").replace(/[:]/g, "-")}.iso`;
    s = presetSink || await isoSink(name);
    if (!s) {
      op.state = "ready";
      log("Build cancelled by user.");
      $("stage").textContent = "Build cancelled.";
      return;
    }

    const hasBuildStub =
      (typeof window.tboxBuildIso === "function" && window.tboxBuildIso !== wasmNativeBuildIso) ||
      (typeof window.tboxBuildIsoWithResult === "function" && window.tboxBuildIsoWithResult !== wasmNativeBuildIsoWithResult);
    if (!hasBuildStub) {
      await window.loadWasm();
    }
    observeEngineResets();
    if (op.inspectedVia === "catalog") {
      globalThis.tboxLayerCache?.setPrefetchEnabled?.(true);
      if (typeof window.tboxIntrospect === "function") {
        log(`resolving and unpacking pinned target ${req.image} (${req.target?.platform || op.platform})…`);
        await window.tboxIntrospect(req);
        op.inspectedVia = "wasm";
      }
    }

    const t0 = performance.now();
    const flatpaks = req.options.flatpaks.slice();
    const packages = req.options.packages.slice();
    const extraRun = req.options.extraRun.slice();
    const withResult = typeof window.tboxBuildIsoWithResult === "function";
    const buildIso = withResult ? window.tboxBuildIsoWithResult : window.tboxBuildIso;
    const nativeBuild = buildIso === wasmNativeBuildIso || buildIso === wasmNativeBuildIsoWithResult;
    if (nativeBuild && !wasmEngineDigest) {
      throw new Error("loaded WASM digest unavailable; refusing receipt-less browser build");
    }
    let writtenBytes = 0;
    const result = await buildIso(
      // engineDigest only ever names the module this page instantiated; a
      // replaced build function is not that module.
      { label, initrd, flatpaks, packages, extraRun, request: req,
        ...(nativeBuild ? { engineDigest: wasmEngineDigest } : {}) },
      async (u8) => {
        if (!(u8 instanceof Uint8Array) || !Number.isSafeInteger(writtenBytes + u8.byteLength)) {
          throw new Error("invalid ISO sink byte count");
        }
        const size = u8.byteLength;
        await s.w.write(u8);
        writtenBytes += size;
      },
    );
    // Engine observations remain private until both engine output and the
    // browser save/close complete. Never backfill them from the BuildRequest.
    const pendingResult = withResult ? deepFreeze(tboxValidateBuildResult(result, writtenBytes)) : null;
    const bytes = withResult ? pendingResult.bytesWritten : result;
    if (!Number.isSafeInteger(bytes) || bytes <= 0 || bytes !== writtenBytes) {
      throw new Error("invalid ISO build byte count");
    }
    const outputDelivery = await finishIsoSink(s, name);
    while (pendingEngineResets.size) await Promise.allSettled([...pendingEngineResets]);
    if (currentOp !== op || resultRevision !== buildResultRevision || !operationMatchesForm(op)) {
      throw new Error("build selection changed before save completed");
    }
    op.state = "completed";
    op.buildResult = pendingResult;
    op.outputDelivery = deepFreeze(outputDelivery);
    const dt = ((performance.now() - t0) / 1000).toFixed(1);
    showDeliveryStatus(outputDelivery, bytes, dt);
    log(`iso written: ${bytes} bytes`);
    $("postcard").classList.remove("hidden");
  } catch (e) {
    if (s?.w?.abort) {
      await s.w.abort().catch(() => {});
    }
    clearBuildResult();
    op.buildResult = null;
    op.state = "failed";
    op.error = String(e);
    $("postcard").classList.add("hidden");
    log("error: " + e);
    if (/digest mismatch/.test(String(e))) log("a downloaded layer does not match its digest — clear it under Advanced → Clear downloaded layers, then try again");
    if (/QuotaExceededError|quota exceeded/i.test(String(e))) {
      $("stage").textContent = "Build failed — this browser ran out of storage space.";
    } else if (e.name === "AbortError") {
      $("stage").textContent = "Save cancelled — no completed save confirmed. Your setup is preserved; retry when ready.";
    } else if (/download stalled/i.test(String(e))) {
      $("stage").textContent = "Build failed — the download stopped. Reload the page and try again; parts already downloaded are kept.";
    } else if (/sink write/i.test(String(e))) {
      $("stage").textContent = "Build failed — the ISO file could not be saved. Check that the disk has space.";
    } else {
      $("stage").textContent = "Build failed.";
    }
    renderFallbackCard(op, `Browser build failed (${String(e)}). Build this exact target on your own machine instead.`);
    notify(e.name === "AbortError" ? "Save cancelled" : "ISO build failed", String(e).slice(0, 120));
  } finally {
    stopWatch();
    releaseLease();
    setOperationBusy(false, "build");
    $("build").disabled = !op.ready;
    showCacheSize();
  }
}

function updateShare() {
  updateShim();
  const p = new URLSearchParams();
  if(globalThis.TboxExperiences && globalThis.TboxExperiences.id!==globalThis.TboxExperiences.defaultId) p.set("experience",globalThis.TboxExperiences.id);
  if ($("image").value) p.set("image", $("image").value);
  const vid = ($("variant")?.value || "").replace(/^ddi:/, "");
  const plat = currentPlatform();
  if ($("image").value && plat !== defaultPlatformForVariant(vid)) {
    p.set("platform", plat);
  }
  const fl = fpCollect();
  if (fl.length || fpDefaults.snapshot().edited) p.set("flatpaks", fl.join(","));
  const pk = pkgCollect();
  if (pk.length) p.set("packages", pk.join(","));
  if ($("label").value && $("label").value !== BUILDER_CONFIG.output.volume_label) p.set("label", $("label").value);
  // Trust-sensitive overrides are intentionally not portable URL inputs.
  const qs = "?" + p.toString();
  $("share").textContent = qs;
  try {
    globalThis.TboxSetupSafety.assertPortable(Object.fromEntries(p));
    $("sharelink").href = location.origin + location.pathname + qs;
    $("copyshare").disabled=false;
  } catch (error) {
    $("share").textContent=error.message;
    $("sharelink").removeAttribute("href");
    $("copyshare").disabled=true;
  }
}

$("introspect").onclick = async () => {
  if (isOperationBusy()) return;
  const ddi = DDI_CHANNELS.find(c => `ddi:${c.id}` === $("variant").value);
  if (ddi && selectedDdi) prepareDdi(ddi);
  else await inspect();
  if (!$("buildcard").classList.contains("hidden")) {
    $("stage").focus();
  }
};
$("apps-options")?.addEventListener("toggle", () => {
  if ($("apps-options").open) {
    // A new visit to Apps is a bounded retry for metadata that was unavailable.
    for (const [id, item] of fpItems) if (!item.name) fpMetadataAttempted.delete(id);
    fpHydrateSelected();
  }
});
$("build").onclick = () => {
  const review = $("build-review");
  $("review-target").textContent = `${$("image").value || selectedDdi?.name || "Selected image"} · ${currentPlatform()}`;
  review.showModal();
  $("review-back").focus();
};
$("review-back").onclick = () => $("build-review").close();
$("review-create").onclick = () => { $("build-review").close(); build(); };
if ($("medium-download")) $("medium-download").onclick = () => { mediumDownload(); };
if ($("medium-cancel")) $("medium-cancel").onclick = async () => {
  if (!isOperationBusy()) return;
  $("medium-cancel").disabled = true;
  $("medium-stage").textContent = "Cancelling…";
  try { await mediumAbort?.(); } catch { /* the download reports the abort */ }
};
$("curated").onclick = loadCuratedSet;
renderCuratedSets(null);
$("addrepo").onclick = addRepo;
for (const id of ["reporef", "repokind"]) $(id).addEventListener("input", () => {
  $("repo-trust").checked=false; $("repo-error").textContent="";
});
$("pkgsearch").addEventListener("input", (e) => {
  clearTimeout(pkgTimer);
  pkgTimer = setTimeout(() => pkgSearch(e.target.value.trim()), 350);
});
$("copyshare").onclick = async () => {
  await navigator.clipboard.writeText($("sharelink").href);
  $("copyshare").textContent = "Copied!";
  setTimeout(() => ($("copyshare").textContent = "Copy"), 1500);
};
// Saves build-request.json (by default the selected image's request); throws
// when it cannot be exported. Also used by the one-click view
// (quick-start.js).
globalThis.tboxSaveBuildRequest = (request = globalThis.tboxGetBuildRequest()) => {
  const json = globalThis.tboxExportBuildRequestJSON(request);
  const blob = new Blob([json + "\n"], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const a = Object.assign(document.createElement("a"), { href: url, download: "build-request.json" });
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 30_000);
};
if ($("downloadrequest")) {
  $("downloadrequest").onclick = () => {
    try { globalThis.tboxSaveBuildRequest(); }
    catch(error) { $("export-error").textContent=error.message; return; }
    $("export-error").textContent="";
  };
}
if ($("copyfallback")) {
  $("copyfallback").onclick = async () => {
    try { globalThis.tboxExportBuildRequestJSON(); }
    catch(error) { $("export-error").textContent=error.message; return; }
    $("export-error").textContent="";
    const payload = `cat <<'EOF' > build-request.json\n${globalThis.tboxExportBuildRequestJSON()}\nEOF\n${PUREBUILD_COMMAND}`;
    await navigator.clipboard.writeText(payload);
    $("copyfallback").textContent = "Copied!";
    setTimeout(() => ($("copyfallback").textContent = "Copy command & request"), 1500);
  };
}
for (const id of ["label", "initrdurl"]) {
  $(id)?.addEventListener("input", () => {
    clearBuildResult();
    syncOperationOptions();
    updateShare();
  });
}
$("shimurl")?.addEventListener("input", () => {
  invalidateOperation("shim-changed");
  updateShare();
});
$("fpdefaults-restore")?.addEventListener("click", () => {
  if (!fpCanRestore()) return;
  fpApplyDefaultState(fpDefaults.restore());
});
$("fpnone")?.addEventListener("click", () => {
  if (isOperationBusy()) return;
  for (const item of fpItems.values()) item.checked = false;
  fpDefaults.edit([]);
  fpRender();
});
$("fpsearch").addEventListener("input", (e) => {
  clearTimeout(fpTimer);
  // Invalidate an in-flight response immediately, including the debounce interval.
  ++fpSearchVersion;
  fpSearchController?.abort();
  fpHits = [];
  fpRenderResults();
  fpTimer = setTimeout(() => fpSearch(e.target.value.trim()), 300);
});

function currentVariant() {
  return VARIANTS.find((v) => v.id === $("variant").value) || { id: "", name: "Custom image", des: [] };
}
function syncEditionSelection() {
  const box = $("editions");
  if (!box) return;
  const val = $("image").value.trim();
  const parsed = parseCuratedTunaRef(val);
  for (const el of box.children) {
    const matches = parsed
      ? parsed.variant === $("variant").value && parsed.flavor === el.dataset.de
      : val === `${$("variant").value}:${el.dataset.de}`;
    el.classList.toggle("selected", matches);
    el.setAttribute("aria-pressed", String(matches));
  }
  if ($("selection-summary")) $("selection-summary").textContent = val
    ? `${currentVariant().name} · ${$("platform").selectedOptions?.[0]?.textContent || currentPlatform()}`
    : "No image is selected. Choose a desktop or enter a custom image to continue.";
  syncInspectAction();
}
function validGuidedSelection() {
  if (guidedError || !guidedModel || !guidedPicker) return false;
  const leaf=guidedPicker.getSelection();
  return Boolean(leaf?.source.kind === "target" && leaf.selectable && leaf.entry?.publication.ref === $("image").value.trim() && leaf.entry.target.platform === currentPlatform());
}
function refreshGuidedPicker() {
  const container=$("guided-picker");
  if (!container || !document.querySelector) return;
  container.hidden=false;
  for(const id of ["editions","selection-summary","desktop-help"]) $(id).hidden=true;
  const custom=$("custom-image-options"),advanced=$("advanced-options");
  if(custom.parentElement!==advanced) advanced.appendChild(custom);
  if($("base-options").parentElement!==advanced) advanced.appendChild($("base-options"));
  $("choose-heading").textContent="Choose your image";
  try {
    const model=globalThis.TboxGuidedCatalog.createModel(globalThis.TBOX_GUIDED_CATALOG,catalogSnapshot,BUILDER_CONFIG,{
      flavorMetadata:globalThis.TBOX_FLAVOR_METADATA,
      isOffered:entry=>Boolean(entry.scheduled||entry.availability?.available),
    });
    guidedError=null; guidedModel=model;
    if(guidedPicker) guidedPicker.refresh(model);
    else guidedPicker=globalThis.TboxGuidedPicker.mount(container,{model,projectName:BUILDER_CONFIG.brand.name,simpleStart:!new URLSearchParams(location.search).has("image") && !new URLSearchParams(location.search).has("variant"),onSelection:(leaf,state)=>{
      if(isOperationBusy()) return;
      selectedDdi=null; manualImageMode=false; selectionWasExplicit=state.origin==="explicit";
      const previous=$("image").value;
      const identity=leaf?`${leaf.id}\n${leaf.evidenceKey}`:null;
      const changed=guidedSelectionIdentity!==identity;guidedSelectionIdentity=identity;
      if(leaf?.source.kind==="target" && leaf.selectable) {
        $("variant").value=leaf.entry.target.variant;
        $("platform").value=leaf.entry.target.platform;
        $("image").value=leaf.entry.publication.ref;
      } else $("image").value="";
      if(changed || previous!==$("image").value) invalidateOperation("guided-selection-changed");
      syncInspectAction(); updateShare();
    },qualification:entry=>({text:catalogQualification(entry).status==="qualified"?"Browser build verified":"Browser build not yet verified"})});
    globalThis.tboxQuickRefresh?.();
  } catch(error) {
    guidedError=error; guidedModel=null; guidedSelectionIdentity=null; $("image").value="";
    invalidateOperation("guided-catalog-unavailable");
    container.textContent="The image catalog is unavailable or does not match this deployment. Contact its maintainer.";
    container.setAttribute("role","alert"); syncInspectAction();
  }
}
function renderEditions() {
  if (GUIDED && manualImageMode) { $("editions").hidden=false; $("advanced-options").appendChild($("editions")); }
  if (GUIDED && !manualImageMode) { refreshGuidedPicker(); return; }
  const box = $("editions");
  if (!box) return;
  box.innerHTML = "";
  const ddi = DDI_CHANNELS.find((c) => `ddi:${c.id}` === $("variant").value);
  if (ddi) {
    const meta = DESKTOPS[ddi.desktop] || { name: "Headless" };
    const b = document.createElement("button");
    b.type = "button";
    b.className = "edition";
    b.dataset.de = ddi.desktop;
    b.textContent = meta.name;
    const caption = document.createElement("small"); caption.textContent = `${ddi.id} · DDI`; b.appendChild(caption);
    b.onclick = () => {
      if (isOperationBusy()) return;
      selectedDdi = ddi;
      $("image").value = "";
      invalidateOperation("ddi-selected");
      b.classList.add("selected");
      b.setAttribute("aria-pressed", "true");
      syncInspectAction();
      updateShare();
    };
    b.classList.toggle("selected", selectedDdi?.id === ddi.id);
    b.setAttribute("aria-pressed", String(selectedDdi?.id === ddi.id));
    if ($("selection-summary")) $("selection-summary").textContent = ddi.name;
    box.appendChild(b);
    syncInspectAction();
    return;
  }
  const v = currentVariant();
  const plat = normalizePlatformForVariant(v.id, currentPlatform());
  for (const de of v.des) {
    const meta = DESKTOPS[de] || { name: de };
    const entry = findCatalogEntry(v.id, de, plat);
    const qualStatus = catalogQualification(entry).status;
    const b = document.createElement("button");
    b.type = "button";
    b.className = "edition";
    b.dataset.de = de;
    b.dataset.platform = plat;
    b.dataset.status = qualStatus;
    const subLabel = qualStatus === "qualified" ? "Browser build verified" :
      qualStatus === "unsupported" ? "Browser build not supported" : "Browser build not yet verified";
    b.textContent = meta.name;
    const description=document.createElement("span"); description.className="desktop-description"; description.textContent=meta.description || "";
    const caption=document.createElement("small"); caption.textContent=subLabel;
    b.appendChild(description); b.appendChild(caption);
    b.onclick = () => {
      if (isOperationBusy()) return;
      selectedDdi = null;
      selectionWasExplicit = true;
      $("image").value = `${v.id}:${de}`;
      syncEditionSelection();
      invalidateOperation("edition-selected");
      updateShare();
    };
    box.appendChild(b);
  }
  syncEditionSelection();
}

function refreshConfiguredChoices() {
  const picker = $("variant");
  const previous = picker.value;
  VARIANTS = globalThis.TboxBuilderConfig.variants(BUILDER_CONFIG, catalogSnapshot);
  picker.innerHTML = "";
  for (const v of VARIANTS) {
    const o = document.createElement("option");
    o.value = v.id;
    o.textContent = v.name;
    $("variant").appendChild(o);
  }
  for (const c of DDI_CHANNELS) {
    const o = document.createElement("option");
    o.value = `ddi:${c.id}`;
    o.textContent = c.name;
    $("variant").appendChild(o);
  }
  if (previous && (VARIANTS.some(v => v.id === previous) || DDI_CHANNELS.some(c => `ddi:${c.id}` === previous))) picker.value = previous;
  else if (previous) { picker.value = ""; }
  const parsed = parseCuratedTunaRef($("image").value);
  if (GUIDED) return;
  if (parsed && previous) {
    const entry = findCatalogEntry(parsed.variant, parsed.flavor, currentPlatform());
    // Explicit platform choices may be unqualified/unscheduled but still have a
    // catalog record and exact local fallback. Automatic defaults still need admission.
    // An explicit ref also keeps a catalog flavor that is not a configured
    // desktop (gnome-hwe, gnome-nvidia): v1 desktops list only base DEs, and
    // clearing the field mid-inspect reads as "the selected image has changed".
    const offered = VARIANTS.some(v => v.id === parsed.variant && v.des.includes(parsed.flavor));
    if (!entry || (!selectionWasExplicit && !(entry.scheduled || entry.availability?.available)) || (!selectionWasExplicit && !offered)) {
      $("image").value = "";
    }
  }
}
refreshConfiguredChoices();
if ($("platform")) {
  $("platform").value = defaultPlatformForVariant($("variant").value);
  $("platform").addEventListener("change", () => {
    if (isOperationBusy()) return;
    selectionWasExplicit = true;
    if(GUIDED) { manualImageMode=true; guidedPicker?.suspend(); }
    renderEditions();
    invalidateOperation("platform-changed");
    fpRender();
    updateShare();
  });
}
$("variant").addEventListener("change", () => {
  if (isOperationBusy()) return;
  selectionWasExplicit = true;
  if(GUIDED) { manualImageMode=true; guidedPicker?.suspend(); }
  const vId = $("variant").value.replace(/^ddi:/, "");
  if ($("platform") && $("platform").value !== "linux/arm64") {
    $("platform").value = defaultPlatformForVariant(vId);
  }
  const previous = parseCuratedTunaRef($("image").value);
  if (!$("variant").value.startsWith("ddi:")) {
    selectedDdi = null;
    const variant = currentVariant();
    const flavor = variant.des.includes(previous?.flavor) ? previous.flavor : variant.des[0];
    $("image").value = `${variant.id}:${flavor}`;
  } else {
    selectedDdi = DDI_CHANNELS.find(c => `ddi:${c.id}` === $("variant").value);
    $("image").value = "";
  }
  renderEditions();
  fpRender();
  invalidateOperation("variant-changed");
  updateShare();
});
renderEditions();
$("image").addEventListener("input", () => {
  if (isOperationBusy()) return;
  selectionWasExplicit = true;
  if (GUIDED) { manualImageMode=true; guidedPicker?.suspend(); }
  if ($("image").value.trim()) selectedDdi = null;
  const parsed = parseCuratedTunaRef($("image").value);
  if (parsed && VARIANTS.some((v) => v.id === parsed.variant)) {
    if ($("variant").value !== parsed.variant) {
      $("variant").value = parsed.variant;
      if ($("platform") && $("platform").value !== "linux/arm64") {
        $("platform").value = defaultPlatformForVariant(parsed.variant);
      }
      renderEditions();
    }
  }
  syncEditionSelection();
  invalidateOperation("image-changed");
  updateShare();
});

function urlImageUsesDefaultRegistry(raw) {
  const s = raw.trim();
  if (!s.includes("/")) return true;
  const firstSeg = s.split("/")[0];
  if (!firstSeg.includes(".") && !firstSeg.includes(":")) return true;
  return firstSeg === "ghcr.io";
}

const SUPPLY_CHAIN_PARAMS = ["shim", "initrd"];
const URL_PACKAGE_NAME = /^[A-Za-z0-9][A-Za-z0-9._+-]*$/;

// Apply URL params.
function applyUrlParams(q) {
  const configured = BUILDER_CONFIG.default_selection;
  if (GUIDED) {
    // The validated guided default was already resolved; URL intent below is explicit.
  } else if (configured.kind === "image") {
    $("image").value=configured.image;
    $("platform").value=configured.platform;
    const custom=document.querySelector?.("#custom-image-options"); if(custom) custom.open=true;
  } else {
    const entry=findCatalogEntry(configured.variant,configured.flavor,configured.platform);
    const admitted=entry && (entry.scheduled || entry.availability?.available) && VARIANTS.find(v=>v.id===configured.variant && v.des.includes(configured.flavor));
    if(admitted) { $("variant").value=admitted.id; $("image").value=`${admitted.id}:${configured.flavor}`; $("platform").value=configured.platform; }
    else if($("selection-summary")) $("selection-summary").textContent="The configured default is not available in this catalog. Choose an image to continue.";
  }
  let imageRejected = false;
  const urlVariant = q.get("variant");
  const urlFlavor = q.get("flavor") || q.get("de");
  const urlPlatform = q.get("platform");

  if (urlVariant && VARIANTS.some((v) => v.id === urlVariant)) {
    selectionWasExplicit = true;
    $("variant").value = urlVariant;
    if ($("platform")) {
      $("platform").value = defaultPlatformForVariant(urlVariant);
    }
  }
  if (urlPlatform && VALID_PLATFORMS.has(urlPlatform) && $("platform")) {
    selectionWasExplicit = true;
    $("platform").value = urlPlatform;
  }
  if (q.get("image")) {
    if (urlImageUsesDefaultRegistry(q.get("image"))) {
      selectionWasExplicit = true;
      $("image").value = q.get("image");
    } else {
      imageRejected = true;
      $("image").value = "";
      log("Ignored ?image= from this link — it names a non-default registry, and supply-chain params are not applied from URLs (iso-builder#114, #167). Type it into the image field if that is intended.");
    }
  } else if (urlFlavor && /^[a-z0-9-]+$/.test(urlFlavor)) {
    selectionWasExplicit = true;
    const vId = $("variant").value.replace(/^ddi:/, "");
    $("image").value = `${vId}:${urlFlavor}`;
  }
  if (q.has("flatpaks")) fpDefaults.edit([]);
  if (q.get("flatpaks")) for (const id of q.get("flatpaks").split(",").filter(Boolean)) {
    if (validFlatpakId(id)) fpAdd(id);
    else log("Ignored ?flatpaks= entry from this link — not a Flatpak application id.");
  }
  if (q.get("packages")) for (const id of q.get("packages").split(",").filter(Boolean)) {
    if (URL_PACKAGE_NAME.test(id)) pkgAdd(id);
    else log("Ignored ?packages= entry from this link — not a package name.");
  }
  if (q.get("label")) $("label").value = q.get("label");
  if (SUPPLY_CHAIN_PARAMS.some((k) => q.get(k))) {
    log("Ignored ?shim=/?initrd= from this link — supply-chain params are not applied from URLs (iso-builder#114). Set them manually if intended.");
  }
  if(GUIDED && selectionWasExplicit) {
    manualImageMode=true; guidedPicker?.suspend();
    const advanced=document.querySelector?.("#advanced-options");if(advanced)advanced.open=true;
    const custom=document.querySelector?.("#custom-image-options");if(custom&&q.get("image"))custom.open=true;
  }
  const parsedImg = parseCuratedTunaRef($("image").value);
  if (parsedImg && VARIANTS.some((v) => v.id === parsedImg.variant)) {
    $("variant").value = parsedImg.variant;
    // A link that names no platform gets the variant's default, not whatever
    // the configured default selection left in the control.
    if ($("platform") && !urlPlatform) {
      $("platform").value = defaultPlatformForVariant(parsedImg.variant);
    }
  }
  renderEditions();
  syncEditionSelection();
  rebuildCurrentOperation("idle");
  updateShim();
  updateShare();

  const autorunAllowed =
    !BUILDER_CONFIG.preview_only && q.get("autorun") === "1" && !SUPPLY_CHAIN_PARAMS.some((k) => q.get(k)) && !imageRejected;
  if ($("image").value && autorunAllowed) inspect();
  const dch = DDI_CHANNELS.find((c) => c.id === q.get("ddi"));
  if (dch) {
    $("variant").value = `ddi:${dch.id}`;
    renderEditions();
    prepareDdi(dch);
    if (autorunAllowed) buildDdi(dch);
  }
}
// A plain ?image= link opens the one-click view on that image
// (index.html's TBOX_QUICK_IMAGE, quick-start.js) instead of this form;
// quick-start.js applies the parameters here when the image is not one it
// offers.
const QUICK_PRESELECT = GUIDED && !BUILDER_CONFIG.preview_only ? globalThis.TBOX_QUICK_IMAGE || null : null;
applyUrlParams(new URLSearchParams(QUICK_PRESELECT ? "" : location.search));
globalThis.tboxApplyUrlParams = () => applyUrlParams(new URLSearchParams(location.search));

loadCatalogSnapshot();

if (!window.showSaveFilePicker) {
  const note = $("browsernote");
  if (note) {
    note.textContent = "Note: Your browser does not support direct file saving (File System Access API). The ISO will be spooled inside browser storage first and then downloaded, which needs free disk space for two copies. For best results, use a Chromium-based browser (e.g. Chrome, Edge, Brave).";
    note.classList.remove("hidden");
  }
}

// ── Layer cache controls (iso-builder#191) ────────────────────────────────
async function showCacheSize() {
  if (!globalThis.tboxLayerCache) return;
  const { layers, bytes } = await tboxLayerCache.size().catch(() => ({ layers: 0, bytes: 0 }));
  $("cachestat").textContent = layers ? `${layers} layers, ${(bytes / 1e9).toFixed(2)} GB` : "empty";
}
$("clearcache").onclick = async () => {
  if (isOperationBusy() || globalThis.tboxLayerCache?.hasActiveLease?.()) {
    log("cannot clear downloaded layers while an operation is active");
    return;
  }
  $("clearcache").disabled = true;
  try {
    const res = await tboxLayerCache.clear();
    if (res && res.cleared === false) {
      log("cannot clear downloaded layers while an operation is active");
    } else {
      log("layer cache cleared");
    }
    await showCacheSize();
  } finally {
    $("clearcache").disabled = isOperationBusy();
  }
};
showCacheSize();

// Deliberate, tab-local recovery; never save arbitrary form values on change.
if (document.querySelector) {
  const planKey = `tbox-planning-v1:${globalThis.TboxExperiences.id}`;
  const planContext = () => {
    if (!guidedModel || !guidedPicker) throw new Error("Planning recovery needs the current guided catalog. Your setup has not changed.");
    return {model:guidedModel,experience:globalThis.TboxExperiences.id,catalog:globalThis.TboxGuidedCatalog,validFlatpakId};
  };
  const noOverrides = () => {
    if (manualImageMode || selectedDdi || repoCmds.length || $("initrdurl").value.trim() || ($("shimurl").value.trim() && $("shimurl").value.trim() !== "https://relay.tunaos.org")) {
      throw new Error("This setup has advanced values that cannot be saved or replaced by a planning draft. Keep your original configuration; clear those overrides explicitly before using recovery.");
    }
  };
  const planningAction = action => {
    if (isOperationBusy()) { $("plan-status").textContent="Finish the current operation before changing saved plans."; return; }
    try { action(); } catch(error) { $("plan-status").textContent=error.message; }
  };
  $("save-plan").onclick=()=>planningAction(()=>{
    noOverrides();const context=planContext();const state=guidedPicker.getState();
    const value={version:1,experience:context.experience,catalogId:guidedModel.catalogId,snapshotDigest:guidedModel.snapshotDigest,pathId:state.pathId,filters:state.filters,leafId:state.selectedLeafId,flatpaks:fpCollect(),packages:pkgCollect(),label:$("label").value};
    globalThis.TboxSetupDraft.validate(value,context);globalThis.TboxSetupSafety.assertPortable(value);
    sessionStorage.setItem(planKey,JSON.stringify(value));
    $("plan-status").textContent="Planning choices saved in this tab. Restore them after a refresh; no build or save result is stored.";
  });
  $("restore-plan").onclick=()=>planningAction(()=>{
    noOverrides();const text=sessionStorage.getItem(planKey);if(text===null)throw new Error("No saved plan in this tab.");
    const {value,state}=globalThis.TboxSetupDraft.parse(text,planContext());
    globalThis.TboxSetupSafety.assertPortable(value);
    guidedPicker.restoreValidatedState(state);
    fpItems.clear();for(const id of value.flatpaks)fpItems.set(id,{checked:true,...fpMetadata()});fpDefaults.edit(value.flatpaks);fpRender();
    pkgItems.clear();for(const id of value.packages)pkgItems.set(id,{checked:true,summary:""});pkgRender();
    $("label").value=value.label;
    invalidateOperation("planning-draft-restored");updateShare();
    $("plan-status").textContent="Planning choices restored. Review your target and any notices, then check the image again. Nothing has been built.";
  });
  $("forget-plan").onclick=()=>planningAction(()=>{
    sessionStorage.removeItem(planKey);$("plan-status").textContent="Saved plan forgotten. Your current form is unchanged.";
  });
  try {
    if(sessionStorage.getItem(planKey)!==null){$("planning-recovery").open=true;$("plan-status").textContent="A saved plan is available in this tab. Restore it explicitly or forget it; the current setup is unchanged.";}
  } catch { $("plan-status").textContent="Session storage is unavailable. Use the setup link for supported choices instead."; }
  $("choose-architecture").onclick=()=>{
    if(isOperationBusy())return;
    if(!guidedPicker||!guidedModel?.facetPresentation.platform){$("hardware-help-status").textContent="This experience does not offer an architecture question. Check its installation documentation before selecting an image.";return;}
    guidedPicker.openQuestion("platform");$("guided-picker").scrollIntoView({block:"start"});
  };
}
