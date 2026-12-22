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

const DEFAULT_CATALOG_SNAPSHOT = {"coverageDigest":"sha256:4ead0d02f9e0cfbd1c080e4f3d6c0db92ec383f0e3395ece172468a3512bae1c","generatedAt":"2026-12-16T01:32:44Z","kind":"catalog-snapshot","producerRevision":"tunaos.toml@d85db238f2c6738fe2493fcd4c380cc6a9fb2b67","schemaVersion":1,"snapshotDigest":"sha256:f88769b599fb07b72f17198a82e73e0ba938af59e1a76c659ddff6c8a9fa6503","targets":[{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1535034007,"desktop":"","digest":"sha256:76b14ecb35bd83300f2e84c4bffd0c1c9adc55a78d859ef39890fd225cb5cae6","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:base-hwe","repository":"ghcr.io/tuna-os/albacore","tag":"base-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:4603c18458888f35ddfebab684ef984857bf04e02117a45d0139203550c28e87","engineRevision":null,"indexDigest":"sha256:8264d1e993d6c3131aaf5d632e4fffeccf9efbd4802e4c2766aa64bcb0bdc796","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:76b14ecb35bd83300f2e84c4bffd0c1c9adc55a78d859ef39890fd225cb5cae6"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"albacore"},"targetKey":"albacore:base-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1529674412,"desktop":"","digest":"sha256:cd205909bb46a352e6f2eb623290bea88da0ebcf313226cf6794482acb81a4f3","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:base-hwe","repository":"ghcr.io/tuna-os/albacore","tag":"base-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:f4efa5243b2d69ad2306f794cfa351266a61bed4664927ff8490961bd55081dd","engineRevision":null,"indexDigest":"sha256:8264d1e993d6c3131aaf5d632e4fffeccf9efbd4802e4c2766aa64bcb0bdc796","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:cd205909bb46a352e6f2eb623290bea88da0ebcf313226cf6794482acb81a4f3"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"base-hwe","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"albacore"},"targetKey":"albacore:base-hwe:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1438894566,"desktop":"","digest":"sha256:cc1d42a78f7f77004fbd2155d1cd985064353db1bcaeb460dbc94309b4402ca8","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:base-hwe","repository":"ghcr.io/tuna-os/albacore","tag":"base-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:b50700fbab44efdc0f48535a5ffc647c33357c970bd1bf757483e3d9ccbb13b3","engineRevision":null,"indexDigest":"sha256:8264d1e993d6c3131aaf5d632e4fffeccf9efbd4802e4c2766aa64bcb0bdc796","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:cc1d42a78f7f77004fbd2155d1cd985064353db1bcaeb460dbc94309b4402ca8"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"base-hwe","hardwareScope":"generic","platform":"linux/arm64","variant":"albacore"},"targetKey":"albacore:base-hwe:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2171183538,"desktop":"","digest":"sha256:9629a8c78fda60cebaed06083bda4659ea7bf82d16a87a822806d666b4404376","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:base-nvidia","repository":"ghcr.io/tuna-os/albacore","tag":"base-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:67a567ef6b2e98c05f16dfdc9b0817748ccd333988e7c1ac649b55f21da49073","engineRevision":null,"indexDigest":"sha256:6e0987588ad17c91c3879635dc3d71f3709edc5ab824568a3aa5cecdee62ee42","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:9629a8c78fda60cebaed06083bda4659ea7bf82d16a87a822806d666b4404376"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"albacore"},"targetKey":"albacore:base-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1495655185,"desktop":"","digest":"sha256:dde50748d6306edf04f62158ba795d560b1f40ae0d4375829e85b7185acb0d61","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:base","repository":"ghcr.io/tuna-os/albacore","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:08092fd8066ebdc1886e3d9d0adac13b51a9d26a7f01d380ceb6e4aa4ce4a426","engineRevision":null,"indexDigest":"sha256:a5bc94cb82bf35ab785aac4dadfa71857edc93cde6f69ae0bc26570334f884c1","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:dde50748d6306edf04f62158ba795d560b1f40ae0d4375829e85b7185acb0d61"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base","hardwareScope":"generic","platform":"linux/amd64","variant":"albacore"},"targetKey":"albacore:base:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1494208620,"desktop":"","digest":"sha256:2760a59a662f37a515c885f9da8c516ed359ff0220d43d9d8d7677fc24b5ccde","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:base","repository":"ghcr.io/tuna-os/albacore","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:32102c6aaba3a974e740ed679c29102557583a0c2cb6bb2b49ab6f2cdfca53a6","engineRevision":null,"indexDigest":"sha256:a5bc94cb82bf35ab785aac4dadfa71857edc93cde6f69ae0bc26570334f884c1","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:2760a59a662f37a515c885f9da8c516ed359ff0220d43d9d8d7677fc24b5ccde"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"base","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"albacore"},"targetKey":"albacore:base:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1394920513,"desktop":"","digest":"sha256:5a812ea1a19905abf2da1ea9f0745da8a269dbd52594112a26de99e7ff8ff08e","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:base","repository":"ghcr.io/tuna-os/albacore","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:b089d6b1c1b20519ee385fc63aa32d1c7cb00964fe7de27ce5f87c8b9318bac4","engineRevision":null,"indexDigest":"sha256:a5bc94cb82bf35ab785aac4dadfa71857edc93cde6f69ae0bc26570334f884c1","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:5a812ea1a19905abf2da1ea9f0745da8a269dbd52594112a26de99e7ff8ff08e"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"base","hardwareScope":"generic","platform":"linux/arm64","variant":"albacore"},"targetKey":"albacore:base:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1976416849,"desktop":"cosmic","digest":"sha256:b8c1996577f3eb63d1fcfe0ee5060247c3c39d291becdbb5dfb05094d227c646","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:cosmic-hwe","repository":"ghcr.io/tuna-os/albacore","tag":"cosmic-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:27f91ef6652461752d1d11f13e9cdc42ab82d2e5075bb9c08f631f243c546747","engineRevision":null,"indexDigest":"sha256:fa1dac878f533ee0167e0bffd22b72a2815a4a4ffc08bb407437ec81649fc36c","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:b8c1996577f3eb63d1fcfe0ee5060247c3c39d291becdbb5dfb05094d227c646"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"cosmic-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"albacore"},"targetKey":"albacore:cosmic-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2613165083,"desktop":"cosmic","digest":"sha256:158dcf280dfb9420d51930147d2b25d4a75ae0d5ad3bdef61f58b8eec346fbe6","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:cosmic-nvidia","repository":"ghcr.io/tuna-os/albacore","tag":"cosmic-nvidia"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","inheritedFrom":"albacore:cosmic:linux/amd64","isoDigest":"sha256:994f789137166820e0e6bc0454d37ea185b920f502983a4985e12ec13e56bdaf","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43790912405,"sha":"699749353bfab186ac9f490d29755681fed8757a","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-16T04:16:14Z","reason":null,"receiptDigest":"sha256:563ed0f865c2fae50390c24cd398c540610496a2dc558460c4b1ab335353dd25","receiptImageDigest":"sha256:2f7cf514a53b7ed1b6a5006e8b83243bf9d9577f73d00792a2bafc646968a993","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:ef1000360e9fa64b9aac9f028883ab55a02b06182919a1e040683825641a280e","engineRevision":"sha256:53f9d21b2cbc2d87cfb012ce613f6e9b7e94374c80ca20ead678d2ecadedc550","indexDigest":"sha256:5a2bca8a8efeb36881f5b8958135a8f3fbfd92f54a44fbd9ea3f3fe63f888a8e","installerRevision":"sha256:2657f7ba97947edc1cbeeebb240a37c35e0bfc1a3b5945a31676954c0abed4ab","liveOverlayBaseDigest":"sha256:158dcf280dfb9420d51930147d2b25d4a75ae0d5ad3bdef61f58b8eec346fbe6","liveOverlayDigest":"sha256:59330489b5ef427452021a31de1a3569e7ae3f50b02306b0ea86136aec8b6861","platformManifestDigest":"sha256:158dcf280dfb9420d51930147d2b25d4a75ae0d5ad3bdef61f58b8eec346fbe6"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"cosmic-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"albacore"},"targetKey":"albacore:cosmic-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1976653631,"desktop":"cosmic","digest":"sha256:96483a33cf0a74fa6a242b7e00e9bc7b7059541e2d2ff5056d907dcf84f3d9b9","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:cosmic","repository":"ghcr.io/tuna-os/albacore","tag":"cosmic"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:994f789137166820e0e6bc0454d37ea185b920f502983a4985e12ec13e56bdaf","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43790912405,"sha":"699749353bfab186ac9f490d29755681fed8757a","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-16T04:16:14Z","reason":null,"receiptDigest":"sha256:563ed0f865c2fae50390c24cd398c540610496a2dc558460c4b1ab335353dd25","receiptImageDigest":"sha256:2f7cf514a53b7ed1b6a5006e8b83243bf9d9577f73d00792a2bafc646968a993","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:22b357aa9098f0372f76c9dcfd1e85187c0a4bce6de97d1f684fdbb646f02376","engineRevision":"sha256:53f9d21b2cbc2d87cfb012ce613f6e9b7e94374c80ca20ead678d2ecadedc550","indexDigest":"sha256:4809c95621b4ecb5f0e3b702bbce9fb9eeb64084256210e46d89aa61713f9c47","installerRevision":"sha256:2657f7ba97947edc1cbeeebb240a37c35e0bfc1a3b5945a31676954c0abed4ab","liveOverlayBaseDigest":"sha256:2f7cf514a53b7ed1b6a5006e8b83243bf9d9577f73d00792a2bafc646968a993","liveOverlayDigest":"sha256:ee3ee18e787ff6d1a731e4fd45efcf2674a24c46ccc2338b7840373c50e47ad7","platformManifestDigest":"sha256:2f7cf514a53b7ed1b6a5006e8b83243bf9d9577f73d00792a2bafc646968a993"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"cosmic","hardwareScope":"generic","platform":"linux/amd64","variant":"albacore"},"targetKey":"albacore:cosmic:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2382849845,"desktop":"gnome","digest":"sha256:a3adfa4dea0f438adfc130d15c027ac59bc88cc530882dbed0cdcee3a8f720ea","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:gnome-hwe","repository":"ghcr.io/tuna-os/albacore","tag":"gnome-hwe"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:ac338771766efd61aa9521318dd2f014def5fc6a77667ef0786de148bd0d1d0b","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43674618171,"sha":"ead4c817dde6c7bdd2f2efae7ca1f32bef168978","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-15T05:50:49Z","reason":null,"receiptDigest":"sha256:21ef419ab304b44b9d797b1a5c10ad91d8234af3b0323c77250db96538d730a1","receiptImageDigest":"sha256:2baebd1f49974e0f14aa23c6037c5e7bbb5445dcec216231aee8a44870906013","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:5e08c3d22a29458132848c9b0e444987ab1dc0784abda39dc17b9ffc0d968952","engineRevision":"sha256:53f9d21b2cbc2d87cfb012ce613f6e9b7e94374c80ca20ead678d2ecadedc550","indexDigest":"sha256:0567f3e45afa18ea6715b64825230bea65f1f727d03b75cf00ba59c70e905dee","installerRevision":"sha256:ff28c254d0f0c3fc303cdcd2d7cae1632a55e6f92f1f887c4c6f00559d82417b","liveOverlayBaseDigest":"sha256:2baebd1f49974e0f14aa23c6037c5e7bbb5445dcec216231aee8a44870906013","liveOverlayDigest":"sha256:10da8af7e92100bc9a25b5ac4963df12a93dbeccc39efb1275356080837415dc","platformManifestDigest":"sha256:2baebd1f49974e0f14aa23c6037c5e7bbb5445dcec216231aee8a44870906013"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"albacore"},"targetKey":"albacore:gnome-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2378875535,"desktop":"gnome","digest":"sha256:26af0eb534cba0e1e49e837fac3a77fc54b0292d0d1afb499905dbb0022bcbe3","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:gnome-hwe","repository":"ghcr.io/tuna-os/albacore","tag":"gnome-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:47aa0af8bbfbb1ef2bbdf442ab88222575af9af6d0b2856bb31442fde0433c8d","engineRevision":null,"indexDigest":"sha256:338fb2f2eba6fbf2eb1c2c6bd82e5be972a2cdf1364e8615707f06ed18347013","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:26af0eb534cba0e1e49e837fac3a77fc54b0292d0d1afb499905dbb0022bcbe3"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"gnome-hwe","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"albacore"},"targetKey":"albacore:gnome-hwe:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3018148670,"desktop":"gnome","digest":"sha256:f62c9054077327e2a887f1b1239b071241594b3ef8f43b3d4e58510ddc537a29","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:gnome-nvidia","repository":"ghcr.io/tuna-os/albacore","tag":"gnome-nvidia"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","inheritedFrom":"albacore:gnome:linux/amd64","isoDigest":"sha256:908220ccbbfba16476295fbc1b84adc2b095ed3c32514469953a8a59a322523c","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43670624774,"sha":"ead4c817dde6c7bdd2f2efae7ca1f32bef168978","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-15T04:38:54Z","reason":null,"receiptDigest":"sha256:a209a7af9028514c7163da046c37143c7f50ff7fbe3bb486036f7c9a800597e0","receiptImageDigest":"sha256:78f440ed6ac6646e2c9f957f1b808f642f18a4d3fdf3b48a74597c607c32585b","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:547bc2d1a919a916687cd2429231e4653dd2f161d96a219ff622d1f396992aea","engineRevision":"sha256:53f9d21b2cbc2d87cfb012ce613f6e9b7e94374c80ca20ead678d2ecadedc550","indexDigest":"sha256:e6d35ee0cd47390d2cc46c72c7012237c9dc55449cc44983489b0e526ab43cbc","installerRevision":"sha256:ff28c254d0f0c3fc303cdcd2d7cae1632a55e6f92f1f887c4c6f00559d82417b","liveOverlayBaseDigest":"sha256:f62c9054077327e2a887f1b1239b071241594b3ef8f43b3d4e58510ddc537a29","liveOverlayDigest":"sha256:fada10f1a8d17fe67c0fcfe288ffbe4b910d19fb4d37cc015e2121e8665f3c0f","platformManifestDigest":"sha256:f62c9054077327e2a887f1b1239b071241594b3ef8f43b3d4e58510ddc537a29"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"albacore"},"targetKey":"albacore:gnome-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2382991601,"desktop":"gnome","digest":"sha256:a6eeef1c3742d3fe1589559f2549d2cb7e85e1e0c8bed470279628d4bd4ff0c0","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:gnome","repository":"ghcr.io/tuna-os/albacore","tag":"gnome"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:908220ccbbfba16476295fbc1b84adc2b095ed3c32514469953a8a59a322523c","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43670624774,"sha":"ead4c817dde6c7bdd2f2efae7ca1f32bef168978","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-15T04:38:54Z","reason":null,"receiptDigest":"sha256:a209a7af9028514c7163da046c37143c7f50ff7fbe3bb486036f7c9a800597e0","receiptImageDigest":"sha256:78f440ed6ac6646e2c9f957f1b808f642f18a4d3fdf3b48a74597c607c32585b","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:f1aee71cefa0d8f6f12ae000ec9539f0bacaabb9f1eaf462a6e4cf0afc0f8e5f","engineRevision":"sha256:53f9d21b2cbc2d87cfb012ce613f6e9b7e94374c80ca20ead678d2ecadedc550","indexDigest":"sha256:e138e22fa4c36662fea3fa0faa0bb20de9adfb962f85eaeec73ddf2e8db2191f","installerRevision":"sha256:ff28c254d0f0c3fc303cdcd2d7cae1632a55e6f92f1f887c4c6f00559d82417b","liveOverlayBaseDigest":"sha256:78f440ed6ac6646e2c9f957f1b808f642f18a4d3fdf3b48a74597c607c32585b","liveOverlayDigest":"sha256:cc0c93a606729617215a6bc5e8326ae30c93bdeb7c3df7b7a2e86d5eaa8fb5a9","platformManifestDigest":"sha256:78f440ed6ac6646e2c9f957f1b808f642f18a4d3fdf3b48a74597c607c32585b"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome","hardwareScope":"generic","platform":"linux/amd64","variant":"albacore"},"targetKey":"albacore:gnome:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2379550602,"desktop":"gnome","digest":"sha256:0e3fd1653f89d63149f46784231fe95846589daf986f7c593c89d9b53144cbf8","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:gnome","repository":"ghcr.io/tuna-os/albacore","tag":"gnome"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:8cd0c961c76f8c463ac1205e2596fd3d13260b638bd5d0e5aaa2ed4ed7767ed0","engineRevision":null,"indexDigest":"sha256:8111a10dce89952b35eb265959c51c7b9fdca7b34b8dcd220d2aa7ee4e3ca031","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:0e3fd1653f89d63149f46784231fe95846589daf986f7c593c89d9b53144cbf8"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"gnome","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"albacore"},"targetKey":"albacore:gnome:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3041539472,"desktop":"kde","digest":"sha256:207d1dc6a2cef9d62a726f8cb4d22e32023a248144c2664a579e17f7ebe890ee","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:kde-hwe","repository":"ghcr.io/tuna-os/albacore","tag":"kde-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:5b7dd2dca4fa1962bf3d8114fd183c7de060110cb94b4031ca7b772565e743df","engineRevision":null,"indexDigest":"sha256:e51ba4ee2987b959a0d443cb5a2f6cab50c3a71ca9e8a728e8d31b97831e14b4","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:207d1dc6a2cef9d62a726f8cb4d22e32023a248144c2664a579e17f7ebe890ee"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"albacore"},"targetKey":"albacore:kde-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2376896329,"desktop":"kde","digest":"sha256:fbcbe242268e23f8c7b5ae5b9353e00c7f429634eaa83add09699ee090eb3298","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:kde-hwe","repository":"ghcr.io/tuna-os/albacore","tag":"kde-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:f21fe0c0215313b37cd8ab2ece6c7e59aca95cde86a089f9b79dc02a88e7807b","engineRevision":null,"indexDigest":"sha256:e51ba4ee2987b959a0d443cb5a2f6cab50c3a71ca9e8a728e8d31b97831e14b4","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:fbcbe242268e23f8c7b5ae5b9353e00c7f429634eaa83add09699ee090eb3298"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"kde-hwe","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"albacore"},"targetKey":"albacore:kde-hwe:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2916181220,"desktop":"kde","digest":"sha256:e5b223d8d04cb2ad8f0e1a22d659edb33edf796eb7d68850b919ec013bf03463","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:kde-hwe","repository":"ghcr.io/tuna-os/albacore","tag":"kde-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:481d621b85bb6b39f44cdda9d673b0b244ac41dc6ab1d92ee881a2b1cf224d68","engineRevision":null,"indexDigest":"sha256:e51ba4ee2987b959a0d443cb5a2f6cab50c3a71ca9e8a728e8d31b97831e14b4","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:e5b223d8d04cb2ad8f0e1a22d659edb33edf796eb7d68850b919ec013bf03463"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"kde-hwe","hardwareScope":"generic","platform":"linux/arm64","variant":"albacore"},"targetKey":"albacore:kde-hwe:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3676425852,"desktop":"kde","digest":"sha256:c900de867f4ae019633ad0142d2c4a5b31b7635d35eb96c205ddff21768969b9","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:kde-nvidia","repository":"ghcr.io/tuna-os/albacore","tag":"kde-nvidia"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","inheritedFrom":"albacore:kde:linux/amd64","isoDigest":"sha256:22a7439a9a160ba427891a9296357068b3e53e409f9e5e9025f3d20baa2d8682","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43818923838,"sha":"f717d34deeb325d2c850ba7db1d0ee526acfde4c","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-16T09:23:56Z","reason":null,"receiptDigest":"sha256:47708befd4adf6fc0b92522dbf4f8fe05b0cc206a75368533f77ed0a0ee204ec","receiptImageDigest":"sha256:0bb18acbd4bbf5c40a25581331b0c681ea0ca00569dd826ec72d8a9975ee6038","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:0ea52542f2f773833f0cf983f12eefaff111684b01c3b2c0397af27a8500cdbe","engineRevision":"sha256:53f9d21b2cbc2d87cfb012ce613f6e9b7e94374c80ca20ead678d2ecadedc550","indexDigest":"sha256:a49c71e83e86d0738f3a06950616f90ece5290a91fdd0c0d781bfad2bef22b69","installerRevision":"sha256:4c76e9ca635c52693ee432fffb17573fe05dd5bf7f136761c2749b6a57788a16","liveOverlayBaseDigest":"sha256:c900de867f4ae019633ad0142d2c4a5b31b7635d35eb96c205ddff21768969b9","liveOverlayDigest":"sha256:b5d2326cad1c61f5a74b74714d22fcd2ea6003291eaa71f43f6ad9f600f1ab98","platformManifestDigest":"sha256:c900de867f4ae019633ad0142d2c4a5b31b7635d35eb96c205ddff21768969b9"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"albacore"},"targetKey":"albacore:kde-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3042194718,"desktop":"kde","digest":"sha256:ef679f1764a4b59192889bf7cfff21e79a9014da38ebc11f6c37f27e4eded80d","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:kde","repository":"ghcr.io/tuna-os/albacore","tag":"kde"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:22a7439a9a160ba427891a9296357068b3e53e409f9e5e9025f3d20baa2d8682","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43818923838,"sha":"f717d34deeb325d2c850ba7db1d0ee526acfde4c","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-16T09:23:56Z","reason":null,"receiptDigest":"sha256:47708befd4adf6fc0b92522dbf4f8fe05b0cc206a75368533f77ed0a0ee204ec","receiptImageDigest":"sha256:0bb18acbd4bbf5c40a25581331b0c681ea0ca00569dd826ec72d8a9975ee6038","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:c6b1a0bb49837068e6e72622f33cc52898cef26e601f81810ad60dc22537160e","engineRevision":"sha256:53f9d21b2cbc2d87cfb012ce613f6e9b7e94374c80ca20ead678d2ecadedc550","indexDigest":"sha256:f97600885e4e26133f866841927d6f25a5f5a17917c192cf7deb9b82858fca7d","installerRevision":"sha256:4c76e9ca635c52693ee432fffb17573fe05dd5bf7f136761c2749b6a57788a16","liveOverlayBaseDigest":"sha256:0bb18acbd4bbf5c40a25581331b0c681ea0ca00569dd826ec72d8a9975ee6038","liveOverlayDigest":"sha256:bc3e70c5f49d54d79f6fcc9d8b0c6ceeab74595a0c3bd20cb81856292584813a","platformManifestDigest":"sha256:0bb18acbd4bbf5c40a25581331b0c681ea0ca00569dd826ec72d8a9975ee6038"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde","hardwareScope":"generic","platform":"linux/amd64","variant":"albacore"},"targetKey":"albacore:kde:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3036034006,"desktop":"kde","digest":"sha256:a456beae0e695e3574a33fd543f3c3b0cf5a03cc8d02ae95bb235272d4cfae0c","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:kde","repository":"ghcr.io/tuna-os/albacore","tag":"kde"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:5bb554155fcc39d5fa62bb72c647aa62d939262be9a2fb46c54147ade716dcea","engineRevision":null,"indexDigest":"sha256:580684edd1af43f9bd658c34541e3bbf6c5bd3b90b184e5a351657ebc64121df","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:a456beae0e695e3574a33fd543f3c3b0cf5a03cc8d02ae95bb235272d4cfae0c"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"kde","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"albacore"},"targetKey":"albacore:kde:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2917079630,"desktop":"kde","digest":"sha256:800ec056560790e012b623d78ff5b053bbcf32b5c7a2ef78c8825305a63c2005","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:kde","repository":"ghcr.io/tuna-os/albacore","tag":"kde"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:aab6425d14f972163a2487ea626bc033548a53706d4c802e117b56306cf5a006","engineRevision":null,"indexDigest":"sha256:580684edd1af43f9bd658c34541e3bbf6c5bd3b90b184e5a351657ebc64121df","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:800ec056560790e012b623d78ff5b053bbcf32b5c7a2ef78c8825305a63c2005"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"kde","hardwareScope":"generic","platform":"linux/arm64","variant":"albacore"},"targetKey":"albacore:kde:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1843347731,"desktop":"niri","digest":"sha256:90cbe87d28a6a05fd4fa304cdc8a2dffe41c6cad5d8f3a33e6867684e0c4b144","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:niri-hwe","repository":"ghcr.io/tuna-os/albacore","tag":"niri-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:d29d1568f2d4d3993b08e79e8465b30b7c456b532080e0c9d9a2a922487f0a43","engineRevision":null,"indexDigest":"sha256:38c69d174bad1a62380657afa4a1c1e70502284f7fb3610d2954bcc35b643200","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:90cbe87d28a6a05fd4fa304cdc8a2dffe41c6cad5d8f3a33e6867684e0c4b144"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"niri-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"albacore"},"targetKey":"albacore:niri-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1851927615,"desktop":"niri","digest":"sha256:2a222576737030b7990b0d417f8c279bae7a231f4e19f54913848b841e5ec29b","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:niri-hwe","repository":"ghcr.io/tuna-os/albacore","tag":"niri-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:b23614043308fb7cdabc2aa87b7814ae46fa0ee79a8c129fe8d62ab72cbb52ad","engineRevision":null,"indexDigest":"sha256:38c69d174bad1a62380657afa4a1c1e70502284f7fb3610d2954bcc35b643200","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:2a222576737030b7990b0d417f8c279bae7a231f4e19f54913848b841e5ec29b"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"niri-hwe","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"albacore"},"targetKey":"albacore:niri-hwe:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1734097909,"desktop":"niri","digest":"sha256:d94e284f293a1869667ae3680f073b6317a99f6d8deff03555afd17009db3cd9","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:niri-hwe","repository":"ghcr.io/tuna-os/albacore","tag":"niri-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:038241bc04603e3d9d75e33d346d87d556b5ad323e4f90d86803353b37a99a44","engineRevision":null,"indexDigest":"sha256:38c69d174bad1a62380657afa4a1c1e70502284f7fb3610d2954bcc35b643200","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:d94e284f293a1869667ae3680f073b6317a99f6d8deff03555afd17009db3cd9"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"niri-hwe","hardwareScope":"generic","platform":"linux/arm64","variant":"albacore"},"targetKey":"albacore:niri-hwe:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2478505032,"desktop":"niri","digest":"sha256:e33e4c5be364193944baf10bdbfa1430dc886f900f2d561bbe321a711e818805","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:niri-nvidia","repository":"ghcr.io/tuna-os/albacore","tag":"niri-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:605569c58e10f2c6ba6b0e424d8e8ac83ce3f3d753b4845e1ff166767b99a96a","engineRevision":null,"indexDigest":"sha256:7226565c360da47413d18ba09ca4c55da66a269974fc2093c6957511e8cef9d8","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:e33e4c5be364193944baf10bdbfa1430dc886f900f2d561bbe321a711e818805"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"niri-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"albacore"},"targetKey":"albacore:niri-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1843413453,"desktop":"niri","digest":"sha256:b6c95f600760c82c4e925a0f7aae0b552ac98d0fe61c85b14e34e0027cbf2b62","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:niri","repository":"ghcr.io/tuna-os/albacore","tag":"niri"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:d42b57d3abc42950e7c9041e5f448b1aad794456c23c079a5e1983fa1140715d","engineRevision":null,"indexDigest":"sha256:15451bf7f86817360f86e294a4b9af6f3e9b4b914be8748029ef25a6b0d91c99","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:b6c95f600760c82c4e925a0f7aae0b552ac98d0fe61c85b14e34e0027cbf2b62"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"niri","hardwareScope":"generic","platform":"linux/amd64","variant":"albacore"},"targetKey":"albacore:niri:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1852307647,"desktop":"niri","digest":"sha256:17d8e6c9f16fea8211a09aa4a139381740a988e8118592ea3f648bfcb21f6202","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:niri","repository":"ghcr.io/tuna-os/albacore","tag":"niri"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:6be150372de4cdcba0113927b547a3b7e79c54d66d4de1c30beb790deb7c7fce","engineRevision":null,"indexDigest":"sha256:15451bf7f86817360f86e294a4b9af6f3e9b4b914be8748029ef25a6b0d91c99","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:17d8e6c9f16fea8211a09aa4a139381740a988e8118592ea3f648bfcb21f6202"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"niri","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"albacore"},"targetKey":"albacore:niri:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1734986035,"desktop":"niri","digest":"sha256:f0277efdd9b18dcb68e40178b95edc74ef26db77902122e4dfc3058fb2c913cd","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:niri","repository":"ghcr.io/tuna-os/albacore","tag":"niri"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:044d9fd9ece1fbd4de03dbd7a27fd3e50feefed5770a70ae7370c7c77fbd1efc","engineRevision":null,"indexDigest":"sha256:15451bf7f86817360f86e294a4b9af6f3e9b4b914be8748029ef25a6b0d91c99","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:f0277efdd9b18dcb68e40178b95edc74ef26db77902122e4dfc3058fb2c913cd"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"niri","hardwareScope":"generic","platform":"linux/arm64","variant":"albacore"},"targetKey":"albacore:niri:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1780439568,"desktop":"tuna","digest":"sha256:9ed7708614b5ccc7c2f212705b549d7c508bad6f06282fa7b90c1d74b1f43e21","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:tuna","repository":"ghcr.io/tuna-os/albacore","tag":"tuna"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:fbdb8db576fcb1558ec689e4f8791fe49c7f00051356b2e4067c07e9f748fa9e","engineRevision":null,"indexDigest":"sha256:972174952446d84c04528e02400791bb6080a7cf0cc23dcc9a1eb4054b62f8ff","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:9ed7708614b5ccc7c2f212705b549d7c508bad6f06282fa7b90c1d74b1f43e21"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"tuna","hardwareScope":"generic","platform":"linux/amd64","variant":"albacore"},"targetKey":"albacore:tuna:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1638526769,"desktop":"xfce","digest":"sha256:728e2c4fa0e2b42ef2329c25dd155243192cc118c0cd13ee372def3e80e91acb","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:xfce-hwe","repository":"ghcr.io/tuna-os/albacore","tag":"xfce-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:0613cbc17c70e4f94e41413bd06533864885752e40bfe35ff1fb7df4d62ab68c","engineRevision":null,"indexDigest":"sha256:fa7ce020ef4682f2277c28e7e28c9399337410852ac6b7422ee92c789ad5273e","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:728e2c4fa0e2b42ef2329c25dd155243192cc118c0cd13ee372def3e80e91acb"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"albacore"},"targetKey":"albacore:xfce-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1639023327,"desktop":"xfce","digest":"sha256:7d26cf7a2a5208a3939efdfa8b11b78333cbc765f1582995a76f66b913e40b96","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:xfce-hwe","repository":"ghcr.io/tuna-os/albacore","tag":"xfce-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:8cf8592e80dc27ccf0eb285450c3b15ba803d61a6b033fddbe3c93ebaa86944b","engineRevision":null,"indexDigest":"sha256:fa7ce020ef4682f2277c28e7e28c9399337410852ac6b7422ee92c789ad5273e","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:7d26cf7a2a5208a3939efdfa8b11b78333cbc765f1582995a76f66b913e40b96"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"xfce-hwe","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"albacore"},"targetKey":"albacore:xfce-hwe:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2273795864,"desktop":"xfce","digest":"sha256:1c17761a2d3605855dc4cd01737cd60c21874a893d05d458af1cfc9212b40614","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:xfce-nvidia","repository":"ghcr.io/tuna-os/albacore","tag":"xfce-nvidia"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","inheritedFrom":"albacore:xfce:linux/amd64","isoDigest":"sha256:6aafcef679f0d4e158d1f407d9cf5ba41f1a40aaf828388f347feaf618033199","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":44803804116,"sha":"5823657f78d515f3ae5525c4a2b81ad42af9f78b","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-20T22:20:19Z","reason":null,"receiptDigest":"sha256:b21b080b0ea6ef07c63936f1724ea998d68eb34e8393b5e5d6469175b9ec28e0","receiptImageDigest":"sha256:7897c55383f514fd352590d6aab0d940f8ecd83970950e16d0ff8b63e6336727","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:6e377385cd08b393eeefd34fbd6228cc853134190c1455ae0e6b36ee14e89940","engineRevision":"sha256:b7373922a826a803b410da2a7f8a6aaaa4a928cc09ebca363bef70074c590d1a","indexDigest":"sha256:91a9e67021b577e94afffc99e2b3f99195407f2421bb3b48d6692a13f86bd8ba","installerRevision":"sha256:1333f2fb7c44f20be82cee46cbc23b0eebc19a8be7e3f31f7e8739036ff772a3","liveOverlayBaseDigest":"sha256:1c17761a2d3605855dc4cd01737cd60c21874a893d05d458af1cfc9212b40614","liveOverlayDigest":"sha256:f6ed6e4b230fed81845c951a84c6a4c6a09e10dbf89e69442e4ce6ce9d9fd333","platformManifestDigest":"sha256:1c17761a2d3605855dc4cd01737cd60c21874a893d05d458af1cfc9212b40614"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"albacore"},"targetKey":"albacore:xfce-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1639009128,"desktop":"xfce","digest":"sha256:8a97b91a5da462b796c3c3cb21a4032bf277304c4cb2c55fbdae43d0c634e5b5","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:xfce","repository":"ghcr.io/tuna-os/albacore","tag":"xfce"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:6aafcef679f0d4e158d1f407d9cf5ba41f1a40aaf828388f347feaf618033199","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":44803804116,"sha":"5823657f78d515f3ae5525c4a2b81ad42af9f78b","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-20T22:20:19Z","reason":null,"receiptDigest":"sha256:b21b080b0ea6ef07c63936f1724ea998d68eb34e8393b5e5d6469175b9ec28e0","receiptImageDigest":"sha256:7897c55383f514fd352590d6aab0d940f8ecd83970950e16d0ff8b63e6336727","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:55b1532eba01fbd1cc0f3f542a3262cd1d302d337f4b89bdc035f6ab1ee715af","engineRevision":"sha256:b7373922a826a803b410da2a7f8a6aaaa4a928cc09ebca363bef70074c590d1a","indexDigest":"sha256:3cb7b0ddd17c86fe455afc547b68419c9a3c42a398eb3d493cca2c8c0e0fcbbd","installerRevision":"sha256:1333f2fb7c44f20be82cee46cbc23b0eebc19a8be7e3f31f7e8739036ff772a3","liveOverlayBaseDigest":"sha256:7897c55383f514fd352590d6aab0d940f8ecd83970950e16d0ff8b63e6336727","liveOverlayDigest":"sha256:65f7a810dfdb68a2ddb1a778dde82b09b2ed3cb226bf91ae8c4e7336a2b0102d","platformManifestDigest":"sha256:7897c55383f514fd352590d6aab0d940f8ecd83970950e16d0ff8b63e6336727"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce","hardwareScope":"generic","platform":"linux/amd64","variant":"albacore"},"targetKey":"albacore:xfce:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1639599701,"desktop":"xfce","digest":"sha256:76babbd527876a81091f5df393ca02a4cebd896e2f91445b78bb383d8da2d400","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/albacore:xfce","repository":"ghcr.io/tuna-os/albacore","tag":"xfce"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:7402753ad13438bddd1da885a080aa7ec44531d482c08f1c6e9bf3d20a0da3dd","engineRevision":null,"indexDigest":"sha256:74ffc710d531fa5cb867d9cac3242c8fa2adf8e39b51f1984edd9d5caddef9a6","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:76babbd527876a81091f5df393ca02a4cebd896e2f91445b78bb383d8da2d400"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"xfce","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"albacore"},"targetKey":"albacore:xfce:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1987614348,"desktop":"","digest":"sha256:ab57f29812635fca84c5ec4d4f30dbefcf727cf35e734faadcace9e0d2156dd1","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:base-hwe-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"base-hwe-rawhide"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:269007339d80a3e3770f380c27585a5f7eea69defe304d8f418b3df695907a81","engineRevision":null,"indexDigest":"sha256:cb5db2db5cfdf62069c2f99ef8198b364fee8998a1169c970ec19285edbadd97","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:ab57f29812635fca84c5ec4d4f30dbefcf727cf35e734faadcace9e0d2156dd1"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:base-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1868740259,"desktop":"","digest":"sha256:86c06332c7e0a3cf0a0408445c97e4bc696e78e9572c5aeae85e6eaa82f85e69","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:base-hwe-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"base-hwe-rawhide"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:3ecee2ace5a797b196c98b17b1eba41f0480e8f828a3dbba3b2ee32d229e4ac7","engineRevision":null,"indexDigest":"sha256:cb5db2db5cfdf62069c2f99ef8198b364fee8998a1169c970ec19285edbadd97","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:86c06332c7e0a3cf0a0408445c97e4bc696e78e9572c5aeae85e6eaa82f85e69"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"base-hwe","hardwareScope":"generic","platform":"linux/arm64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:base-hwe:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2619546355,"desktop":"","digest":"sha256:5b5829ba9a1ce93c719acb90c3520494b14aac529597f529cd1272017b64469d","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:base-nvidia-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"base-nvidia-rawhide"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:a1becb8ea6d616e1155b3a327b275b22e2bd669f6b5b3651daf950c76220e114","engineRevision":null,"indexDigest":"sha256:129606f2e0e4d53c0c2730f25753196b20e068361cf3e7434616460a6249ddeb","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:5b5829ba9a1ce93c719acb90c3520494b14aac529597f529cd1272017b64469d"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:base-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1947475900,"desktop":"","digest":"sha256:612952631bd832d23a47bc52850884292768ab073fc1e7537028097129c092f3","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:base-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"base-rawhide"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:092933f1938f77ca7671bad518f5038c190e7685a2b0c298324ffa8220122488","engineRevision":null,"indexDigest":"sha256:7f857a243f08628a30711f6c7661e24bb885b9f94dae1d3154f66167e239032d","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:612952631bd832d23a47bc52850884292768ab073fc1e7537028097129c092f3"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:base:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1832391493,"desktop":"","digest":"sha256:0800ad1b8911eae4ecf4aca378df68c24f7af8f00fc388bdee2b0b2d88391a67","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:base-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"base-rawhide"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:f72f0c912d5e314ba50388cda0f6cda9eebe6916a231a7689e75b9a21ba5f8ab","engineRevision":null,"indexDigest":"sha256:7f857a243f08628a30711f6c7661e24bb885b9f94dae1d3154f66167e239032d","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:0800ad1b8911eae4ecf4aca378df68c24f7af8f00fc388bdee2b0b2d88391a67"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"base","hardwareScope":"generic","platform":"linux/arm64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:base:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3386116260,"desktop":"cosmic","digest":"sha256:a7e7caf955d2679e34c4b51ae699b76d8bfb00c273ce26284f3052573e6f6f7b","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:cosmic-nvidia-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"cosmic-nvidia-rawhide"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"inherited-live-overlay-stale","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:1e5a0c9b0a6539b1b493138a0d8f7a2c1543070621d6aa5e99161687da995e95","engineRevision":null,"indexDigest":"sha256:7687c19f3de40803fbd9f0ae419788faea31767e9cfb43ea04a0e5e481dcb093","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:a7e7caf955d2679e34c4b51ae699b76d8bfb00c273ce26284f3052573e6f6f7b"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"cosmic-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:cosmic-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2756181412,"desktop":"cosmic","digest":"sha256:8d04b03fe24654aa17818bdbb2dd08095e546a11ecc0fe27ddaf7aa1667add1a","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:cosmic-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"cosmic-rawhide"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:0e190bac2b9da8f640eef4b3df7a7baa021bf6873a2d307bd2f13937a6b2b23d","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43615891793,"sha":"540e99e4bb93c82ae2499cd3b22d33409981d5fd","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-14T18:31:17Z","reason":null,"receiptDigest":"sha256:fe24db882a1471a2b5712900a4d947b83957a0c071c59123f2863c8cb2cafb8a","receiptImageDigest":"sha256:c42ee0cf89ed043f1a3848ddc6edb0320afd9585e40f618900c209f672a8083b","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:ea713cd9435494054db53203d4813ec8016c079624491d1159836a19add9de50","engineRevision":"sha256:53f9d21b2cbc2d87cfb012ce613f6e9b7e94374c80ca20ead678d2ecadedc550","indexDigest":"sha256:9883f92a7a8d9ceee03698274473af629b1e0dc105ce54a2fbef3b5a73a7ee36","installerRevision":"sha256:4170e55bcf2ae01ec21ffd2c17a52228e4ffc779f6a4802a498fb3c78a06aa99","liveOverlayBaseDigest":"sha256:c42ee0cf89ed043f1a3848ddc6edb0320afd9585e40f618900c209f672a8083b","liveOverlayDigest":"sha256:0890e6d0fba7e7aac0fecf3120e302ab744ca8e1284664908e6c10f6d728d75e","platformManifestDigest":"sha256:c42ee0cf89ed043f1a3848ddc6edb0320afd9585e40f618900c209f672a8083b"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"cosmic","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:cosmic:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2617614611,"desktop":"cosmic","digest":"sha256:e718a02d338924e9527e22483f77a48acc571373a683176a27ee0dd1417a6c20","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:cosmic-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"cosmic-rawhide"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:7ef0d38ecb6f31cf00e1c2ec0064ffb9468af29f01ff4f648e0acd90c35fe83a","engineRevision":null,"indexDigest":"sha256:55562182ccc8ef432b8dde0600621c2df7f8946e4843208789b991dd6047be09","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:e718a02d338924e9527e22483f77a48acc571373a683176a27ee0dd1417a6c20"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"cosmic","hardwareScope":"generic","platform":"linux/arm64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:cosmic:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2697058410,"desktop":"gnome","digest":"sha256:43eba993942a8d1b27a821df6e5a26efae025a4ff769c43df895818abf0ad422","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:gnome-hwe-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"gnome-hwe-rawhide"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:f7cc330763aae7fbd34b4ed6de8a1cd6e4d32b23debaad2881cc6e21561499ea","engineRevision":null,"indexDigest":"sha256:bacfaf7270d99d5e9c19afbc664e85bb845400b04f6e161d812d9af63b04fa35","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:43eba993942a8d1b27a821df6e5a26efae025a4ff769c43df895818abf0ad422"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:gnome-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2565805766,"desktop":"gnome","digest":"sha256:fb5fc79b9daee633d4c1f43d72845322ed67f16707b1b0bdfa088409447e515d","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:gnome-hwe-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"gnome-hwe-rawhide"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:6e8197c20bd49c4bc346fdcf90fb3f9c0eeed7a0f72478ef7285975711209258","engineRevision":null,"indexDigest":"sha256:bacfaf7270d99d5e9c19afbc664e85bb845400b04f6e161d812d9af63b04fa35","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:fb5fc79b9daee633d4c1f43d72845322ed67f16707b1b0bdfa088409447e515d"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"gnome-hwe","hardwareScope":"generic","platform":"linux/arm64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:gnome-hwe:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3329824189,"desktop":"gnome","digest":"sha256:313a28e5425e7d62605d8034ed2a8c181920cc51d7d0a7699ca216885e1de4ab","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:gnome-nvidia-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"gnome-nvidia-rawhide"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"inherited-live-overlay-stale","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:0cdee9645b7b3a6677bf2ea42d8d3e0bc68f03a142d5fbb420fcb18ab363b896","engineRevision":null,"indexDigest":"sha256:152bc630dc872c7a7872bb72d292524148c32891325dbae488248d7e24cfdecb","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:313a28e5425e7d62605d8034ed2a8c181920cc51d7d0a7699ca216885e1de4ab"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:gnome-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2697235342,"desktop":"gnome","digest":"sha256:1acf8f0e04057087f9afca5a08526dc2cf1a3a616e2748e4c5933e8c39b2084f","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:gnome-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"gnome-rawhide"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:6f47af6c4f9b44216897505ea646e6526b4852c2499c408467438a444af3be58","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43584675354,"sha":"45ed4096c85058c31b209c5e454a3fb2961b49fe","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-14T11:48:51Z","reason":null,"receiptDigest":"sha256:888c426bba0656175af39b65062a248d6390fd29d56af18936e1359ec9497508","receiptImageDigest":"sha256:7acb965e3f090275692e96255a5ba9d2f180840879cfc484a2c8a149f6a20eac","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:fdd19167f3c54f54db509a9711fba31b4986a4578077fc7c27ab432bf0b9ff45","engineRevision":"sha256:c8009911f5b2e75ec33a40811dc047bf9545b91a604356f2b85631e1c323da9d","indexDigest":"sha256:9d0ac62c72b497eab5b42abf3fa26b663e3cef7076e7c3324927ce6957d30a89","installerRevision":"sha256:ff28c254d0f0c3fc303cdcd2d7cae1632a55e6f92f1f887c4c6f00559d82417b","liveOverlayBaseDigest":"sha256:7acb965e3f090275692e96255a5ba9d2f180840879cfc484a2c8a149f6a20eac","liveOverlayDigest":"sha256:b065a066dabb8790602a9ee70e7c7fd99b311354e7f6592c7a13b0de630479d2","platformManifestDigest":"sha256:7acb965e3f090275692e96255a5ba9d2f180840879cfc484a2c8a149f6a20eac"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:gnome:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2565557347,"desktop":"gnome","digest":"sha256:d1124448f56d3438b96e584b7aac3b8a0085430f12ca042331cabf8a3342405a","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:gnome-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"gnome-rawhide"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:94a4125dd5ae2dccfb738663bb8d0323cd4898ffecc6bb631ac6df6dd776f2d7","engineRevision":null,"indexDigest":"sha256:d912ce6411b7292cbdf444271fc2bfaff01dc0b074f574f865b6a45a16e8c1a1","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:d1124448f56d3438b96e584b7aac3b8a0085430f12ca042331cabf8a3342405a"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"gnome","hardwareScope":"generic","platform":"linux/arm64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:gnome:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3988124705,"desktop":"kde","digest":"sha256:532c2eb2c2ddf95277b61dbbd21bad7b9c2da45de22fba37632768b981522e3c","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:kde-nvidia-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"kde-nvidia-rawhide"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"inherited-live-overlay-stale","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:241d4d78b8c55984c74405c3629f47bdfec120b839492d147ab1fdad1791cd39","engineRevision":null,"indexDigest":"sha256:e57c9c4568a26775ecdb908b25f567b35f1ecf9b618285bda98879fda0f9aa2d","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:532c2eb2c2ddf95277b61dbbd21bad7b9c2da45de22fba37632768b981522e3c"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:kde-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3355405824,"desktop":"kde","digest":"sha256:00a5b647a6a4af7a522ce3bb2aae479f422bddcb8b329f3d2a8929367cf2a0ed","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:kde-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"kde-rawhide"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:41ddc28a2439db61c81dcd8f9a3738e2059eb7881c19ea2ff70f4efe8f3a50c8","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":44472504555,"sha":"9c623610f9198a1112d7d2f5ba48ad09cb1ee208","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-19T10:32:08Z","reason":null,"receiptDigest":"sha256:cb35301faabfb832a799564c1b43e8fc23917346e24f657e1c23a36c2ab63ae7","receiptImageDigest":"sha256:7989b0b933b632333751b6128c1bc0430d48dae9ae99cfee498102507a4c1065","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:d03991f9d93b320b4b5451c78cafacff22b53780b04508c8d5d11b8d355f914a","engineRevision":"sha256:b7373922a826a803b410da2a7f8a6aaaa4a928cc09ebca363bef70074c590d1a","indexDigest":"sha256:30406822c83a85070b50a9e5af2b0abb06c6b43286a5569ad4073886482efd0d","installerRevision":"sha256:ac048f1a004e04b6f97db92853cd2fe52c5c6bbe07644bba8624449484cfd5e4","liveOverlayBaseDigest":"sha256:7989b0b933b632333751b6128c1bc0430d48dae9ae99cfee498102507a4c1065","liveOverlayDigest":"sha256:e3c2fc14e646014674fbaceffceefc28efbb4d27a7617a54a1cc9a388ab279bc","platformManifestDigest":"sha256:7989b0b933b632333751b6128c1bc0430d48dae9ae99cfee498102507a4c1065"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:kde:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3198106798,"desktop":"kde","digest":"sha256:ca4dad608972505f8c85d0e2e629e837c13f82feff096e8b39e5a5c131001722","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:kde-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"kde-rawhide"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:91a36058aef6baf0598503f4787a7555f59e7c57bf79a9843b6c3ad785073a8d","engineRevision":null,"indexDigest":"sha256:4cff85d15fd86f3165b1a80432f5642886561cf467694e6842febc57973896ba","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:ca4dad608972505f8c85d0e2e629e837c13f82feff096e8b39e5a5c131001722"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"kde","hardwareScope":"generic","platform":"linux/arm64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:kde:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2931072736,"desktop":"niri","digest":"sha256:3fbf1dad3d33da62425ff05a601a0267f2db59592eb96dabca3b3c3f925507e5","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:niri-nvidia-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"niri-nvidia-rawhide"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:e56879cd8b360bc95c906283cf7fc19e8445a660d631f03c3bc652e6942d0a97","engineRevision":null,"indexDigest":"sha256:b89dc83e18b8c8773c15fccf633e71cb08b60d4916e14e07b705f4de45c21ed9","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:3fbf1dad3d33da62425ff05a601a0267f2db59592eb96dabca3b3c3f925507e5"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"niri-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:niri-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2299917069,"desktop":"niri","digest":"sha256:1d1a5000d216541a55fff6ffc8bc053e25bd8d3213424e9959326420a5b8d7af","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:niri-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"niri-rawhide"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:7285b089494c4be9fafd37712195df8797671c060242b5069508196b559a1001","engineRevision":null,"indexDigest":"sha256:c5ebe098569350f824fa4b1e875aaf799e5023fbc15d3b2ff385e22b300f64aa","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:1d1a5000d216541a55fff6ffc8bc053e25bd8d3213424e9959326420a5b8d7af"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"niri","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:niri:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2172749353,"desktop":"niri","digest":"sha256:9d90630f41ec32e6a54189f5258f7ae62d11ccd829b1c3682b993004f106ca5b","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:niri-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"niri-rawhide"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:a05a429c6f77dc227cf0afb6a53fe753798f9c52c96518ac0752a8a7b2b27485","engineRevision":null,"indexDigest":"sha256:c5ebe098569350f824fa4b1e875aaf799e5023fbc15d3b2ff385e22b300f64aa","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:9d90630f41ec32e6a54189f5258f7ae62d11ccd829b1c3682b993004f106ca5b"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"niri","hardwareScope":"generic","platform":"linux/arm64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:niri:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2381158405,"desktop":"tuna","digest":"sha256:81e63cd177beb32a1680b06b3dc031b2e1bb29d85dfa7ec99aebca937293b877","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:tuna-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"tuna-rawhide"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:caebf839d567431f3deaa3cf67ce2154ac9f122ec452fc5570af8a5f302224f7","engineRevision":null,"indexDigest":"sha256:a481cf7ab2572fcf5695ccb41388c825c947f3b6522470b86c53991f58dfe690","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:81e63cd177beb32a1680b06b3dc031b2e1bb29d85dfa7ec99aebca937293b877"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"tuna","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:tuna:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3250878998,"desktop":"xfce","digest":"sha256:e2915a957f4091402ea15944c2ba93a8b62c3e4f43fa36b2f60e48252c4d618b","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:xfce-nvidia-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"xfce-nvidia-rawhide"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"inherited-live-overlay-stale","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:8f3292d05aa5e71d2a87309d9c7493c07baa5d36b23a1132eb685ca2db92cad5","engineRevision":null,"indexDigest":"sha256:7da65c35ec7eb659c61dcffc0bb69dfbf7d009fd6900b2d0eeca5fc010683c29","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:e2915a957f4091402ea15944c2ba93a8b62c3e4f43fa36b2f60e48252c4d618b"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:xfce-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2619531805,"desktop":"xfce","digest":"sha256:d4722a1f97484e26b298ff82028d5aea0068463b040ff3f52740d3e822c8c338","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:xfce-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"xfce-rawhide"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:8e0b5ef97498c6a3e7818fb2afcd4a7e6cafcb56d279169956925367f708ae2b","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43615846704,"sha":"540e99e4bb93c82ae2499cd3b22d33409981d5fd","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-14T18:45:18Z","reason":null,"receiptDigest":"sha256:d33a4598b4fcbba0536616ea2be0e54bc341650800236f0f100df1bd3eee00f4","receiptImageDigest":"sha256:680b5c4df95c13c91e4b02f0575478aa48fefa8ddd7ece9ac6294f03fa07474d","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:782c9d821b6123ee2cd3919b8ace6f5e8501946fb963fe5fad7792f23b8eeddd","engineRevision":"sha256:53f9d21b2cbc2d87cfb012ce613f6e9b7e94374c80ca20ead678d2ecadedc550","indexDigest":"sha256:1afe66955edef056743d6648d687055874443e524ee12418ebe2d158abebfb72","installerRevision":"sha256:e9739fcdb39fb32d1ff34c5399391a5613e05e12ee357fdecb802a4349a61b63","liveOverlayBaseDigest":"sha256:680b5c4df95c13c91e4b02f0575478aa48fefa8ddd7ece9ac6294f03fa07474d","liveOverlayDigest":"sha256:99d315a1cb11002618ea6ada3c4787f18a65faa95e85307c6b2300ac27a7f47f","platformManifestDigest":"sha256:680b5c4df95c13c91e4b02f0575478aa48fefa8ddd7ece9ac6294f03fa07474d"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:xfce:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2477111836,"desktop":"xfce","digest":"sha256:e001caf6b837131eec5e63cbdc8a7576cc64085e64dbdffae4c12422848ffbc8","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:xfce-rawhide","repository":"ghcr.io/tuna-os/bonito","tag":"xfce-rawhide"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:b72073ababda850f125fb0a634e3d8cb0aaf1b5ac9712512f567c8935eb79d37","engineRevision":null,"indexDigest":"sha256:46cf6383672e7dc04e116f930a97e4bfa1d3ecae4dd3bf73aa1c707276dd45e9","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:e001caf6b837131eec5e63cbdc8a7576cc64085e64dbdffae4c12422848ffbc8"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"xfce","hardwareScope":"generic","platform":"linux/arm64","variant":"bonito-rawhide"},"targetKey":"bonito-rawhide:xfce:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2024973877,"desktop":"","digest":"sha256:66735183e9a8746d4ba3c4776ae06626364256392f067f9baa36d2459396dd0f","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:base-hwe","repository":"ghcr.io/tuna-os/bonito","tag":"base-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:9348f2f61489322090629eaf3e2ed3d14abeb9045cca1a7848a6ac714581fdb3","engineRevision":null,"indexDigest":"sha256:4affd004d7e0ea5407c0c14f992175afeaa380e8a1c63f627822a33efec6cfb1","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:66735183e9a8746d4ba3c4776ae06626364256392f067f9baa36d2459396dd0f"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito"},"targetKey":"bonito:base-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1914962932,"desktop":"","digest":"sha256:91c8a82b5eac30101a7ac305ed987f1a14dcd2cc259a18d1ea179d3b2805adc1","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:base-hwe","repository":"ghcr.io/tuna-os/bonito","tag":"base-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:f532927109cd80cb04018193dc1b5104bc752b8a35ed949004a410ecfcfbd24f","engineRevision":null,"indexDigest":"sha256:4affd004d7e0ea5407c0c14f992175afeaa380e8a1c63f627822a33efec6cfb1","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:91c8a82b5eac30101a7ac305ed987f1a14dcd2cc259a18d1ea179d3b2805adc1"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"base-hwe","hardwareScope":"generic","platform":"linux/arm64","variant":"bonito"},"targetKey":"bonito:base-hwe:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2654379324,"desktop":"","digest":"sha256:fbac97881774bff83519e14588cbace901b774ff8b66f2770e388d468ed63189","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:base-nvidia","repository":"ghcr.io/tuna-os/bonito","tag":"base-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:e446752a28526a5daba3bdffc6db125b893bf8501c5e1cc6171f0d12715d8573","engineRevision":null,"indexDigest":"sha256:0aa7bd3b377e1438df91b0d79b9263b9ae08dbfcbb0c7c36fe820557006e29f4","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:fbac97881774bff83519e14588cbace901b774ff8b66f2770e388d468ed63189"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito"},"targetKey":"bonito:base-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1888408988,"desktop":"","digest":"sha256:5924a85c4f518f019030ca91cd20e6ecaf5d5508d096ef17d400a3c1dab012bb","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:base","repository":"ghcr.io/tuna-os/bonito","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:8fb7892e2311eac55da7ed65c2196ad3fd15f40ec9583f908367a7b2c1a88804","engineRevision":null,"indexDigest":"sha256:165f8332bbf88e93ac9fac79a74d0d4413ffb9caf898b19ebfc8cc5c42750168","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:5924a85c4f518f019030ca91cd20e6ecaf5d5508d096ef17d400a3c1dab012bb"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito"},"targetKey":"bonito:base:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1771047483,"desktop":"","digest":"sha256:866ff415f3e1becbf9f37b3366d529c7bb6c987043b8168bef9a44b93db5fa55","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:base","repository":"ghcr.io/tuna-os/bonito","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:538614445249ef121ae351c8330f1f915aba843ace228c5d5de7fb4fabc699de","engineRevision":null,"indexDigest":"sha256:165f8332bbf88e93ac9fac79a74d0d4413ffb9caf898b19ebfc8cc5c42750168","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:866ff415f3e1becbf9f37b3366d529c7bb6c987043b8168bef9a44b93db5fa55"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"base","hardwareScope":"generic","platform":"linux/arm64","variant":"bonito"},"targetKey":"bonito:base:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3405992684,"desktop":"cosmic","digest":"sha256:2e71c285f668b5f457b85605a6b5c1812211c74aaf17f920d0f5df9fa469c772","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:cosmic-nvidia","repository":"ghcr.io/tuna-os/bonito","tag":"cosmic-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"inherited-live-overlay-stale","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:d7b4c635a20887c4e4e9ecef15868c46b61425f012d7472edb08e5c3071e596e","engineRevision":null,"indexDigest":"sha256:26db1d4f6e186dd0b173e705efa4908f7d6aa99c84298ec246919ae40b7c6802","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:2e71c285f668b5f457b85605a6b5c1812211c74aaf17f920d0f5df9fa469c772"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"cosmic-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito"},"targetKey":"bonito:cosmic-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2779279892,"desktop":"cosmic","digest":"sha256:1e4a85e0f58bc1fbdd8f293efe0926b1678b8e4e3b3c1c6c02e4a0385b6680a6","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:cosmic","repository":"ghcr.io/tuna-os/bonito","tag":"cosmic"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:d2bca6783f6c0c835030b3e3a746a99191c98be1122cb3942bd50b528d395d81","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43381903797,"sha":"5bf4984607eff86542b65deb7403dd7bb394c6a3","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-13T09:48:25Z","reason":null,"receiptDigest":"sha256:398562bc90211cddd62b8062566f9f25f93c0e5f1523bbdea8d6d3cf7cd94b44","receiptImageDigest":"sha256:91422157d10c8a8f34e0aaa42c0e0e30d8767bebf58547cee8428ae92b2983db","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:b342485320f69e979bf08a3a01e7f5b03c792be0cd8b88da03cee9cbf79a1b96","engineRevision":"sha256:399389ecea74de0b9fe8495766a6e33a3592675e2106600f90ea44ae023a1bdd","indexDigest":"sha256:a1020566bbf6745f07f47e9d02d5778aa322f9509f57fc531a700ced3d2e9016","installerRevision":"sha256:735ea3881ba71bf42d24fdd495f6e31cc6e9c595e024e1f9565fa11fb9e4c22c","liveOverlayBaseDigest":"sha256:91422157d10c8a8f34e0aaa42c0e0e30d8767bebf58547cee8428ae92b2983db","liveOverlayDigest":"sha256:911d03540f7b68a0d60e6ae3bba4063ffa98ff6e79fea0e1e354f8c0f1c73a2d","platformManifestDigest":"sha256:91422157d10c8a8f34e0aaa42c0e0e30d8767bebf58547cee8428ae92b2983db"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"cosmic","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito"},"targetKey":"bonito:cosmic:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2649018299,"desktop":"cosmic","digest":"sha256:2e77a31ba0da1c256a1338ffef32364ca3435ed510f239cf34dfebb624110e78","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:cosmic","repository":"ghcr.io/tuna-os/bonito","tag":"cosmic"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:9d83e88de3a6f8768f9e4f1c3d69c06b4897647720e73382fd7b0687f5bfdc7f","engineRevision":null,"indexDigest":"sha256:d7e3d78242a022bddf1f7719245ec83298ed478452e843f68a201cf28ec8dc70","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:2e77a31ba0da1c256a1338ffef32364ca3435ed510f239cf34dfebb624110e78"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"cosmic","hardwareScope":"generic","platform":"linux/arm64","variant":"bonito"},"targetKey":"bonito:cosmic:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2674393485,"desktop":"gnome","digest":"sha256:b696f858b0c9fac8627f41d0760d15d378805df559bafebc7a351a5e887ed572","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:gnome-asahi","repository":"ghcr.io/tuna-os/bonito","tag":"gnome-asahi"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:d919d649a0c14f9500caa6b3c238f7fe716a53075b054304866559b65e4005df","engineRevision":null,"indexDigest":"sha256:11afa00e3272eb0fd90e8b04ae4b77070009ffc284770655820d1b4c4300cbc5","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:b696f858b0c9fac8627f41d0760d15d378805df559bafebc7a351a5e887ed572"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"gnome-asahi","hardwareScope":"apple-silicon","platform":"linux/arm64","variant":"bonito"},"targetKey":"bonito:gnome-asahi:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2727054971,"desktop":"gnome","digest":"sha256:00c8ae055bedc0b2b62e03205df1fd80edc620028ae71621d292c2473fbb32d9","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:gnome-hwe","repository":"ghcr.io/tuna-os/bonito","tag":"gnome-hwe"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:3c4d6c8c1cecb65c966e06b0b3de74f3604526e959c4369d0de3bc67aabafbc7","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43356248300,"sha":"6bd608d7067bf42f7c8f8d0f03b44a434d335ce3","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-13T04:56:46Z","reason":null,"receiptDigest":"sha256:457a32f2779daab469c4257cfe466e521906991c88788c8210c91119d410d919","receiptImageDigest":"sha256:a2d5f1c8a8cc42021b79368eddd7e064629fdf33daed9196d4f88721153835f3","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:4f6538360b484607f00a39925d2de24a0cf2c4a52a4a528ffb175a1ea62f9873","engineRevision":"sha256:399389ecea74de0b9fe8495766a6e33a3592675e2106600f90ea44ae023a1bdd","indexDigest":"sha256:b1403d9643374dbd844e3797240d16eab733c708fcef1c257ac419d579c8cf2b","installerRevision":"sha256:ff28c254d0f0c3fc303cdcd2d7cae1632a55e6f92f1f887c4c6f00559d82417b","liveOverlayBaseDigest":"sha256:a2d5f1c8a8cc42021b79368eddd7e064629fdf33daed9196d4f88721153835f3","liveOverlayDigest":"sha256:5093ff3e17ef842e817ce526230ffbefd3b558a05d5d2ce81ededa1478aee593","platformManifestDigest":"sha256:a2d5f1c8a8cc42021b79368eddd7e064629fdf33daed9196d4f88721153835f3"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito"},"targetKey":"bonito:gnome-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2604896040,"desktop":"gnome","digest":"sha256:e187cfaf02e414afc54d06d7231fb8733377639d0c4fbf411d5ef012dc7803a3","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:gnome-hwe","repository":"ghcr.io/tuna-os/bonito","tag":"gnome-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:640f444c2e9591de4f2cc9d24405f38843f926c88f5929be7c02ed2087900db0","engineRevision":null,"indexDigest":"sha256:f8b5828fd4f0e7eececacd83516a5b3b418fc0314329112064a13f819bafab74","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:e187cfaf02e414afc54d06d7231fb8733377639d0c4fbf411d5ef012dc7803a3"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"gnome-hwe","hardwareScope":"generic","platform":"linux/arm64","variant":"bonito"},"targetKey":"bonito:gnome-hwe:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3354909359,"desktop":"gnome","digest":"sha256:820b204c5859934a7c1a40d605a01bc07fadc72e0d716e8e1f7d63828c42b141","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:gnome-nvidia","repository":"ghcr.io/tuna-os/bonito","tag":"gnome-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"inherited-live-overlay-stale","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:ab7549179ab86b3750897c74abc981230ccf3882842e963e87bfa9965c60bf6e","engineRevision":null,"indexDigest":"sha256:7a6ac88ca4338e52afaf2f5a01b63608463873c5086d12edbfb5c36e0d91ad9f","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:820b204c5859934a7c1a40d605a01bc07fadc72e0d716e8e1f7d63828c42b141"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito"},"targetKey":"bonito:gnome-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2736627335,"desktop":"gnome","digest":"sha256:99deeeb19244cef8fcd8e2b5d5ea50bce87776563a879f0fd9e6e9511bd7882e","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:gnome-t2","repository":"ghcr.io/tuna-os/bonito","tag":"gnome-t2"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:b1f97825ceadffa18ac9ab0cbc169ea29a2329a3224565bc315940eb9e9c73eb","engineRevision":null,"indexDigest":"sha256:97df666a687df54104c29859c4dd743023ac96b6ecfe6ecc6436e7df6b5128b9","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:99deeeb19244cef8fcd8e2b5d5ea50bce87776563a879f0fd9e6e9511bd7882e"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome-t2","hardwareScope":"apple-t2","platform":"linux/amd64","variant":"bonito"},"targetKey":"bonito:gnome-t2:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2647098669,"desktop":"gnome","digest":"sha256:51101a1da410e71d91e4f2e6e17acafc040e7ae090ea5f2e2631f2d8a63b49a9","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:gnome-x13s","repository":"ghcr.io/tuna-os/bonito","tag":"gnome-x13s"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:c9711f85c33cf1deda5030c9311d12525fc3b0178f9547d680eb21c7b9c771c8","engineRevision":null,"indexDigest":"sha256:62c2a391a6184bd9d9308075481d6faca1e296cc8be1ec93877b40749d9fa803","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:51101a1da410e71d91e4f2e6e17acafc040e7ae090ea5f2e2631f2d8a63b49a9"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"gnome-x13s","hardwareScope":"generic","platform":"linux/arm64","variant":"bonito"},"targetKey":"bonito:gnome-x13s:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2727036162,"desktop":"gnome","digest":"sha256:72abf96acb9b4f8f4615bf64159eafa94363e56238ac427063c56274d4dd93d7","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:gnome","repository":"ghcr.io/tuna-os/bonito","tag":"gnome"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:43cfbb779ef84c05671f3fe855cc0492c5d4c3bccb72cb3835503f0a20b03160","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":42255145643,"sha":"5d689907e09034c0fa492f673dc3a718b3a9a3cc","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-06T18:54:48Z","reason":null,"receiptDigest":"sha256:5cd515187c02a10271a95c1b34a299c7fb60c475fa6162139e6d347c51cb2738","receiptImageDigest":"sha256:037c8821c2afc4bb21dc701ae9c4729b014abfe732573c033be624b46fb2ee05","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:f6683333033ea45404d1e0f299550bb9ae91a422673eabefbb37403b54c25a8d","engineRevision":"sha256:ca5a07efa6b4dbb145d15c32a777de34c3d9a984f83f6fe8e236ffe5a9038aad","indexDigest":"sha256:6298fcb3fd7f1ccbfdf3492e32a6cef73dc1dc5f3826d48bf7c99028b1a87e2b","installerRevision":"sha256:ff28c254d0f0c3fc303cdcd2d7cae1632a55e6f92f1f887c4c6f00559d82417b","liveOverlayBaseDigest":"sha256:037c8821c2afc4bb21dc701ae9c4729b014abfe732573c033be624b46fb2ee05","liveOverlayDigest":"sha256:7df8a3b3082add514a9fc8991182e2958a0805bcfae51f7b1944ab0c82a71fac","platformManifestDigest":"sha256:037c8821c2afc4bb21dc701ae9c4729b014abfe732573c033be624b46fb2ee05"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito"},"targetKey":"bonito:gnome:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2604826114,"desktop":"gnome","digest":"sha256:74c6fee1173fdd7ba4240e5cf2c9adf4f522936c504a42e6c3017b30b4faabcd","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:gnome","repository":"ghcr.io/tuna-os/bonito","tag":"gnome"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:339feae962d0bc8b207b90f2371fbd363b6b6ce3c840b0a1c69ae3b171658e87","engineRevision":null,"indexDigest":"sha256:72a3e685d48a292616bdafdb9b26441ddc1d4617f42c89126e1bdd382f5ce58b","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:74c6fee1173fdd7ba4240e5cf2c9adf4f522936c504a42e6c3017b30b4faabcd"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"gnome","hardwareScope":"generic","platform":"linux/arm64","variant":"bonito"},"targetKey":"bonito:gnome:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":4010345831,"desktop":"kde","digest":"sha256:5105ecaa61ebef5e78935f5486ff8e0b945a225e44a4f447e96fc7c55eac3b48","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:kde-nvidia","repository":"ghcr.io/tuna-os/bonito","tag":"kde-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"inherited-live-overlay-stale","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:20b5d4280e55a2bce08a6a544de8c7091e0f5a591aced76cdb2b113754eecbf0","engineRevision":null,"indexDigest":"sha256:f42fbf6e6f75ddc397c0f2a13c0606a6b5f22f8c1d27bc5df366816a5a26da94","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:5105ecaa61ebef5e78935f5486ff8e0b945a225e44a4f447e96fc7c55eac3b48"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito"},"targetKey":"bonito:kde-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3382871117,"desktop":"kde","digest":"sha256:98d905ef6829a0bf82ed3fc360385c063deb5c8414a320ce873a44533c4de327","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:kde","repository":"ghcr.io/tuna-os/bonito","tag":"kde"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:68e70682b916207119a56ed4cd520a012abcbe6460edc00483991db9af7cdc8a","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":44460911329,"sha":"645f27d215a0f1b05955c33bbed665cf97513a4b","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-19T07:23:38Z","reason":null,"receiptDigest":"sha256:705a8f9fa03f5dca7a19ff30c8f03f4a698a7c9d7787a988d06aa913be667116","receiptImageDigest":"sha256:a9d7e738ea4c62313182d9dc37408073cfcadc99bc93a3831edaf512c4d0e659","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:d846ec2ed7805d49944a78fe79d4cae1187caa7eefcbf4885fbbb920aaef9807","engineRevision":"sha256:b7373922a826a803b410da2a7f8a6aaaa4a928cc09ebca363bef70074c590d1a","indexDigest":"sha256:0219e237f5c46c75dac2b1bb0b3daf4baeed68a3b8b191de6a4b3192335b1d76","installerRevision":"sha256:ac048f1a004e04b6f97db92853cd2fe52c5c6bbe07644bba8624449484cfd5e4","liveOverlayBaseDigest":"sha256:a9d7e738ea4c62313182d9dc37408073cfcadc99bc93a3831edaf512c4d0e659","liveOverlayDigest":"sha256:69f822125fdb84bc4a09bea0a4ef6d89e06b6d977a631528f3e1c89206fe356c","platformManifestDigest":"sha256:a9d7e738ea4c62313182d9dc37408073cfcadc99bc93a3831edaf512c4d0e659"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito"},"targetKey":"bonito:kde:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3234151728,"desktop":"kde","digest":"sha256:661848730af3a98d4a7ddeee92a77b391d0e87231c826e0adcd265e7a1146177","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:kde","repository":"ghcr.io/tuna-os/bonito","tag":"kde"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:6a5ebb2b488e7ea5e831594d28a25f6c5d0750d30b7d75d372b4db22ecc92b5f","engineRevision":null,"indexDigest":"sha256:1a8465a2fc01fe343ac11d077063e9f5b98925438bc5e693a535326a59e68bb4","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:661848730af3a98d4a7ddeee92a77b391d0e87231c826e0adcd265e7a1146177"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"kde","hardwareScope":"generic","platform":"linux/arm64","variant":"bonito"},"targetKey":"bonito:kde:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2954458258,"desktop":"niri","digest":"sha256:d933b309ce64dcf21e328b7d830affb5aafa7a912eb19f1375df86c3d30e99eb","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:niri-nvidia","repository":"ghcr.io/tuna-os/bonito","tag":"niri-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:2244810a7c324872ef1884efedece87e287a85e226bd8c84f75bb5210275b443","engineRevision":null,"indexDigest":"sha256:a81ff8a652887cab764efb9fe52a232ce28bf521e7316a6700bf5b2d81b36f60","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:d933b309ce64dcf21e328b7d830affb5aafa7a912eb19f1375df86c3d30e99eb"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"niri-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito"},"targetKey":"bonito:niri-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2328093710,"desktop":"niri","digest":"sha256:d3aa9a427715b5e7d3614e6b42c678c0b62168c4f66c571651a25142e35e60c4","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:niri","repository":"ghcr.io/tuna-os/bonito","tag":"niri"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:0bc1c17a49052c7181631b6735e832bbd641109f6eeabde92cd8d983bc5a20c9","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":44970588148,"sha":"11dea2b44e62c8bd10506f1e836e74b267f2fbaa","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-22T04:03:40Z","reason":null,"receiptDigest":"sha256:1e0c5fb100682fefe48d5c702ce05585f3b33ece28998ca4bd31eba1e6d12c31","receiptImageDigest":"sha256:650a61acb54f04dd1a6eb0ca45c979fc72d4e46bdf72e190090e1cbfe8e5bdd9","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:19cd5b588b646ef7a354ea37a7af66f57b7d5ef2425eda1409753cb023c56ace","engineRevision":"sha256:ffa3f87ed2e3ffb45f9ce8ba5811b0dd02ee6b9322a2b2b429949f996a6887d1","indexDigest":null,"installerRevision":"sha256:cb947f1c02aaa624b207af488d099d85b1f758d23ac032cf4311d1dd1e0c4943","liveOverlayBaseDigest":"sha256:650a61acb54f04dd1a6eb0ca45c979fc72d4e46bdf72e190090e1cbfe8e5bdd9","liveOverlayDigest":"sha256:b0963cfea1e8d8443509a44507bb1d21f435e67a68c38862f0d5b0a2c9013c62","platformManifestDigest":"sha256:650a61acb54f04dd1a6eb0ca45c979fc72d4e46bdf72e190090e1cbfe8e5bdd9"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"niri","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito"},"targetKey":"bonito:niri:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2208927261,"desktop":"niri","digest":"sha256:77537e7e413482b99ba4bd0ebebd705c37cfda531aa95afdeece9f92eedcf1c8","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:niri","repository":"ghcr.io/tuna-os/bonito","tag":"niri"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:f1003f06d9d426ad2b863466b84e471b60926737c802b1787549da0a47bce4bb","engineRevision":null,"indexDigest":"sha256:b2d6fc484bf506451364a0381393b0b41b2707c8c9b45572d696c17a93fc43e0","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:77537e7e413482b99ba4bd0ebebd705c37cfda531aa95afdeece9f92eedcf1c8"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"niri","hardwareScope":"generic","platform":"linux/arm64","variant":"bonito"},"targetKey":"bonito:niri:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2413872493,"desktop":"tuna","digest":"sha256:073203f19a610c7b7363c22cc8002d5402c2eaacf1c2f91a9684dae1e9054a64","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"installer":{"cosignIdentity":"https://github.com/tuna-os/tunaOS/.github/workflows/image-installer.yml@refs/heads/main","manifestDigest":"sha256:4e25cac6a2300ab948c5458bf606b98f0f799f9222adb9456dff73bbae9be916","receiptDigest":"sha256:21c69be25b48ac3054b8138a3ca2f76efdc9fb641388186c32f4a5e272ebd156","ref":"ghcr.io/tuna-os/installer:bonito-tuna-20261222","sha256":"sha256:ee13dd5c4909faf0246213f84ad717c8ef0417dafefcc433468e643ba64c5e0c","sizeBytes":16634626560},"publication":{"ref":"ghcr.io/tuna-os/bonito:tuna","repository":"ghcr.io/tuna-os/bonito","tag":"tuna"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:50ce8c4e946d39b36abb8f9fe41db5723b03242bb1101c54c14c7089c5e28463","engineRevision":null,"indexDigest":"sha256:a71749eda53cdc301bd606f419b913f287f5bc1506f01477bbc288278db06d1a","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:073203f19a610c7b7363c22cc8002d5402c2eaacf1c2f91a9684dae1e9054a64"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"tuna","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito"},"targetKey":"bonito:tuna:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3289320562,"desktop":"xfce","digest":"sha256:42f00eb329b76f2dcce58372d187d95e870954a831ecaedb1063d4dbb6891d20","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:xfce-nvidia","repository":"ghcr.io/tuna-os/bonito","tag":"xfce-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"inherited-live-overlay-stale","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:38740f82504f0cc2af06d79d98b87d89597f195c90abd3f8c14b1c6e5787eeb8","engineRevision":null,"indexDigest":"sha256:0cd4c3fea09099ed8904aec61df5bff79a482de7c54512a3286ef032c1ab7276","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:42f00eb329b76f2dcce58372d187d95e870954a831ecaedb1063d4dbb6891d20"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito"},"targetKey":"bonito:xfce-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2663829634,"desktop":"xfce","digest":"sha256:194e6209de1c169ae1d7f91b752dc6b8d362f7d3a7f098896f662619f6fa7766","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:xfce","repository":"ghcr.io/tuna-os/bonito","tag":"xfce"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:7d24fef25e3bfd6a4a7c8e15e7b4276389eb49cf5a66e4117b78fb66d02d301c","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43357260660,"sha":"1f2ebb7a53f95b29a8aea716c48fcac0715dde9f","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-13T05:30:03Z","reason":null,"receiptDigest":"sha256:9d57cfe0b8f63f41008f5a24b4d8bc8940f0480a528bb9df559263f026ed8bae","receiptImageDigest":"sha256:00e5d2c2fda3e0099c573279e60d5541ea3c7571864a5fb9e267ed72de10e07f","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:c4260b4c1dab8e40c553c6518f49a86e2bd2ae63c3ee8720e07fcd2c6bea5e99","engineRevision":"sha256:399389ecea74de0b9fe8495766a6e33a3592675e2106600f90ea44ae023a1bdd","indexDigest":"sha256:0e685fbc10db7f97f8d4ae38e762656c0ee0b301f75fd784bcbd6b2fb525ba9a","installerRevision":"sha256:375556f32b64a1a474f97cc5e38c3efd8fc1588b29f94d8f00177ba1618ba673","liveOverlayBaseDigest":"sha256:00e5d2c2fda3e0099c573279e60d5541ea3c7571864a5fb9e267ed72de10e07f","liveOverlayDigest":"sha256:a7d472b2c2d2a4bd69c639780ddc55ef69835580e87bb928b61f35cf1351710a","platformManifestDigest":"sha256:00e5d2c2fda3e0099c573279e60d5541ea3c7571864a5fb9e267ed72de10e07f"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce","hardwareScope":"generic","platform":"linux/amd64","variant":"bonito"},"targetKey":"bonito:xfce:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2529923799,"desktop":"xfce","digest":"sha256:997351f261bcfded619b13fe45f9162e31dcc6439bdb7ccccda9014f01c70fac","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/bonito:xfce","repository":"ghcr.io/tuna-os/bonito","tag":"xfce"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:7765553c00cc4f37a38a10700c5425a006714e6e1ebd25dd336f958c60862ec6","engineRevision":null,"indexDigest":"sha256:fca6a0788c25ec5c2208c52c47ea68c6752a7d2abc3704c8e3c1b74027de2f24","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:997351f261bcfded619b13fe45f9162e31dcc6439bdb7ccccda9014f01c70fac"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"xfce","hardwareScope":"generic","platform":"linux/arm64","variant":"bonito"},"targetKey":"bonito:xfce:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1104516893,"desktop":"","digest":"sha256:c7a4a7c010b534dfa0a5174e66414e2dd2b551abe59e5f95ca2da488fe967e35","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/flounder:base-sid","repository":"ghcr.io/tuna-os/flounder","tag":"base-sid"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:99002fed7d9edcbb468e7fcaaf810917c6e2b36ba1f0626342243538217dcc7f","engineRevision":null,"indexDigest":"sha256:903f1b4291925f6828c3b75e4a1f73ab6d7991c01976d1e9c2f72d7c3448a87d","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:c7a4a7c010b534dfa0a5174e66414e2dd2b551abe59e5f95ca2da488fe967e35"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base","hardwareScope":"generic","platform":"linux/amd64","variant":"flounder-sid"},"targetKey":"flounder-sid:base:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2244476505,"desktop":"gnome","digest":"sha256:e9024c7f365a4c63e88f13122df89b66533e3ecaf35792cbe9836d035f721960","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/flounder:gnome-nvidia-sid","repository":"ghcr.io/tuna-os/flounder","tag":"gnome-nvidia-sid"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","inheritedFrom":"flounder-sid:gnome:linux/amd64","isoDigest":"sha256:82b5a8305c4e5bc9964c84b20957774a2a958034977a6452994e8056569e8ff4","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43575869836,"sha":"f36f468b14e4bfbcb3bfe5ce77273101d5155959","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-14T09:52:49Z","reason":null,"receiptDigest":"sha256:98492a120626e3b295448d98556ac37ce39eb8023dac061e4f6bdb3134beda4a","receiptImageDigest":"sha256:c5f41b2b548dacfc61c3c4cf88d79de581ff1fd49187fa4068084e1de512b1e4","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:c1f5c579d7d5463e5a3ae037cd1c7e1537bd5f9188e63dbdb6dec24cc70a1383","engineRevision":"sha256:2aafadae4f9a2c830d6152e26aa074ee897cd65a4a0a118f4f888556fe215a55","indexDigest":"sha256:9bb0323f01ce87ec9f8eb153085db4937c9f2f3bc03171867c80f178ceac2bd5","installerRevision":"sha256:ff28c254d0f0c3fc303cdcd2d7cae1632a55e6f92f1f887c4c6f00559d82417b","liveOverlayBaseDigest":"sha256:e9024c7f365a4c63e88f13122df89b66533e3ecaf35792cbe9836d035f721960","liveOverlayDigest":"sha256:23ffafb6dfa40662b957e7666737530404db82e405688b083f0ececb60f4e8a1","platformManifestDigest":"sha256:e9024c7f365a4c63e88f13122df89b66533e3ecaf35792cbe9836d035f721960"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"flounder-sid"},"targetKey":"flounder-sid:gnome-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1774472293,"desktop":"gnome","digest":"sha256:1b590cf73c056e5fde760395c4c1dbada8783b986cd2178ec9c075d2859e6456","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/flounder:gnome-sid","repository":"ghcr.io/tuna-os/flounder","tag":"gnome-sid"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:82b5a8305c4e5bc9964c84b20957774a2a958034977a6452994e8056569e8ff4","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43575869836,"sha":"f36f468b14e4bfbcb3bfe5ce77273101d5155959","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-14T09:52:49Z","reason":null,"receiptDigest":"sha256:98492a120626e3b295448d98556ac37ce39eb8023dac061e4f6bdb3134beda4a","receiptImageDigest":"sha256:c5f41b2b548dacfc61c3c4cf88d79de581ff1fd49187fa4068084e1de512b1e4","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:0cdf61101dd6cf21cc204c99b39f0d040eaa1b25d2ced3abcce5d8c2e034785f","engineRevision":"sha256:2aafadae4f9a2c830d6152e26aa074ee897cd65a4a0a118f4f888556fe215a55","indexDigest":"sha256:01084281ba2e2f1a9b8dbbf35c3d8f4504a72a406bcf8071dd386f4573a2e310","installerRevision":"sha256:ff28c254d0f0c3fc303cdcd2d7cae1632a55e6f92f1f887c4c6f00559d82417b","liveOverlayBaseDigest":"sha256:c5f41b2b548dacfc61c3c4cf88d79de581ff1fd49187fa4068084e1de512b1e4","liveOverlayDigest":"sha256:cf34bb1c3f4191ba97b6302789a3e18ba14b317971beeb931505c9b492cda4a6","platformManifestDigest":"sha256:c5f41b2b548dacfc61c3c4cf88d79de581ff1fd49187fa4068084e1de512b1e4"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome","hardwareScope":"generic","platform":"linux/amd64","variant":"flounder-sid"},"targetKey":"flounder-sid:gnome:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1974462022,"desktop":"kde","digest":"sha256:c96eb07d748507b62a095ff84052cce5baf71abee76b1acdd0c87cfb806d8317","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/flounder:kde-nvidia-sid","repository":"ghcr.io/tuna-os/flounder","tag":"kde-nvidia-sid"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:e56f7542dca0010738db9e04a36f708ebd829e4b4a0f68add42116edd719a097","engineRevision":null,"indexDigest":"sha256:e468dbab48e295a1d1941a3e6e96911ba887fcf9f2340eeb61efcdb858a95ab1","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:c96eb07d748507b62a095ff84052cce5baf71abee76b1acdd0c87cfb806d8317"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"flounder-sid"},"targetKey":"flounder-sid:kde-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1485602767,"desktop":"kde","digest":"sha256:01d83737c6a649953d219831483b2b8f85ea0d7d67592a67c2fc0fba6e86e017","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/flounder:kde-sid","repository":"ghcr.io/tuna-os/flounder","tag":"kde-sid"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:c8a23e0fd1fa38c94dd3252882c6964817da421b3727a43734e89699e89d6fb7","engineRevision":null,"indexDigest":"sha256:edeada92d517ba896e511944a419435c4ec01092ab1d4770048f67e39dda085f","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:01d83737c6a649953d219831483b2b8f85ea0d7d67592a67c2fc0fba6e86e017"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde","hardwareScope":"generic","platform":"linux/amd64","variant":"flounder-sid"},"targetKey":"flounder-sid:kde:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1601134112,"desktop":"tuna","digest":"sha256:a804461b613601c9cef3f29ab66420aad6987594d1c1a888b402c52f069a4f43","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/flounder:tuna-sid","repository":"ghcr.io/tuna-os/flounder","tag":"tuna-sid"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:b92f7fd2e9053e9cd8da976019bf7800f9b361225065930f320bd51005cf8643","engineRevision":null,"indexDigest":"sha256:cb1a9efa1a7accda50876ccc9b00945107d3982b38d2d8010dbd6f9a6cc0bfa7","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:a804461b613601c9cef3f29ab66420aad6987594d1c1a888b402c52f069a4f43"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"tuna","hardwareScope":"generic","platform":"linux/amd64","variant":"flounder-sid"},"targetKey":"flounder-sid:tuna:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1736516719,"desktop":"xfce","digest":"sha256:b2e5bcfaf84b8ae8fd1918c96d82b65f37be1c9df3a6c04980a70ed04689bd21","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/flounder:xfce-nvidia-sid","repository":"ghcr.io/tuna-os/flounder","tag":"xfce-nvidia-sid"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","inheritedFrom":"flounder-sid:xfce:linux/amd64","isoDigest":"sha256:e776ecfb42d3875763072cfbd6e9f9197bb1c51de79bceb48e9ac0501cb6cc82","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43588734888,"sha":"ce993ca6bb0e1b52200a26e392eb8f367fb6c3c5","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-14T12:40:56Z","reason":null,"receiptDigest":"sha256:b987d374f8ecf125b0e8a03aa52cdffc6bd1f76298b6573046e15e3f5e13c447","receiptImageDigest":"sha256:4169dd2af0b0e141e2d360c6b07e757d6c45686b4badf52b3e90bfb86600714b","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:9af612daef395c03897114e5816e64981f5e7f428301c5faa9e93bd41594acdd","engineRevision":"sha256:c8009911f5b2e75ec33a40811dc047bf9545b91a604356f2b85631e1c323da9d","indexDigest":"sha256:c7daad3a8146814ce03c9ff47137e99b2ca42eaf443a330408c4271137f7fe1f","installerRevision":"sha256:ee0ccd0b4dc0e26818b2e21eb17cd6ddac0f7ec0ffbfb507441adc824c752d3a","liveOverlayBaseDigest":"sha256:b2e5bcfaf84b8ae8fd1918c96d82b65f37be1c9df3a6c04980a70ed04689bd21","liveOverlayDigest":"sha256:739439b4102cd6a15eeec9db8e0c19d6f436c31a5357b53877c54eee3e8e08a4","platformManifestDigest":"sha256:b2e5bcfaf84b8ae8fd1918c96d82b65f37be1c9df3a6c04980a70ed04689bd21"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"flounder-sid"},"targetKey":"flounder-sid:xfce-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1247255326,"desktop":"xfce","digest":"sha256:aa01c01cdc6bcfef538283bd2eaa6e08f3a2c9ee8f84a07d8b50000b7a22e065","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/flounder:xfce-sid","repository":"ghcr.io/tuna-os/flounder","tag":"xfce-sid"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:e776ecfb42d3875763072cfbd6e9f9197bb1c51de79bceb48e9ac0501cb6cc82","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43588734888,"sha":"ce993ca6bb0e1b52200a26e392eb8f367fb6c3c5","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-14T12:40:56Z","reason":null,"receiptDigest":"sha256:b987d374f8ecf125b0e8a03aa52cdffc6bd1f76298b6573046e15e3f5e13c447","receiptImageDigest":"sha256:4169dd2af0b0e141e2d360c6b07e757d6c45686b4badf52b3e90bfb86600714b","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:2949b400c090b31a9e4486077f16da59034039c95ff98da1d03a50cbc16cd4e9","engineRevision":"sha256:c8009911f5b2e75ec33a40811dc047bf9545b91a604356f2b85631e1c323da9d","indexDigest":"sha256:0a3a325bb69a82f82e38873f7add61148825e48a08f83eab890bb299663437d2","installerRevision":"sha256:ee0ccd0b4dc0e26818b2e21eb17cd6ddac0f7ec0ffbfb507441adc824c752d3a","liveOverlayBaseDigest":"sha256:4169dd2af0b0e141e2d360c6b07e757d6c45686b4badf52b3e90bfb86600714b","liveOverlayDigest":"sha256:884f4276d35c46d8b3c99350dac05be81d2091e8e1c00308e9c79328bf354a23","platformManifestDigest":"sha256:4169dd2af0b0e141e2d360c6b07e757d6c45686b4badf52b3e90bfb86600714b"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce","hardwareScope":"generic","platform":"linux/amd64","variant":"flounder-sid"},"targetKey":"flounder-sid:xfce:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1060722966,"desktop":"","digest":"sha256:0d17369d6dedde72a2ce5540a9b44942249d356b16c04ad848ab903a2fc7985a","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/flounder:base","repository":"ghcr.io/tuna-os/flounder","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:23461a30edb752b2c7ec050445d55d1446680eb5b3fb8fe46cd9285a8339cb3c","engineRevision":null,"indexDigest":"sha256:38be229400fee2280b56875960bbf468b620b75daa89a1eabb6547124bed7bbf","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:0d17369d6dedde72a2ce5540a9b44942249d356b16c04ad848ab903a2fc7985a"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base","hardwareScope":"generic","platform":"linux/amd64","variant":"flounder"},"targetKey":"flounder:base:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1001245897,"desktop":"","digest":"sha256:eb8f8a7efba4365626552a7ac763e5539e783b900d288838e9b1cb494bb1eea4","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/flounder:base","repository":"ghcr.io/tuna-os/flounder","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:cffb6329662ff7135de64955a9cae7030967fa8c58796b5fddfb26fb2a6bd1e2","engineRevision":null,"indexDigest":"sha256:38be229400fee2280b56875960bbf468b620b75daa89a1eabb6547124bed7bbf","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:eb8f8a7efba4365626552a7ac763e5539e783b900d288838e9b1cb494bb1eea4"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"base","hardwareScope":"generic","platform":"linux/arm64","variant":"flounder"},"targetKey":"flounder:base:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1914247613,"desktop":"kde","digest":"sha256:6cbcea2565fb33c61d3b97cabe905a7382f98f94457d0da1089f24238add71aa","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/flounder:kde-nvidia","repository":"ghcr.io/tuna-os/flounder","tag":"kde-nvidia"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","inheritedFrom":"flounder:kde:linux/amd64","isoDigest":"sha256:d4b88289cd23d3834efc3506b24d5863c5fa517413a71da0042b44c1b0ea7f22","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43599935725,"sha":"e6547558a9ab67b4453ce5f05fc9e8c22db98d19","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-14T14:42:15Z","reason":null,"receiptDigest":"sha256:abd9c620c102e81524654644c293217b1151cc8348c42d09100c6ecd7e3cc7ab","receiptImageDigest":"sha256:a436fa6b18d14a393c48283712b65f692fed25084c202c0cfda5aa8ea895f8ab","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:20afadf1477c95abc251edc55b2727eb91a4b9ba25f6234a9f09bf300bf474cd","engineRevision":"sha256:53f9d21b2cbc2d87cfb012ce613f6e9b7e94374c80ca20ead678d2ecadedc550","indexDigest":"sha256:dfefa46ba90c7ecede88a147ead02f1208e901cd3b37cd5e8fce35cfce1773ef","installerRevision":"sha256:393513f6ce1008c0ad4453ed631bed8376f78b0a540d2093c78af0d5d05c184d","liveOverlayBaseDigest":"sha256:6cbcea2565fb33c61d3b97cabe905a7382f98f94457d0da1089f24238add71aa","liveOverlayDigest":"sha256:4f820387384fb17b1566d120da977c8d36ba29c2353041367af81037d48d084c","platformManifestDigest":"sha256:6cbcea2565fb33c61d3b97cabe905a7382f98f94457d0da1089f24238add71aa"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"flounder"},"targetKey":"flounder:kde-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1423259896,"desktop":"kde","digest":"sha256:89fa71613625bc863fbaccc02df2350e97ab61b441e07661035844a945dc4f5b","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/flounder:kde","repository":"ghcr.io/tuna-os/flounder","tag":"kde"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:d4b88289cd23d3834efc3506b24d5863c5fa517413a71da0042b44c1b0ea7f22","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43599935725,"sha":"e6547558a9ab67b4453ce5f05fc9e8c22db98d19","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-14T14:42:15Z","reason":null,"receiptDigest":"sha256:abd9c620c102e81524654644c293217b1151cc8348c42d09100c6ecd7e3cc7ab","receiptImageDigest":"sha256:a436fa6b18d14a393c48283712b65f692fed25084c202c0cfda5aa8ea895f8ab","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:c16b4ed4cfbf31cd05923712381356bf6d1c8d0d8ede55af78664ac6880646de","engineRevision":"sha256:53f9d21b2cbc2d87cfb012ce613f6e9b7e94374c80ca20ead678d2ecadedc550","indexDigest":"sha256:caebe9e0a62f940868cdb0b6ffb51eb947599ffcd310731552c085729041198e","installerRevision":"sha256:393513f6ce1008c0ad4453ed631bed8376f78b0a540d2093c78af0d5d05c184d","liveOverlayBaseDigest":"sha256:a436fa6b18d14a393c48283712b65f692fed25084c202c0cfda5aa8ea895f8ab","liveOverlayDigest":"sha256:ae7cb7f144b005dfed77514ed2ae48dd4c8f0223eeb73c7f2d5bf1d89d30347d","platformManifestDigest":"sha256:a436fa6b18d14a393c48283712b65f692fed25084c202c0cfda5aa8ea895f8ab"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde","hardwareScope":"generic","platform":"linux/amd64","variant":"flounder"},"targetKey":"flounder:kde:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1534094965,"desktop":"tuna","digest":"sha256:4744205473b870b2b538f824f8bcf30ff19b57dfa87d52ae2ac862776780adf7","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/flounder:tuna","repository":"ghcr.io/tuna-os/flounder","tag":"tuna"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:cd1d366ccee48ca71cb0ecbbea02d5dfb45cb757cbfadbe26e885b5142210c3c","engineRevision":null,"indexDigest":"sha256:20ec194547b134abca9c21669ec2e28e43b8e881528ea78d86435aacedd8d64d","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:4744205473b870b2b538f824f8bcf30ff19b57dfa87d52ae2ac862776780adf7"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"tuna","hardwareScope":"generic","platform":"linux/amd64","variant":"flounder"},"targetKey":"flounder:tuna:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1683234675,"desktop":"xfce","digest":"sha256:67eea036abb3adc54d9c2194cda503ebe021218be6dd2fcc3f6f79afbff21109","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/flounder:xfce-nvidia","repository":"ghcr.io/tuna-os/flounder","tag":"xfce-nvidia"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","inheritedFrom":"flounder:xfce:linux/amd64","isoDigest":"sha256:c2d0f68a3faeaf76d5cef601fe756bd4920697c8f4bfa91fe7a51ead4776fdf7","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43578319704,"sha":"4cfc114c6add4afc304924f43fc7bbdeddd4a515","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-14T10:09:34Z","reason":null,"receiptDigest":"sha256:87f6f220fd66e96c9282ab460bec7c252fb0d3a372c1f495d1986f2c19e88ad3","receiptImageDigest":"sha256:ec79fa9a7ec9499d09258f39716e3ab162b1356572fd5e879950963b17a5d664","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:646ba1da2d876dfcb7e2cfe0ac87532ede08ba61914b9b662540ea465e4e19af","engineRevision":"sha256:2aafadae4f9a2c830d6152e26aa074ee897cd65a4a0a118f4f888556fe215a55","indexDigest":"sha256:6d79d3f41dff0d199f54d898ea21374e62c19da13f19f9765992b42480b8dc07","installerRevision":"sha256:ee0ccd0b4dc0e26818b2e21eb17cd6ddac0f7ec0ffbfb507441adc824c752d3a","liveOverlayBaseDigest":"sha256:67eea036abb3adc54d9c2194cda503ebe021218be6dd2fcc3f6f79afbff21109","liveOverlayDigest":"sha256:9c65741f1bdd9399dcf1adc893db379de6187a7f5bca596ce814274c1c5887cb","platformManifestDigest":"sha256:67eea036abb3adc54d9c2194cda503ebe021218be6dd2fcc3f6f79afbff21109"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"flounder"},"targetKey":"flounder:xfce-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1192144939,"desktop":"xfce","digest":"sha256:26296305a9e213b2280f4bae153183413660139b21df89af889f8e66fb5ac27e","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/flounder:xfce","repository":"ghcr.io/tuna-os/flounder","tag":"xfce"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:c2d0f68a3faeaf76d5cef601fe756bd4920697c8f4bfa91fe7a51ead4776fdf7","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43578319704,"sha":"4cfc114c6add4afc304924f43fc7bbdeddd4a515","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-14T10:09:34Z","reason":null,"receiptDigest":"sha256:87f6f220fd66e96c9282ab460bec7c252fb0d3a372c1f495d1986f2c19e88ad3","receiptImageDigest":"sha256:ec79fa9a7ec9499d09258f39716e3ab162b1356572fd5e879950963b17a5d664","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:c4d9151f072a25d4b059673b54e69e04d5e4f63aa6878840c2c6acedc920b73a","engineRevision":"sha256:2aafadae4f9a2c830d6152e26aa074ee897cd65a4a0a118f4f888556fe215a55","indexDigest":null,"installerRevision":"sha256:ee0ccd0b4dc0e26818b2e21eb17cd6ddac0f7ec0ffbfb507441adc824c752d3a","liveOverlayBaseDigest":"sha256:ec79fa9a7ec9499d09258f39716e3ab162b1356572fd5e879950963b17a5d664","liveOverlayDigest":"sha256:6dd6281ebf954fda4acffc3feb66f57ff03ee6c25b4bbbff979ff58614ffd3bc","platformManifestDigest":"sha256:ec79fa9a7ec9499d09258f39716e3ab162b1356572fd5e879950963b17a5d664"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce","hardwareScope":"generic","platform":"linux/amd64","variant":"flounder"},"targetKey":"flounder:xfce:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1809563650,"desktop":"","digest":"sha256:0c4bc1602eb0b7711e0d0b336186a0f4223b930b3c242ffd258a6260d6769a4a","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/grouper:base","repository":"ghcr.io/tuna-os/grouper","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:9b1a8de6916c85a4e114d8bc13d50f5723f6ab35b5c31ae3ec719fa94a83f93e","engineRevision":null,"indexDigest":"sha256:fae8b04901f6866075b94b473515f8bc71cdf719eaf4e25103e0a30f7fed3c7c","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:0c4bc1602eb0b7711e0d0b336186a0f4223b930b3c242ffd258a6260d6769a4a"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base","hardwareScope":"generic","platform":"linux/amd64","variant":"grouper"},"targetKey":"grouper:base:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1803259612,"desktop":"","digest":"sha256:d8b1c3a97b09a19491969cb005aa43b41f62dbe66df42dc12970937102df9002","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/grouper:base","repository":"ghcr.io/tuna-os/grouper","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:5efbd521a8bb44a151720a7014ee7990a0c1d98429708860cd22975935f89fd7","engineRevision":null,"indexDigest":"sha256:fae8b04901f6866075b94b473515f8bc71cdf719eaf4e25103e0a30f7fed3c7c","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:d8b1c3a97b09a19491969cb005aa43b41f62dbe66df42dc12970937102df9002"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"base","hardwareScope":"generic","platform":"linux/arm64","variant":"grouper"},"targetKey":"grouper:base:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2235446929,"desktop":"cosmic","digest":"sha256:33061e4ac1a2141fc1c614553d0766576acad9d30a21d6df921f3c4e5af5915a","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/grouper:cosmic","repository":"ghcr.io/tuna-os/grouper","tag":"cosmic"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:2b5d9705850b5074c8b4859edf5126f3e50c477167ffd79ff09490180bfecdd7","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43519057122,"sha":"72d171d2cd8b8be431201f787f453bb3e957aeb2","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-14T00:24:57Z","reason":null,"receiptDigest":"sha256:238702a37a21397093f8b97ff9da9a517c5a614137b4d5d8ea866fa7746a4e09","receiptImageDigest":"sha256:57257478453b6af5567852d8ed39d586df4f3a0a0fbdddfa53716a2d13b55346","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:baab1057092e02cc32d9a6815acd8389b05ea74417435e7588d177b711d55fc6","engineRevision":"sha256:399389ecea74de0b9fe8495766a6e33a3592675e2106600f90ea44ae023a1bdd","indexDigest":"sha256:348c5dd14d04fb81dd50165146ede6ff54bef7a376541ba1e9180cbb7323f559","installerRevision":"sha256:4170e55bcf2ae01ec21ffd2c17a52228e4ffc779f6a4802a498fb3c78a06aa99","liveOverlayBaseDigest":"sha256:57257478453b6af5567852d8ed39d586df4f3a0a0fbdddfa53716a2d13b55346","liveOverlayDigest":"sha256:659bc287677767fc86511860788edd66ae36c013e2a78744f9e166924c52f62d","platformManifestDigest":"sha256:57257478453b6af5567852d8ed39d586df4f3a0a0fbdddfa53716a2d13b55346"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"cosmic","hardwareScope":"generic","platform":"linux/amd64","variant":"grouper"},"targetKey":"grouper:cosmic:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2190703186,"desktop":"gnome","digest":"sha256:a50c355f40c59f0934f881a31d2a6f6a1c99060673c7faf10d12b71c2fe16194","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/grouper:gnome-asahi","repository":"ghcr.io/tuna-os/grouper","tag":"gnome-asahi"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:2b5ce95c5a4dd6aa18b186c0debf35b1f88c6b5baa7386941a6422bf26343c37","engineRevision":null,"indexDigest":"sha256:2677c87b277d3d6805f83b7b61be31d30891bec6309fb9fce24332bd1642a032","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:a50c355f40c59f0934f881a31d2a6f6a1c99060673c7faf10d12b71c2fe16194"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"gnome-asahi","hardwareScope":"apple-silicon","platform":"linux/arm64","variant":"grouper"},"targetKey":"grouper:gnome-asahi:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2183443292,"desktop":"gnome","digest":"sha256:483f7794341f67a9c81376baf67d508bcb2122c4d237fdda41a7c79e45d09704","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/grouper:gnome-zfs","repository":"ghcr.io/tuna-os/grouper","tag":"gnome-zfs"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:8848b41054fb326d88caf92430b7e08dd55c788d5815c75d7c6791897aaf989a","engineRevision":null,"indexDigest":"sha256:8e6b0ac10dffdbe0514dd9ae7fb412e8777149f2d009d5df3e89be8bb03ee68a","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:483f7794341f67a9c81376baf67d508bcb2122c4d237fdda41a7c79e45d09704"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome-zfs","hardwareScope":"generic","platform":"linux/amd64","variant":"grouper"},"targetKey":"grouper:gnome-zfs:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2171897895,"desktop":"gnome","digest":"sha256:e84f79fa1fca1013023ec835539e0632281f23e9c689e966e1455f2a9a0cfdc4","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/grouper:gnome-zfs","repository":"ghcr.io/tuna-os/grouper","tag":"gnome-zfs"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:eb647f4e61c5260a7bd1c1bf89839a9c5f50c24722976a61048dc99d792200cd","engineRevision":null,"indexDigest":"sha256:8e6b0ac10dffdbe0514dd9ae7fb412e8777149f2d009d5df3e89be8bb03ee68a","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:e84f79fa1fca1013023ec835539e0632281f23e9c689e966e1455f2a9a0cfdc4"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"gnome-zfs","hardwareScope":"generic","platform":"linux/arm64","variant":"grouper"},"targetKey":"grouper:gnome-zfs:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2285149279,"desktop":"gnome","digest":"sha256:c1158f9d0d7050d915e137b562526e6cf06ccd0a67bdc253864d75a3c3715f76","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/grouper:gnome","repository":"ghcr.io/tuna-os/grouper","tag":"gnome"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:aba6124e6cc99f9a945bc852a68800389d2677b5cbc0490950068d9f4e0e1fda","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43189769843,"sha":"8908022434d08fe8ba3c603eb24aebbad4332e31","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-12T10:36:12Z","reason":null,"receiptDigest":"sha256:afbf6cc65fd841cad1cbbc8f508048bddd4ce7e5b288e4c03e962834dc7f6990","receiptImageDigest":"sha256:fae8a52a6ba28ca7a2bdb4a6b14f574947ddd275038ade3f21b32b763d4cf9c4","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:5517e7996dbcfe3b16f6a4b106a8b604a7b79a93c4eb801d6d1a5d45b946d1c7","engineRevision":"sha256:0d7d21ccf19fb0b6f8578f34bcc085578ee698ea2db6f075e255ea992599d26a","indexDigest":"sha256:2689524279e30ef7969a6b1230459c6b86a3399211b209fa3bf4e9454f502a5f","installerRevision":"sha256:ff28c254d0f0c3fc303cdcd2d7cae1632a55e6f92f1f887c4c6f00559d82417b","liveOverlayBaseDigest":"sha256:fae8a52a6ba28ca7a2bdb4a6b14f574947ddd275038ade3f21b32b763d4cf9c4","liveOverlayDigest":"sha256:b7a11d52258d9038bb53ab367857c1ffe952a621b51376a8c8e7925cbc8ecb5b","platformManifestDigest":"sha256:fae8a52a6ba28ca7a2bdb4a6b14f574947ddd275038ade3f21b32b763d4cf9c4"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome","hardwareScope":"generic","platform":"linux/amd64","variant":"grouper"},"targetKey":"grouper:gnome:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2273710662,"desktop":"gnome","digest":"sha256:6db70818e57d6503375c6b19a565a22179d541f5797c3198ed488a43aa32e265","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/grouper:gnome","repository":"ghcr.io/tuna-os/grouper","tag":"gnome"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:667c0d60a003d245c2e337a3d5ea631452b541b606b1540f7f4fc70fc5b7c59b","engineRevision":null,"indexDigest":"sha256:a90914cd5b999f9c73e063b93f3b0468fb0a8ec75140539132b992d3585385fc","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:6db70818e57d6503375c6b19a565a22179d541f5797c3198ed488a43aa32e265"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"gnome","hardwareScope":"generic","platform":"linux/arm64","variant":"grouper"},"targetKey":"grouper:gnome:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2108952996,"desktop":"kde","digest":"sha256:c98c8958a7f7471e622a002ba29101c08ca918deedfce55cec46a4f4b4417447","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/grouper:kde","repository":"ghcr.io/tuna-os/grouper","tag":"kde"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:a85f8b7e73cce49738a06949073f8736e3913200f79a6421a2c4bd51e18aa396","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43599944357,"sha":"e6547558a9ab67b4453ce5f05fc9e8c22db98d19","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-14T14:51:31Z","reason":null,"receiptDigest":"sha256:135c899586537d5f810579294e013ec094dfcb783d95f868187acd88f9171c7e","receiptImageDigest":"sha256:7e2341f30f8b26583272617a292666081d7ab0ae706da42338c6a59bb7cdff28","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:58ecb34e44cd889ccadce72af4244348e8fc7d47d1c587b935424e9aa819a91e","engineRevision":"sha256:53f9d21b2cbc2d87cfb012ce613f6e9b7e94374c80ca20ead678d2ecadedc550","indexDigest":"sha256:91c7557ad174a310a0b8e0b850f951c4b07b6afc7c0b81168fd9c65c950249c2","installerRevision":"sha256:393513f6ce1008c0ad4453ed631bed8376f78b0a540d2093c78af0d5d05c184d","liveOverlayBaseDigest":"sha256:7e2341f30f8b26583272617a292666081d7ab0ae706da42338c6a59bb7cdff28","liveOverlayDigest":"sha256:3434ad0176260d0d2edba8d1bbc654fe8022683ce66a811fdc4d01c37b2c889b","platformManifestDigest":"sha256:7e2341f30f8b26583272617a292666081d7ab0ae706da42338c6a59bb7cdff28"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde","hardwareScope":"generic","platform":"linux/amd64","variant":"grouper"},"targetKey":"grouper:kde:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2099948869,"desktop":"kde","digest":"sha256:a86ed3404401398430e5ecb6fdc31362cd527cb730062770ec29110de0968172","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/grouper:kde","repository":"ghcr.io/tuna-os/grouper","tag":"kde"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:54b1056328f1f5d23271d76ff7b0923fafcd768efd4d6585acf1588d1c5ea2c0","engineRevision":null,"indexDigest":"sha256:b52919fa77a1e203dba9f887fc07f632afb3f5827095d9e950c661895d5e7d61","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:a86ed3404401398430e5ecb6fdc31362cd527cb730062770ec29110de0968172"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"kde","hardwareScope":"generic","platform":"linux/arm64","variant":"grouper"},"targetKey":"grouper:kde:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2270708266,"desktop":"tuna","digest":"sha256:c8f703151a8e5a034c1bf3810e11e3120f23e51604e66c2f5f719e81acdbafd4","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/grouper:tuna","repository":"ghcr.io/tuna-os/grouper","tag":"tuna"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:31e4922dfb33fe1bb6c441583e8b5c53a08cc47c14b34c949b90ebea7c0f31cc","engineRevision":null,"indexDigest":"sha256:9edc60b9de7c49259ce88c2ce5ba3db9a4c83b4ffb925d3c40848c12e689bbf4","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:c8f703151a8e5a034c1bf3810e11e3120f23e51604e66c2f5f719e81acdbafd4"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"tuna","hardwareScope":"generic","platform":"linux/amd64","variant":"grouper"},"targetKey":"grouper:tuna:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1862306425,"desktop":"xfce","digest":"sha256:00e8be764f85f178ea3b67c11ac8ba4071f2e875e13e7d238ab1fe53a9cad0c3","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/grouper:xfce","repository":"ghcr.io/tuna-os/grouper","tag":"xfce"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:aed05d9f3587c17ba7b5f2db09816bed220e40ba6a24f11ae060ec557aaa1917","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43557268642,"sha":"831fc83424951bedb0931b77110c207e0d6bc91f","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-14T05:52:06Z","reason":null,"receiptDigest":"sha256:fe1a8039e03c5b873a19497bd233b1b2f4ab04822031d9b7775e00242906d97c","receiptImageDigest":"sha256:e304a89b252c09e0eaace087ea43068d536d4a333ffb171378c508afbf9a5702","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:74d3b997c375e0d226d8448aaa8fc2c881d14538b07f973d89fe5eb02731ac60","engineRevision":"sha256:2aafadae4f9a2c830d6152e26aa074ee897cd65a4a0a118f4f888556fe215a55","indexDigest":"sha256:d2d3539c5d13ae46c0faf5b46db1426ecb3539e0467fe6e5c6b05b24c40ae780","installerRevision":"sha256:ee0ccd0b4dc0e26818b2e21eb17cd6ddac0f7ec0ffbfb507441adc824c752d3a","liveOverlayBaseDigest":"sha256:e304a89b252c09e0eaace087ea43068d536d4a333ffb171378c508afbf9a5702","liveOverlayDigest":"sha256:dded6b62d0678935cc6d14f10290d681d8a525b1818cbc5ffe19cb538ca3cd13","platformManifestDigest":"sha256:e304a89b252c09e0eaace087ea43068d536d4a333ffb171378c508afbf9a5702"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce","hardwareScope":"generic","platform":"linux/amd64","variant":"grouper"},"targetKey":"grouper:xfce:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1855232213,"desktop":"xfce","digest":"sha256:c04c06692e51634715d77cb074953d8c6347951d63872e0c5857d7e50d868c17","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/grouper:xfce","repository":"ghcr.io/tuna-os/grouper","tag":"xfce"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:320ea9980b145d38a3f6e737105393bb28f010ae9d04ceb991810ee96df1992a","engineRevision":null,"indexDigest":"sha256:2fd5bd5cc8267a77eed1a7fdc5083740be93b4637b6fcc18bf5873f6b072d21f","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:c04c06692e51634715d77cb074953d8c6347951d63872e0c5857d7e50d868c17"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"xfce","hardwareScope":"generic","platform":"linux/arm64","variant":"grouper"},"targetKey":"grouper:xfce:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2961841484,"desktop":"","digest":"sha256:14e49b47da508fc196874ffd4b256d492fc3df99aacd655ed8f8b46bbd2f6b3f","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"emerge","repoFamily":"gentoo"},"publication":{"ref":"ghcr.io/tuna-os/guppy:base","repository":"ghcr.io/tuna-os/guppy","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:e2397787bdc63d962c103828684bff082955afed1f2c2ecc779f6bf30fcf00b8","engineRevision":null,"indexDigest":"sha256:e8b5355aad204163afd2e778fc66581d5dc6752179696ac4e49521e643784f1e","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:14e49b47da508fc196874ffd4b256d492fc3df99aacd655ed8f8b46bbd2f6b3f"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base","hardwareScope":"generic","platform":"linux/amd64","variant":"guppy"},"targetKey":"guppy:base:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3397451003,"desktop":"gnome","digest":"sha256:921950c202919186ddb01a2204218c0c7e2f71212e434894189d2ce7d55afdec","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"emerge","repoFamily":"gentoo"},"publication":{"ref":"ghcr.io/tuna-os/guppy:gnome","repository":"ghcr.io/tuna-os/guppy","tag":"gnome"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:7701a7dffc51fae827aab1c6e60a6e2eaa2c9594b7675472490ddfe2767192f6","engineRevision":null,"indexDigest":"sha256:3ac3d77182d8e1fc39427ac48a0a60b07ffcccb7ec4c84aac97f77f508465ef7","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:921950c202919186ddb01a2204218c0c7e2f71212e434894189d2ce7d55afdec"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome","hardwareScope":"generic","platform":"linux/amd64","variant":"guppy"},"targetKey":"guppy:gnome:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3895279384,"desktop":"kde","digest":"sha256:348f99c2a47a78d3725bc2256fda9a631d8705ef79805ac0d645c299357422ba","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"emerge","repoFamily":"gentoo"},"publication":{"ref":"ghcr.io/tuna-os/guppy:kde","repository":"ghcr.io/tuna-os/guppy","tag":"kde"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:891bd1b906f903ebaf2003fb6b56f9b4820bac83ec94c04f103e4aeb7cb9b046","engineRevision":null,"indexDigest":"sha256:ff6ecfb5ae2808c40f2a878c401c5da14e17b2b8cdb37016d9e779d49e5f510c","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:348f99c2a47a78d3725bc2256fda9a631d8705ef79805ac0d645c299357422ba"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde","hardwareScope":"generic","platform":"linux/amd64","variant":"guppy"},"targetKey":"guppy:kde:linux/amd64"},{"availability":{"available":false,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":false,"compressedSize":0,"desktop":"tuna","digest":null,"hasSdBoot":false,"kernelVer":"","layerCount":0,"pkgManager":"","repoFamily":""},"publication":{"ref":"ghcr.io/tuna-os/guppy:tuna","repository":"ghcr.io/tuna-os/guppy","tag":"tuna"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"missing-platform-descriptor","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":null,"engineRevision":null,"indexDigest":null,"installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":null},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"tuna","hardwareScope":"generic","platform":"linux/amd64","variant":"guppy"},"targetKey":"guppy:tuna:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3047379311,"desktop":"xfce","digest":"sha256:a3a2ff2e92b080ffbc8b1572f1c8fe969d1379bfa5c6ca895ff8c64a578adc65","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"emerge","repoFamily":"gentoo"},"publication":{"ref":"ghcr.io/tuna-os/guppy:xfce","repository":"ghcr.io/tuna-os/guppy","tag":"xfce"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:4e8a68a2f2278954e6c0e323fc2627b6fa0753678df192479c2d301a1a6c304d","engineRevision":null,"indexDigest":"sha256:2730c53067c574e92b6bce033f673c7a0b3bf490be2bd8eec5619fbee7f2aa0d","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:a3a2ff2e92b080ffbc8b1572f1c8fe969d1379bfa5c6ca895ff8c64a578adc65"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce","hardwareScope":"generic","platform":"linux/amd64","variant":"guppy"},"targetKey":"guppy:xfce:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":892808457,"desktop":"","digest":"sha256:b926a034397e9f2d1a0f93fd11aef7b34ac83fd25d8c5fda3e07ac35be61ef43","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/hummingbird:base","repository":"ghcr.io/tuna-os/hummingbird","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:df2c892ecb1155a33576b2b85f70968e203cc1b124e198545b83ba6c91548b85","engineRevision":null,"indexDigest":"sha256:cc583949255830472c9a39395ac598c93d73ea343ff83adeb746840c2e13c60c","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:b926a034397e9f2d1a0f93fd11aef7b34ac83fd25d8c5fda3e07ac35be61ef43"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base","hardwareScope":"generic","platform":"linux/amd64","variant":"hummingbird"},"targetKey":"hummingbird:base:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2044429888,"desktop":"cosmic","digest":"sha256:bd1fadda9bc60112568439bcf1114814415c7505fb9f2010b54a51b934408369","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/hummingbird:cosmic","repository":"ghcr.io/tuna-os/hummingbird","tag":"cosmic"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:4cfba5d4e15066dfe9027ce987a98a5230197054ff26862770e871c88268c99a","engineRevision":null,"indexDigest":"sha256:9c7bdcae3e505b00aa3ad48d923022292ec9b16c847792ae04b261050bbe051b","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:bd1fadda9bc60112568439bcf1114814415c7505fb9f2010b54a51b934408369"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"cosmic","hardwareScope":"generic","platform":"linux/amd64","variant":"hummingbird"},"targetKey":"hummingbird:cosmic:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2141569364,"desktop":"gnome","digest":"sha256:459df4f2a1b7b81cacb60ca0588d6565e766088f65f53facc04c0a8468355c1a","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/hummingbird:gnome","repository":"ghcr.io/tuna-os/hummingbird","tag":"gnome"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:1f5954265e43f78494c2b30dbc356fe75a30282f70809b6db60348f106fc66f4","engineRevision":null,"indexDigest":"sha256:7b2a6d93633a1e7f319da6037ecfe8ee98f7c4317223cf74c76066b558c92b72","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:459df4f2a1b7b81cacb60ca0588d6565e766088f65f53facc04c0a8468355c1a"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome","hardwareScope":"generic","platform":"linux/amd64","variant":"hummingbird"},"targetKey":"hummingbird:gnome:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1933871575,"desktop":"tuna","digest":"sha256:805e4e972d8563c624128b18a36647f8f30deb162e30dfc4ca7c180999ae1a71","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/hummingbird:tuna","repository":"ghcr.io/tuna-os/hummingbird","tag":"tuna"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:a3041ff34620f066b35f6c513c7a4558fbb28a14b6bd1b633b9df77f5cbf126d","engineRevision":null,"indexDigest":"sha256:741c67fd75b92cf873a18a15f66813e2bd7e64c1f7dced42c63a1ee0a8b03e47","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:805e4e972d8563c624128b18a36647f8f30deb162e30dfc4ca7c180999ae1a71"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"tuna","hardwareScope":"generic","platform":"linux/amd64","variant":"hummingbird"},"targetKey":"hummingbird:tuna:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1697400892,"desktop":"","digest":"sha256:82f5d0f983f20bb30025f58659653670c7a529f0cdb06a70f95728f9a6fa9278","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"pacman","repoFamily":"arch"},"publication":{"ref":"ghcr.io/tuna-os/marlin:base","repository":"ghcr.io/tuna-os/marlin","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:ed7c24a07d7beebc66cd099bc7460673d9430db6064b7fd35d834687c1d82f1a","engineRevision":null,"indexDigest":"sha256:fdd08f87311e7812fa3eff2b5ea720b0c17d2bbe3ed125a9afe97e375de13632","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:82f5d0f983f20bb30025f58659653670c7a529f0cdb06a70f95728f9a6fa9278"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base","hardwareScope":"generic","platform":"linux/amd64","variant":"marlin"},"targetKey":"marlin:base:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1536909243,"desktop":"","digest":"sha256:301f0b717dbb1fcd0f3a6dbdd11981f8c4be98306b9a94587059a7b5df3a669c","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"pacman","repoFamily":"arch"},"publication":{"ref":"ghcr.io/tuna-os/marlin:base","repository":"ghcr.io/tuna-os/marlin","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:1e1c0e72868effb81da76dda030d1a035b3d064db13b653d710436615b7dbe54","engineRevision":null,"indexDigest":"sha256:fdd08f87311e7812fa3eff2b5ea720b0c17d2bbe3ed125a9afe97e375de13632","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:301f0b717dbb1fcd0f3a6dbdd11981f8c4be98306b9a94587059a7b5df3a669c"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"base","hardwareScope":"generic","platform":"linux/arm64","variant":"marlin"},"targetKey":"marlin:base:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3329954040,"desktop":"cosmic","digest":"sha256:aeb7fe07b2ff14e5fa8702854026b1c771d482742323b24fe222738be0eff34a","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"pacman","repoFamily":"arch"},"publication":{"ref":"ghcr.io/tuna-os/marlin:cosmic-cachyos","repository":"ghcr.io/tuna-os/marlin","tag":"cosmic-cachyos"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:95d51b499ba008b4f605928030998a484ee7bb15f9115705a7766b31ffd97bff","engineRevision":null,"indexDigest":"sha256:951b647bf9ab53806836091169bfbe90f3e3cc6e1cec1d1ee2d2cc437c93cbc9","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:aeb7fe07b2ff14e5fa8702854026b1c771d482742323b24fe222738be0eff34a"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"cosmic-cachyos","hardwareScope":"generic","platform":"linux/amd64","variant":"marlin"},"targetKey":"marlin:cosmic-cachyos:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3843696637,"desktop":"cosmic","digest":"sha256:bd747c8e518935f45f945959f7e3468696fc3c6c88e31a6bc138f436a5664e88","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"pacman","repoFamily":"arch"},"publication":{"ref":"ghcr.io/tuna-os/marlin:cosmic-nvidia","repository":"ghcr.io/tuna-os/marlin","tag":"cosmic-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"inherited-live-overlay-stale","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:fc7598dcf5f42f7f5d48513377189d46b03f680d6bc504edac4233a71bef6253","engineRevision":null,"indexDigest":"sha256:a605d4ee59f880acd2ea9c7910a990a8534b8b54fd7d3446d8e22c4a12e6ee11","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:bd747c8e518935f45f945959f7e3468696fc3c6c88e31a6bc138f436a5664e88"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"cosmic-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"marlin"},"targetKey":"marlin:cosmic-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2602358431,"desktop":"cosmic","digest":"sha256:0466442c0426dcf87ccde01a7a3e65e17b3ef4df43c9e59c9fc35af5e2cf8aea","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"pacman","repoFamily":"arch"},"publication":{"ref":"ghcr.io/tuna-os/marlin:cosmic","repository":"ghcr.io/tuna-os/marlin","tag":"cosmic"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:4728da446e8679e89ae8a01b6d80877c44327e448a45058c4e86f8891bc825a3","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43654380939,"sha":"ae345a0a74724a88d7378fdfc93df599744d715b","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-15T01:35:40Z","reason":null,"receiptDigest":"sha256:5fc21622debdc9b82033ff67ad0f59018629760365246602b977b30ed63aaed3","receiptImageDigest":"sha256:44cd3761f44c234edee43028c5cfe9ad97f11985e460941e075663c77bf44c25","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:3e5a7fff45fe6ba2cc4a1b9c18569107ded43b792d241a25dd7a660fda6ee055","engineRevision":"sha256:53f9d21b2cbc2d87cfb012ce613f6e9b7e94374c80ca20ead678d2ecadedc550","indexDigest":"sha256:070db8cdd86926ae5866acce6604437ce6b2e3ad16fa4facc245dd95193f1cfc","installerRevision":"sha256:4170e55bcf2ae01ec21ffd2c17a52228e4ffc779f6a4802a498fb3c78a06aa99","liveOverlayBaseDigest":"sha256:44cd3761f44c234edee43028c5cfe9ad97f11985e460941e075663c77bf44c25","liveOverlayDigest":"sha256:df3c19e40ab4da865d03c79dc87d7aa4c6623b4f7201ed908a9f3e39d065c65f","platformManifestDigest":"sha256:44cd3761f44c234edee43028c5cfe9ad97f11985e460941e075663c77bf44c25"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"cosmic","hardwareScope":"generic","platform":"linux/amd64","variant":"marlin"},"targetKey":"marlin:cosmic:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3346495192,"desktop":"gnome","digest":"sha256:d31621cedc87dbc932eda5b7c03b8fe29d7dcafc442dbc1fe2fab0cf9d436061","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"pacman","repoFamily":"arch"},"publication":{"ref":"ghcr.io/tuna-os/marlin:gnome-cachyos","repository":"ghcr.io/tuna-os/marlin","tag":"gnome-cachyos"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:995e95b8c68303598a1ba72a7726dadc000305b93311cc0b237a088b1207c578","engineRevision":null,"indexDigest":"sha256:68f569d32e7d0eb12b666a56e57ec2f06662883a815b18d6c24ee1b3000754e5","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:d31621cedc87dbc932eda5b7c03b8fe29d7dcafc442dbc1fe2fab0cf9d436061"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome-cachyos","hardwareScope":"generic","platform":"linux/amd64","variant":"marlin"},"targetKey":"marlin:gnome-cachyos:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3860824384,"desktop":"gnome","digest":"sha256:7c6eaccd9bb841dad1f821b37e6d8ea7dddb6cd643bd8c8633a03dfbbc0c47ba","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"pacman","repoFamily":"arch"},"publication":{"ref":"ghcr.io/tuna-os/marlin:gnome-nvidia","repository":"ghcr.io/tuna-os/marlin","tag":"gnome-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"inherited-live-overlay-stale","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:65e8b2abcee358efb90d720c8392f71d7d9bf0c3281af3d8f65b248c02ddc2f0","engineRevision":null,"indexDigest":"sha256:ca275b58f5e3a9a52a0dffca4c875849cf8fac0edd31dd8ba2c31ac187337e80","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:7c6eaccd9bb841dad1f821b37e6d8ea7dddb6cd643bd8c8633a03dfbbc0c47ba"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"marlin"},"targetKey":"marlin:gnome-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2594228790,"desktop":"gnome","digest":"sha256:b38a410cb398e176a013d44c82929f9c841a69bb32f913aa5450c9af1f9c96f2","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"pacman","repoFamily":"arch"},"publication":{"ref":"ghcr.io/tuna-os/marlin:gnome","repository":"ghcr.io/tuna-os/marlin","tag":"gnome"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:d25cd3b19f1a07a325e531a9aa6a76c8154f848028f305e6234aa5ad3ccd85a9","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":42193686727,"sha":"e4ea9748a0f9bea4d800465f51fec9e72c96b42c","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-06T10:52:25Z","reason":null,"receiptDigest":"sha256:b498c186bd64b6de251b70dddb329ad90021f53d85d795009cb68f6667085dd8","receiptImageDigest":"sha256:b71d6ab6e652624676803bfc2f04b985a88c48aa138be84eef42fe5a222d83eb","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:9e1990c1a2fc2615bce8eba94ebe29bbf949278310626b7e77364b553faa7080","engineRevision":"sha256:ca5a07efa6b4dbb145d15c32a777de34c3d9a984f83f6fe8e236ffe5a9038aad","indexDigest":"sha256:244496340ec984f13ce038ca195ad724f5505cfb7cc415af80776ea8def5d0d1","installerRevision":"sha256:ff28c254d0f0c3fc303cdcd2d7cae1632a55e6f92f1f887c4c6f00559d82417b","liveOverlayBaseDigest":"sha256:b71d6ab6e652624676803bfc2f04b985a88c48aa138be84eef42fe5a222d83eb","liveOverlayDigest":"sha256:8317c1621a3a569553317f157a742cb19973e17cd4eb861168eba4e1a401ae61","platformManifestDigest":"sha256:b71d6ab6e652624676803bfc2f04b985a88c48aa138be84eef42fe5a222d83eb"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome","hardwareScope":"generic","platform":"linux/amd64","variant":"marlin"},"targetKey":"marlin:gnome:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2527419621,"desktop":"gnome","digest":"sha256:9e524d23255e841e20227c4d3996b95cc0bd26b7d960c9fc696e21bf0ad11386","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"pacman","repoFamily":"arch"},"publication":{"ref":"ghcr.io/tuna-os/marlin:gnome","repository":"ghcr.io/tuna-os/marlin","tag":"gnome"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:cee5ce2ec6c99ef81c29b0860351fa320af9f9c516f0b8cc71f5ac6f52a0a9c9","engineRevision":null,"indexDigest":"sha256:7af2e721456b3fcccfd6cf51b8ba79d45e73e786ebeaa243826d13521189f289","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:9e524d23255e841e20227c4d3996b95cc0bd26b7d960c9fc696e21bf0ad11386"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"gnome","hardwareScope":"generic","platform":"linux/arm64","variant":"marlin"},"targetKey":"marlin:gnome:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3313368374,"desktop":"kde","digest":"sha256:67f1628e932cfa16164d5430192f81a97c84c8c5c26c31b581d5ee4e3482c83e","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"pacman","repoFamily":"arch"},"publication":{"ref":"ghcr.io/tuna-os/marlin:kde-cachyos","repository":"ghcr.io/tuna-os/marlin","tag":"kde-cachyos"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:78fb8b88461864ea15f6e5d0c18bdc6ee1d89e669788e13af27865946bac4bef","engineRevision":null,"indexDigest":"sha256:ab4cb020e83b93f2b76a84eaee605de8a01e8432cad6b559ebf3582e2d936af5","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:67f1628e932cfa16164d5430192f81a97c84c8c5c26c31b581d5ee4e3482c83e"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde-cachyos","hardwareScope":"generic","platform":"linux/amd64","variant":"marlin"},"targetKey":"marlin:kde-cachyos:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3823504047,"desktop":"kde","digest":"sha256:7c6aca2caa6de424b33dd39243861a0849d114f59b20e54cd229d3d433281b2b","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"pacman","repoFamily":"arch"},"publication":{"ref":"ghcr.io/tuna-os/marlin:kde-nvidia","repository":"ghcr.io/tuna-os/marlin","tag":"kde-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"inherited-live-overlay-stale","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:17696bcd1271c7ad7e0ceb7dbf2330360dfa0aeadd23f857159e049446f3c8d6","engineRevision":null,"indexDigest":"sha256:05112490da08977a89250eba77ff43c10a604fbc0d11d39c7db66e9006bcf425","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:7c6aca2caa6de424b33dd39243861a0849d114f59b20e54cd229d3d433281b2b"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"marlin"},"targetKey":"marlin:kde-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2554494130,"desktop":"kde","digest":"sha256:80abbd4ec8ba22818aadf86d352d098bc9096e114383d69cde087bebbdfeda99","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"pacman","repoFamily":"arch"},"publication":{"ref":"ghcr.io/tuna-os/marlin:kde","repository":"ghcr.io/tuna-os/marlin","tag":"kde"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:1a3da76fd9b2c792ac73c96fdf2ff33f076736f7a039b3fa9a673ed4931f9f6c","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43802703619,"sha":"79f5979d951f65ebc6a95dc27b0db8320834bbf3","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-16T06:10:04Z","reason":null,"receiptDigest":"sha256:09d2041d9c546a524828316280459548fa17addf14546cd8d1a7f3eb40d65b04","receiptImageDigest":"sha256:f7b72883eab4c4644d73b51c7dbaa9644efa66bf9ef28169f68928e9d06199e9","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:20d4a69f0f4081728b42e8e6f8d6d5f4a78c03b59acd1ecde582b249495ad76b","engineRevision":"sha256:53f9d21b2cbc2d87cfb012ce613f6e9b7e94374c80ca20ead678d2ecadedc550","indexDigest":"sha256:2077b434805afbaae5cc0cb170c476d7287e09c47c51f5403ce7fda72b7d921e","installerRevision":"sha256:4c76e9ca635c52693ee432fffb17573fe05dd5bf7f136761c2749b6a57788a16","liveOverlayBaseDigest":"sha256:f7b72883eab4c4644d73b51c7dbaa9644efa66bf9ef28169f68928e9d06199e9","liveOverlayDigest":"sha256:a09b058122aeec06172454adf9762972e1747d9332dbfb27ef244f7a175928ee","platformManifestDigest":"sha256:f7b72883eab4c4644d73b51c7dbaa9644efa66bf9ef28169f68928e9d06199e9"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde","hardwareScope":"generic","platform":"linux/amd64","variant":"marlin"},"targetKey":"marlin:kde:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2813537564,"desktop":"niri","digest":"sha256:a54111578cc21747e9a9cafa551dbcc650b4dc94d5ff7385be09aaa9392b2209","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"pacman","repoFamily":"arch"},"publication":{"ref":"ghcr.io/tuna-os/marlin:niri-cachyos","repository":"ghcr.io/tuna-os/marlin","tag":"niri-cachyos"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:d37b9154baf4070aa0b83c55503e72edbdb9e09159c0df016e87aaaa8bab7f8e","engineRevision":null,"indexDigest":"sha256:83af640ba4bba7ae0bcf8bee09ce300f422984ad20a5de3d62faa8812eb810e6","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:a54111578cc21747e9a9cafa551dbcc650b4dc94d5ff7385be09aaa9392b2209"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"niri-cachyos","hardwareScope":"generic","platform":"linux/amd64","variant":"marlin"},"targetKey":"marlin:niri-cachyos:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3326704881,"desktop":"niri","digest":"sha256:1f5d7b3fde3e1d3a9a1aa1bba002933d3cf99055bc620a8f1c5cb20dec41bb0e","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"pacman","repoFamily":"arch"},"publication":{"ref":"ghcr.io/tuna-os/marlin:niri-nvidia","repository":"ghcr.io/tuna-os/marlin","tag":"niri-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"inherited-live-overlay-stale","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:f31dd19123dd7dca009d0ddc416bd646725b03c42eadef7019adcf4391b84104","engineRevision":null,"indexDigest":"sha256:51b52a49beeb0ce7aacc25816bb51f0c1a39583c8ccfada320e44c9fc655f5a0","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:1f5d7b3fde3e1d3a9a1aa1bba002933d3cf99055bc620a8f1c5cb20dec41bb0e"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"niri-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"marlin"},"targetKey":"marlin:niri-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2085974904,"desktop":"niri","digest":"sha256:e4627c7cdcc09497a3511824e9d1f66d3121c8ea4ea1ec644797582e3f91ef93","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"pacman","repoFamily":"arch"},"publication":{"ref":"ghcr.io/tuna-os/marlin:niri","repository":"ghcr.io/tuna-os/marlin","tag":"niri"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:9debc653ba97368d9395b912d44df977a15d647192bfb6f57d9e4f31e7cd194f","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":44587507502,"sha":"c95c720eadb2df56753c2281a6cd002be4b133e4","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-19T20:27:52Z","reason":null,"receiptDigest":"sha256:e75dee133728be9fb1828156177749b822f60f8bcc70fc3ddf96b0ead9f58104","receiptImageDigest":"sha256:e8156e79b7d276286f7ee79d52a552981c86a6b3a92a160a158b385041e449a7","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:35541b3ec08ea0116c14f9e1fa2f8c5894dc7f1c312916694d1a13262ce59540","engineRevision":"sha256:b7373922a826a803b410da2a7f8a6aaaa4a928cc09ebca363bef70074c590d1a","indexDigest":"sha256:75b1aa364add48686132276cf5e93b5b21f444a8c41cafd9b167a28fae3b2241","installerRevision":"sha256:2c2ead817afe45a81dab766fb8f2cd7b6aca1175ab1f195fc7bbfc5696490a05","liveOverlayBaseDigest":"sha256:e8156e79b7d276286f7ee79d52a552981c86a6b3a92a160a158b385041e449a7","liveOverlayDigest":"sha256:7f516c51c761891ee5d96ecabdf3cea298f56fd70a25c993bf65ea161db2a843","platformManifestDigest":"sha256:e8156e79b7d276286f7ee79d52a552981c86a6b3a92a160a158b385041e449a7"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"niri","hardwareScope":"generic","platform":"linux/amd64","variant":"marlin"},"targetKey":"marlin:niri:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2346981591,"desktop":"pantheon","digest":"sha256:63e5a77a35b0ab28aeecfb25480f60108679d74ad0afda6b75d4f1026556a7c1","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"pacman","repoFamily":"arch"},"publication":{"ref":"ghcr.io/tuna-os/marlin:pantheon","repository":"ghcr.io/tuna-os/marlin","tag":"pantheon"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:0a50e8bfb380c625995206c4f2e0502bebcc986d85b769b1a8f7686f2a826cc1","engineRevision":null,"indexDigest":"sha256:85340ff77deac20e4d46579a4cbea67653e258f541aebeb5c7f03f5607ea5c35","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:63e5a77a35b0ab28aeecfb25480f60108679d74ad0afda6b75d4f1026556a7c1"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"pantheon","hardwareScope":"generic","platform":"linux/amd64","variant":"marlin"},"targetKey":"marlin:pantheon:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2915722564,"desktop":"tuna","digest":"sha256:89f11b702eb371cb2133bb46863999e555b8a76cb0b77e332fb1cc71013814c1","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"pacman","repoFamily":"arch"},"publication":{"ref":"ghcr.io/tuna-os/marlin:tuna","repository":"ghcr.io/tuna-os/marlin","tag":"tuna"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:c11f679e6b1dd2ecf64468f02ccb16cd45d9f77db1c22ef8badfc29570df216f","engineRevision":null,"indexDigest":"sha256:1b5268ec2f485c667c75c90ea8810090c9edfed68f318c655eb6ad498bb5df60","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:89f11b702eb371cb2133bb46863999e555b8a76cb0b77e332fb1cc71013814c1"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"tuna","hardwareScope":"generic","platform":"linux/amd64","variant":"marlin"},"targetKey":"marlin:tuna:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2642022163,"desktop":"xfce","digest":"sha256:033b240578cd0adecef86e47c1a3e0cb29a4e300264bf50f9c6c1d6df80a9240","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"pacman","repoFamily":"arch"},"publication":{"ref":"ghcr.io/tuna-os/marlin:xfce-cachyos","repository":"ghcr.io/tuna-os/marlin","tag":"xfce-cachyos"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:5e42d451ab599cf5c88e1cbf2bf26d249629c0cbf90044117c60cf281e204861","engineRevision":null,"indexDigest":"sha256:300bcf08cb82836973727de34fd900fa4da6c3d1f5d9b478f32613d72c62a95a","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:033b240578cd0adecef86e47c1a3e0cb29a4e300264bf50f9c6c1d6df80a9240"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce-cachyos","hardwareScope":"generic","platform":"linux/amd64","variant":"marlin"},"targetKey":"marlin:xfce-cachyos:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3155412729,"desktop":"xfce","digest":"sha256:a6a625ed622b51144c16c72d0a93c0bdcdbc5f9196cd9e60f9cda106b66aabc6","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"pacman","repoFamily":"arch"},"publication":{"ref":"ghcr.io/tuna-os/marlin:xfce-nvidia","repository":"ghcr.io/tuna-os/marlin","tag":"xfce-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"inherited-live-overlay-stale","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:d63f521ac629de41de0115a4639a5e6fed6350eb215ee938d8342992c24bcb6c","engineRevision":null,"indexDigest":"sha256:140713a09e6c779ef655589536d8cdd95199d9345ed25daa24591042ac801c33","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:a6a625ed622b51144c16c72d0a93c0bdcdbc5f9196cd9e60f9cda106b66aabc6"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"marlin"},"targetKey":"marlin:xfce-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1913714979,"desktop":"xfce","digest":"sha256:8e97559ab87cf2c583f7ad1178dbe767e8f929b1c6da5bc72da7afc84edf5d2e","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"pacman","repoFamily":"arch"},"publication":{"ref":"ghcr.io/tuna-os/marlin:xfce","repository":"ghcr.io/tuna-os/marlin","tag":"xfce"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:cac2b2b5c6adaf68d15f2c800764ddd0b3ce08781ebffff129d5fc1ad5bdd89a","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43782928046,"sha":"b4b771786b6f009a82ccff7f421d8575ff09038d","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-16T02:48:46Z","reason":null,"receiptDigest":"sha256:32c353b0e77f389e601e09602015d310834afc58a49dca94f168b85d58cd3d9d","receiptImageDigest":"sha256:15121a4a975e48eeca8ffdd746e6785094ae818b6b2d9541c818dffe3b40f404","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:08cfc29fa70e8d25aebc8a21de7cecb4f49ab934db9b8d0d2a5c865d272e4b72","engineRevision":"sha256:53f9d21b2cbc2d87cfb012ce613f6e9b7e94374c80ca20ead678d2ecadedc550","indexDigest":"sha256:e2159afc578488f992f5fdc1db8f7717d943f4b28c1ee0e47284bb4ad98dae45","installerRevision":"sha256:1333f2fb7c44f20be82cee46cbc23b0eebc19a8be7e3f31f7e8739036ff772a3","liveOverlayBaseDigest":"sha256:15121a4a975e48eeca8ffdd746e6785094ae818b6b2d9541c818dffe3b40f404","liveOverlayDigest":"sha256:6bbb42ad6c761ff742647c6dd73d07c321c87efcb5fdcac9691ac8679d0a5140","platformManifestDigest":"sha256:15121a4a975e48eeca8ffdd746e6785094ae818b6b2d9541c818dffe3b40f404"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce","hardwareScope":"generic","platform":"linux/amd64","variant":"marlin"},"targetKey":"marlin:xfce:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1704720839,"desktop":"","digest":"sha256:3f6c703a4f132ad8144413044bbb63b275be973c25c9256a1f7d6eda9d3d6849","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"zypper","repoFamily":"opensuse"},"publication":{"ref":"ghcr.io/tuna-os/sailfin:base","repository":"ghcr.io/tuna-os/sailfin","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:4a1793e007af18b10a8ba0b0ecc9927c9bc72711fd580bb884f8774d6bf4ce88","engineRevision":null,"indexDigest":"sha256:365c28e932130fbaa19f3e6513ec21bc050a6d9ba16a355d72578baa252e8391","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:3f6c703a4f132ad8144413044bbb63b275be973c25c9256a1f7d6eda9d3d6849"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base","hardwareScope":"generic","platform":"linux/amd64","variant":"sailfin"},"targetKey":"sailfin:base:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1732073507,"desktop":"","digest":"sha256:985cf354c0c407db4a9ec479589f77045621cdeeba0ee4296bccb80f686c48c8","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"zypper","repoFamily":"opensuse"},"publication":{"ref":"ghcr.io/tuna-os/sailfin:base","repository":"ghcr.io/tuna-os/sailfin","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:2beece5e3da5b24d4bbdb31023788706f65caa972cbac3326eab0c6ba54e4ff1","engineRevision":null,"indexDigest":"sha256:365c28e932130fbaa19f3e6513ec21bc050a6d9ba16a355d72578baa252e8391","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:985cf354c0c407db4a9ec479589f77045621cdeeba0ee4296bccb80f686c48c8"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"base","hardwareScope":"generic","platform":"linux/arm64","variant":"sailfin"},"targetKey":"sailfin:base:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2059954239,"desktop":"cosmic","digest":"sha256:09fbf01c086f2d16e2db80083a8eda26fb49485acd7baff03eaa37baa2f0013b","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"zypper","repoFamily":"opensuse"},"publication":{"ref":"ghcr.io/tuna-os/sailfin:cosmic","repository":"ghcr.io/tuna-os/sailfin","tag":"cosmic"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:54eae961a78a2d7c0d66c611374805b1959874e60e6f765d5d14c04c9a49f9c5","engineRevision":null,"indexDigest":"sha256:73c4e796f0712e8c228c8981240d6382b87b42b28c45a9895c2bd9239a353a2f","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:09fbf01c086f2d16e2db80083a8eda26fb49485acd7baff03eaa37baa2f0013b"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"cosmic","hardwareScope":"generic","platform":"linux/amd64","variant":"sailfin"},"targetKey":"sailfin:cosmic:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2084856976,"desktop":"cosmic","digest":"sha256:325e0cea895c11064211fbaa265947ebe1f80787f1cc01b2e6eb807101f73404","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"zypper","repoFamily":"opensuse"},"publication":{"ref":"ghcr.io/tuna-os/sailfin:cosmic","repository":"ghcr.io/tuna-os/sailfin","tag":"cosmic"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:bc4dbac446e7f3b777b22082623715a4c87ae1ba8c025947bc529ed224fe4185","engineRevision":null,"indexDigest":"sha256:73c4e796f0712e8c228c8981240d6382b87b42b28c45a9895c2bd9239a353a2f","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:325e0cea895c11064211fbaa265947ebe1f80787f1cc01b2e6eb807101f73404"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"cosmic","hardwareScope":"generic","platform":"linux/arm64","variant":"sailfin"},"targetKey":"sailfin:cosmic:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2132319809,"desktop":"gnome","digest":"sha256:90a62cc9133a2aace9b2c4e09e1e19d0e846754004c58d4e822587b91dabf1fe","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"zypper","repoFamily":"opensuse"},"publication":{"ref":"ghcr.io/tuna-os/sailfin:gnome","repository":"ghcr.io/tuna-os/sailfin","tag":"gnome"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:6a80a046ca5cceede2bf284c5b75f55b1725b9d4ec2847cbba4ffb8566b2ce1b","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43156118769,"sha":"d29b5e92b1b5340de08079bf223e3cd18a93ba11","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-12T06:15:55Z","reason":null,"receiptDigest":"sha256:30b0bfaade815d07faee41f0c9d8737ff908e344e49280782f1ced05e63e88de","receiptImageDigest":"sha256:c847dcdc74d0521adec00c2fac7020fdcc4b6ea27e9c239df6cccf859be2c014","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:15b2a2e874dcd12697a4bf803c73bb0517300be4491736b988051d0cf9730913","engineRevision":"sha256:0d7d21ccf19fb0b6f8578f34bcc085578ee698ea2db6f075e255ea992599d26a","indexDigest":"sha256:3c2556edc8e56a5de29e57868d3820107e4e7efc7f4fecb4c5600dddd023b0db","installerRevision":"sha256:ff28c254d0f0c3fc303cdcd2d7cae1632a55e6f92f1f887c4c6f00559d82417b","liveOverlayBaseDigest":"sha256:c847dcdc74d0521adec00c2fac7020fdcc4b6ea27e9c239df6cccf859be2c014","liveOverlayDigest":"sha256:b8120174d410b850c045f0cfa7c88a247204e2e3ecbdbc089568d24cd5ca49c6","platformManifestDigest":"sha256:c847dcdc74d0521adec00c2fac7020fdcc4b6ea27e9c239df6cccf859be2c014"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome","hardwareScope":"generic","platform":"linux/amd64","variant":"sailfin"},"targetKey":"sailfin:gnome:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2143307761,"desktop":"gnome","digest":"sha256:33ba232255d0bceafc5a30358fb1278e3d28e5ba0b3647ee25d7f2e160c4de68","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"zypper","repoFamily":"opensuse"},"publication":{"ref":"ghcr.io/tuna-os/sailfin:gnome","repository":"ghcr.io/tuna-os/sailfin","tag":"gnome"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:a4d9afa0afab5f441348b775e6b31a25aa651da9af37a6db8971cc5edc228fb4","engineRevision":null,"indexDigest":"sha256:858ae7d3052dcbb78dfd154f6e1068a33a8aa0f3973c4babf4163878e93267f7","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:33ba232255d0bceafc5a30358fb1278e3d28e5ba0b3647ee25d7f2e160c4de68"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"gnome","hardwareScope":"generic","platform":"linux/arm64","variant":"sailfin"},"targetKey":"sailfin:gnome:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2542978832,"desktop":"kde","digest":"sha256:9a34c670da93319c26fec973d89f55dcf0c1734a7e9c10c2494248f92795df7f","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"zypper","repoFamily":"opensuse"},"publication":{"ref":"ghcr.io/tuna-os/sailfin:kde","repository":"ghcr.io/tuna-os/sailfin","tag":"kde"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:f21bef1593b53017466b44742a8a72a1f0262ffa1a9c9a12c4e69f7a40b2f366","engineRevision":null,"indexDigest":"sha256:07856dc8878cc14657e92775dddb2e549299bebf4187c49291957cabf49bb23e","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:9a34c670da93319c26fec973d89f55dcf0c1734a7e9c10c2494248f92795df7f"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde","hardwareScope":"generic","platform":"linux/amd64","variant":"sailfin"},"targetKey":"sailfin:kde:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2542905980,"desktop":"kde","digest":"sha256:1c6a8d8697860f5f2cc537aa7096a306bea8314d91e0baafce30a684b4509482","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"zypper","repoFamily":"opensuse"},"publication":{"ref":"ghcr.io/tuna-os/sailfin:kde","repository":"ghcr.io/tuna-os/sailfin","tag":"kde"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:507d292beb5814911a25deb0a38a3b610f7cc74c18efe08afecd238287b90752","engineRevision":null,"indexDigest":"sha256:07856dc8878cc14657e92775dddb2e549299bebf4187c49291957cabf49bb23e","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:1c6a8d8697860f5f2cc537aa7096a306bea8314d91e0baafce30a684b4509482"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"kde","hardwareScope":"generic","platform":"linux/arm64","variant":"sailfin"},"targetKey":"sailfin:kde:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1902437002,"desktop":"niri","digest":"sha256:ad8c3a6ad8e186ad34222afe48fee887d03c7b51855216a94510dd6efd679830","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"zypper","repoFamily":"opensuse"},"publication":{"ref":"ghcr.io/tuna-os/sailfin:niri","repository":"ghcr.io/tuna-os/sailfin","tag":"niri"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:0bc4a9a222d00e2171c52822f46df9e6f583beaea0584b3b032cd1266ff4e2e3","engineRevision":null,"indexDigest":"sha256:53eda6d02f1da704fadadf20f2476195ae7f8ac3864ca7b0186a3b669261c4fb","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:ad8c3a6ad8e186ad34222afe48fee887d03c7b51855216a94510dd6efd679830"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"niri","hardwareScope":"generic","platform":"linux/amd64","variant":"sailfin"},"targetKey":"sailfin:niri:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1923168396,"desktop":"niri","digest":"sha256:582ac4149a7af84298a42bb26bfcdf3f27d7cc301fcfc4671fd3d50528ca94ef","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"zypper","repoFamily":"opensuse"},"publication":{"ref":"ghcr.io/tuna-os/sailfin:niri","repository":"ghcr.io/tuna-os/sailfin","tag":"niri"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:53a5b611d07790fd918c26008828db55642a59487eab45024e1581124f541c3e","engineRevision":null,"indexDigest":"sha256:53eda6d02f1da704fadadf20f2476195ae7f8ac3864ca7b0186a3b669261c4fb","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:582ac4149a7af84298a42bb26bfcdf3f27d7cc301fcfc4671fd3d50528ca94ef"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"niri","hardwareScope":"generic","platform":"linux/arm64","variant":"sailfin"},"targetKey":"sailfin:niri:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2130405755,"desktop":"tuna","digest":"sha256:afa1425ed86db13ec8b1168d9fdceba7934292dc01dbfff5a2d581c31946267a","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"zypper","repoFamily":"opensuse"},"publication":{"ref":"ghcr.io/tuna-os/sailfin:tuna","repository":"ghcr.io/tuna-os/sailfin","tag":"tuna"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:cb93c3fc8d8eb5c1a03e6ff63c1edef411cfd495bdec1086bed35fef14a2c3d7","engineRevision":null,"indexDigest":"sha256:44b7d2e01918518faac74baf29de5e56370e63ed5dddf459cdf7a407a46c3a3b","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:afa1425ed86db13ec8b1168d9fdceba7934292dc01dbfff5a2d581c31946267a"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"tuna","hardwareScope":"generic","platform":"linux/amd64","variant":"sailfin"},"targetKey":"sailfin:tuna:linux/amd64"},{"availability":{"available":false,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":false,"compressedSize":0,"desktop":"tuna","digest":null,"hasSdBoot":false,"kernelVer":"","layerCount":0,"pkgManager":"","repoFamily":""},"publication":{"ref":"ghcr.io/tuna-os/sailfin:tuna","repository":"ghcr.io/tuna-os/sailfin","tag":"tuna"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"missing-platform-descriptor","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":null,"engineRevision":null,"indexDigest":null,"installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":null},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"tuna","hardwareScope":"generic","platform":"linux/arm64","variant":"sailfin"},"targetKey":"sailfin:tuna:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1980601088,"desktop":"xfce","digest":"sha256:038dc099bca746c8047aaba6d9a58c7f2950d8e60cb4e90498dfcebdacd1dd4f","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"zypper","repoFamily":"opensuse"},"publication":{"ref":"ghcr.io/tuna-os/sailfin:xfce","repository":"ghcr.io/tuna-os/sailfin","tag":"xfce"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:fad8d16e5fb91b5f659cf5c396768e2120160588dd07d3e4386af2ae2ded2f2b","engineRevision":null,"indexDigest":"sha256:1168d81cfab08ed80d48c2f3a8549b2b1c1e5a1ce39cb892cbd1c246e6eec92a","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:038dc099bca746c8047aaba6d9a58c7f2950d8e60cb4e90498dfcebdacd1dd4f"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce","hardwareScope":"generic","platform":"linux/amd64","variant":"sailfin"},"targetKey":"sailfin:xfce:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1963750175,"desktop":"xfce","digest":"sha256:b56b3240f30a63c99a49019473f790902de1a51cd62a4a03a144ec137815e400","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"zypper","repoFamily":"opensuse"},"publication":{"ref":"ghcr.io/tuna-os/sailfin:xfce","repository":"ghcr.io/tuna-os/sailfin","tag":"xfce"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:40e4847a6b1bde5fc3e74356c5c3ddc5469f34eabeeceb0807f794ae98e3217e","engineRevision":null,"indexDigest":"sha256:1168d81cfab08ed80d48c2f3a8549b2b1c1e5a1ce39cb892cbd1c246e6eec92a","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:b56b3240f30a63c99a49019473f790902de1a51cd62a4a03a144ec137815e400"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"xfce","hardwareScope":"generic","platform":"linux/arm64","variant":"sailfin"},"targetKey":"sailfin:xfce:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1581469956,"desktop":"","digest":"sha256:8698fbdaa86cbc7244261b59dcb461acbbccaeee9ba03b06082720ccedae0ce3","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:base-hwe","repository":"ghcr.io/tuna-os/skipjack","tag":"base-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:0682f717e7e83ecdf94ca0764ad20a8ddfdaa86bdd8c51cca15fb05f44b3fc63","engineRevision":null,"indexDigest":"sha256:526c951ff484f6b2d6cca2d59ae3cadb87c062821608c6a016a8ec402b16afaf","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:8698fbdaa86cbc7244261b59dcb461acbbccaeee9ba03b06082720ccedae0ce3"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"base-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"skipjack"},"targetKey":"skipjack:base-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1481018590,"desktop":"","digest":"sha256:c802ddf37ee49f741a914b192681b89b6f6992c9761dc449ed16b06378e76a7f","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:base-hwe","repository":"ghcr.io/tuna-os/skipjack","tag":"base-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:0643df32eb0a0420fdddc77bdc1ea1813658c14f5a9a9891d6fce8f4d02ed886","engineRevision":null,"indexDigest":"sha256:526c951ff484f6b2d6cca2d59ae3cadb87c062821608c6a016a8ec402b16afaf","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:c802ddf37ee49f741a914b192681b89b6f6992c9761dc449ed16b06378e76a7f"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"base-hwe","hardwareScope":"generic","platform":"linux/arm64","variant":"skipjack"},"targetKey":"skipjack:base-hwe:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2218511742,"desktop":"","digest":"sha256:731fa31ae7e391de7ce809d862295466ebd1d542491ee8a70f147f11c7e15872","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:base-nvidia","repository":"ghcr.io/tuna-os/skipjack","tag":"base-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:65e8af30f57c9c305e7d48a156a5cacd079186aeac5f526a769f27eb8ca9f074","engineRevision":null,"indexDigest":"sha256:6e19339a1b8366c60e92a52dddea6d01555983dfc0923b8a0611d3ae91d42bb5","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:731fa31ae7e391de7ce809d862295466ebd1d542491ee8a70f147f11c7e15872"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"base-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"skipjack"},"targetKey":"skipjack:base-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1552887663,"desktop":"","digest":"sha256:bb14fa051ba207601e764883b1e20ecf3b9ed9ec4c07c7f4219c7d08a8974b2b","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:base","repository":"ghcr.io/tuna-os/skipjack","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:2c96fa0ce619e19979e4091b7687993cc8563de18cf2daf6f79de3bedb77b023","engineRevision":null,"indexDigest":"sha256:64166f283e3d3d4d5c0d2b6f440ec3409b461646cde99d6ab2e0700cfaf5152d","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:bb14fa051ba207601e764883b1e20ecf3b9ed9ec4c07c7f4219c7d08a8974b2b"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"base","hardwareScope":"generic","platform":"linux/amd64","variant":"skipjack"},"targetKey":"skipjack:base:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1448306596,"desktop":"","digest":"sha256:5ac65e9116353aa68b631a14b12cb9154be3f636e3fdece03716529d8d1c40ea","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:base","repository":"ghcr.io/tuna-os/skipjack","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:98c346837ffbbdf70895f44b7d691c5b267e47167ca366082fed3d6decd337d9","engineRevision":null,"indexDigest":"sha256:64166f283e3d3d4d5c0d2b6f440ec3409b461646cde99d6ab2e0700cfaf5152d","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:5ac65e9116353aa68b631a14b12cb9154be3f636e3fdece03716529d8d1c40ea"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"base","hardwareScope":"generic","platform":"linux/arm64","variant":"skipjack"},"targetKey":"skipjack:base:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2027319431,"desktop":"cosmic","digest":"sha256:5371984cbb3736347151f9b92ba53632205e4ce072bdd1d111e61e2756c139ad","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:cosmic-hwe","repository":"ghcr.io/tuna-os/skipjack","tag":"cosmic-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:fcbacfa5de4a040cfcf3da5675fb3de6cddbfb35eb45aaee3962d520efdefed8","engineRevision":null,"indexDigest":"sha256:6706ecf886365dbc384ed9e63cfca71f1ac12c19a32ed0bffad72ad525d4f944","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:5371984cbb3736347151f9b92ba53632205e4ce072bdd1d111e61e2756c139ad"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"cosmic-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"skipjack"},"targetKey":"skipjack:cosmic-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2665152760,"desktop":"cosmic","digest":"sha256:9356248da72d4340ddac2e80b15008435d48791d2253df97555541f43f45162f","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:cosmic-nvidia","repository":"ghcr.io/tuna-os/skipjack","tag":"cosmic-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"inherited-live-overlay-stale","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:629357d9e17e1d13b490f143431845a58d1ded686b98aaabe6dc761c0f4c3289","engineRevision":null,"indexDigest":"sha256:e2d24b2ded9139ec985dfd3781ccdb996ce26bdf8a3d99df977c98b3ae72ea0d","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:9356248da72d4340ddac2e80b15008435d48791d2253df97555541f43f45162f"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"cosmic-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"skipjack"},"targetKey":"skipjack:cosmic-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2027376349,"desktop":"cosmic","digest":"sha256:2164c9bed4734ee87d14f5ef38a4d62538bc84c4f4b8b969e0cf5262fb26b791","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:cosmic","repository":"ghcr.io/tuna-os/skipjack","tag":"cosmic"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:c5a158dc2034256531b893cc13cc90fdd7148bb37db0a80d2e15e968cb488e8c","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43183962314,"sha":"ae253e6c4d77a80f61b71588b192be14645fe7ae","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-12T10:16:05Z","reason":null,"receiptDigest":"sha256:094c21a5087a031cd1f9f96839d239a6aa4115964fa75c3cb4a0efdc58cacd99","receiptImageDigest":"sha256:410a93564c8eab089d00b3c109017c4ef2baa225ab1adc6c7da971a128497067","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:772eb4f3a062bee018d7f6c3d96195deeac494aecf58672eee7f45906c014814","engineRevision":"sha256:0d7d21ccf19fb0b6f8578f34bcc085578ee698ea2db6f075e255ea992599d26a","indexDigest":"sha256:4f9592f673f3fb86133e37658b7eccca6688900bc6eef7cbf55a3b346d1b545d","installerRevision":"sha256:735ea3881ba71bf42d24fdd495f6e31cc6e9c595e024e1f9565fa11fb9e4c22c","liveOverlayBaseDigest":"sha256:410a93564c8eab089d00b3c109017c4ef2baa225ab1adc6c7da971a128497067","liveOverlayDigest":"sha256:0badbeb2aa3f2ec83d0369b51504dbf3e5a550d43abc1434725d40a0a8639da3","platformManifestDigest":"sha256:410a93564c8eab089d00b3c109017c4ef2baa225ab1adc6c7da971a128497067"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"cosmic","hardwareScope":"generic","platform":"linux/amd64","variant":"skipjack"},"targetKey":"skipjack:cosmic:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2422890508,"desktop":"gnome","digest":"sha256:5fc74f9ea9ca92d70e70d06219236b5a44011bfbab9f4b2fa8301ef0e6576c4c","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:gnome-hwe","repository":"ghcr.io/tuna-os/skipjack","tag":"gnome-hwe"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:12d82aeea8f16ef2ea4bba0c733b7726193c42507c09faf0014dee2ed528bac9","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43156104464,"sha":"d29b5e92b1b5340de08079bf223e3cd18a93ba11","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-12T06:26:19Z","reason":null,"receiptDigest":"sha256:d47c04b794c9b4ea35aa56ddd10a8f2d8988a894f5948404428afe96d5e78a91","receiptImageDigest":"sha256:0b6b3e023ea9b92b99b79024db89a890e8f75e91245a0d2708037b0f6dfaa148","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:0ecfaedb02ae31049c6c891f65600de52de4a6f4e69eceeb3f4c83bae7be67be","engineRevision":"sha256:0d7d21ccf19fb0b6f8578f34bcc085578ee698ea2db6f075e255ea992599d26a","indexDigest":"sha256:5c9579b9dd4d1524b2cc741c3bfc83a6c43815fe2fccb7b9c6ee11cc3c5d2ac6","installerRevision":"sha256:ff28c254d0f0c3fc303cdcd2d7cae1632a55e6f92f1f887c4c6f00559d82417b","liveOverlayBaseDigest":"sha256:0b6b3e023ea9b92b99b79024db89a890e8f75e91245a0d2708037b0f6dfaa148","liveOverlayDigest":"sha256:90e6df75917bd45e40ebcda96fcdb4dd1915fd9e1b4ea0c4dbabdc2b5a1ad1bb","platformManifestDigest":"sha256:0b6b3e023ea9b92b99b79024db89a890e8f75e91245a0d2708037b0f6dfaa148"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"gnome-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"skipjack"},"targetKey":"skipjack:gnome-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2422892110,"desktop":"gnome","digest":"sha256:14ee199571603f8762fc00d932c46a18238d54eeb526534138cf65f31326b44f","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:gnome-hwe","repository":"ghcr.io/tuna-os/skipjack","tag":"gnome-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:c90762389500637ccc47435a21c01391a891e26738b108c305ca63e631b2c3a7","engineRevision":null,"indexDigest":"sha256:369e40977fd0fdc096eb1a79343910ba1f9cd1cc2c172a95fb8f5808ff7a5ca6","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:14ee199571603f8762fc00d932c46a18238d54eeb526534138cf65f31326b44f"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"gnome-hwe","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"skipjack"},"targetKey":"skipjack:gnome-hwe:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3060757921,"desktop":"gnome","digest":"sha256:eeaa1a1d0185670893baf448b5b80e72d3f77c2b7106f6a0faceca9d562974d9","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:gnome-nvidia","repository":"ghcr.io/tuna-os/skipjack","tag":"gnome-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"inherited-live-overlay-stale","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:2ad0580aec43b9f5a62b5cd2421004773477d792d7d9fa1b8d345a83c3f1afe0","engineRevision":null,"indexDigest":"sha256:88ce2933260d748c3cf786f0d559f4825a69577bce6e2eadddda170fd2c8f504","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:eeaa1a1d0185670893baf448b5b80e72d3f77c2b7106f6a0faceca9d562974d9"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"gnome-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"skipjack"},"targetKey":"skipjack:gnome-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2422949058,"desktop":"gnome","digest":"sha256:fcf592d52cd3c16e3cb60d952a31bd1018a86b558406670c90ef87adb00662d6","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:gnome","repository":"ghcr.io/tuna-os/skipjack","tag":"gnome"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:bb68387f392860560a0320552c5046bf3fac0d335441991c8bbf09cb45ecf0ee","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":42936641805,"sha":"bc990cb4a2598e9386945fdf8174f10675cc29a1","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-11T03:07:30Z","reason":null,"receiptDigest":"sha256:5017c5b42e6a3749919c5fdc384992876e9ed274fbdf13240454df7f9a2dab72","receiptImageDigest":"sha256:5edcb582bc2a86d932aab2b8ca3c6d27ecb88608573cda3883fcbfc15922177c","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:0ba29e87e0401d4c181a8d843f78f973ed8f210778f9ea6f9bab417a80f06f4b","engineRevision":"sha256:5f2b637d06bf2d954e71bff4f362586e880ffa183c7e841789334ccf09786d17","indexDigest":null,"installerRevision":"sha256:ff28c254d0f0c3fc303cdcd2d7cae1632a55e6f92f1f887c4c6f00559d82417b","liveOverlayBaseDigest":"sha256:5edcb582bc2a86d932aab2b8ca3c6d27ecb88608573cda3883fcbfc15922177c","liveOverlayDigest":"sha256:7c8908dbb6aa9adc291b6b7732bf338ad64ba40141d12db26b1f1a9deb581b8c","platformManifestDigest":"sha256:5edcb582bc2a86d932aab2b8ca3c6d27ecb88608573cda3883fcbfc15922177c"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"gnome","hardwareScope":"generic","platform":"linux/amd64","variant":"skipjack"},"targetKey":"skipjack:gnome:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2422940516,"desktop":"gnome","digest":"sha256:6362841610c9295694ef4be52c0a31bbf8ed839b1b22a2c37bfc3863a07480ec","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:gnome","repository":"ghcr.io/tuna-os/skipjack","tag":"gnome"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:d81e78279b36d336dda04262edab8fc78b3bbdd3046ff6710d35a9507c283415","engineRevision":null,"indexDigest":"sha256:2ffe880fd18aca1a2ea7365c0d1ae347b73290bb0cf2b38b5b7bc8a795314cba","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:6362841610c9295694ef4be52c0a31bbf8ed839b1b22a2c37bfc3863a07480ec"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"gnome","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"skipjack"},"targetKey":"skipjack:gnome:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3112330585,"desktop":"kde","digest":"sha256:60c937f3e4216bdcfafa0f4265745da15d025884fbe4c8e05c4c72e2094e5d70","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:kde-hwe","repository":"ghcr.io/tuna-os/skipjack","tag":"kde-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:be6ee68766551b432e55b519992da70acdd88fc8d97cc4525c99d734e007380b","engineRevision":null,"indexDigest":"sha256:81664333c9371dd09d38424e1176253a5d379dc89f300a68ccfa55c89af39ad8","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:60c937f3e4216bdcfafa0f4265745da15d025884fbe4c8e05c4c72e2094e5d70"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"kde-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"skipjack"},"targetKey":"skipjack:kde-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2978057801,"desktop":"kde","digest":"sha256:b0e744ab593e731859152757e204c0ad2a0268dfa5fce9ba30d8428e5fee9458","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:kde-hwe","repository":"ghcr.io/tuna-os/skipjack","tag":"kde-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:fc329cc8ceaa2088a799998c13937d53bf2b1f6286a5ac6643aead706ba54198","engineRevision":null,"indexDigest":"sha256:81664333c9371dd09d38424e1176253a5d379dc89f300a68ccfa55c89af39ad8","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:b0e744ab593e731859152757e204c0ad2a0268dfa5fce9ba30d8428e5fee9458"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"kde-hwe","hardwareScope":"generic","platform":"linux/arm64","variant":"skipjack"},"targetKey":"skipjack:kde-hwe:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3749647893,"desktop":"kde","digest":"sha256:b367de7ee79ec530692819ad644a182bd3bfb0cfd4064a9e372b49aeecbc774a","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:kde-nvidia","repository":"ghcr.io/tuna-os/skipjack","tag":"kde-nvidia"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","inheritedFrom":"skipjack:kde:linux/amd64","isoDigest":"sha256:a8b15543bc8a3aa0b1a42a3100b4dff4e0357c7c1835724f834402a35614f72e","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43829340725,"sha":"68c1cdc59889e62ec39f914e7d6015ebc8e0b775","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-16T10:50:51Z","reason":null,"receiptDigest":"sha256:e53d066cc7b89e2581fb023033d25036d11ce076907840d6e7bcf4c57084782c","receiptImageDigest":"sha256:0b91089799a352821a912b39a23c1b6f18947f16c9585f041a64a263428a027c","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:7591fb7c45c42ce74bd6c22595041b6a6b61deb10059ca32bba6baabe1bcf724","engineRevision":"sha256:53f9d21b2cbc2d87cfb012ce613f6e9b7e94374c80ca20ead678d2ecadedc550","indexDigest":"sha256:622cea95e4202febaa945dc7671b2c7e49686fb20d2f7016b51e4e7c62903918","installerRevision":"sha256:4c76e9ca635c52693ee432fffb17573fe05dd5bf7f136761c2749b6a57788a16","liveOverlayBaseDigest":"sha256:b367de7ee79ec530692819ad644a182bd3bfb0cfd4064a9e372b49aeecbc774a","liveOverlayDigest":"sha256:33d2024b9403de9207d9a81d08a5bee927a160c1410f47c77e21286a9cf22943","platformManifestDigest":"sha256:b367de7ee79ec530692819ad644a182bd3bfb0cfd4064a9e372b49aeecbc774a"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"kde-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"skipjack"},"targetKey":"skipjack:kde-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3112894489,"desktop":"kde","digest":"sha256:4c0e12cee6284478a7ca29f0001a59dc6aa49d375d57d79691cdd1c3fcd90af6","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:kde","repository":"ghcr.io/tuna-os/skipjack","tag":"kde"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:a8b15543bc8a3aa0b1a42a3100b4dff4e0357c7c1835724f834402a35614f72e","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43829340725,"sha":"68c1cdc59889e62ec39f914e7d6015ebc8e0b775","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-16T10:50:51Z","reason":null,"receiptDigest":"sha256:e53d066cc7b89e2581fb023033d25036d11ce076907840d6e7bcf4c57084782c","receiptImageDigest":"sha256:0b91089799a352821a912b39a23c1b6f18947f16c9585f041a64a263428a027c","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:6d0362cb09b0fa17d5ad36c9252fcb9d3c8185f9e795fa5879a914e0bc72c3f8","engineRevision":"sha256:53f9d21b2cbc2d87cfb012ce613f6e9b7e94374c80ca20ead678d2ecadedc550","indexDigest":"sha256:93dc54f219b49b03cec457786dd6dd4f283c9a0287a0108eb1a5cf876300a8d0","installerRevision":"sha256:4c76e9ca635c52693ee432fffb17573fe05dd5bf7f136761c2749b6a57788a16","liveOverlayBaseDigest":"sha256:0b91089799a352821a912b39a23c1b6f18947f16c9585f041a64a263428a027c","liveOverlayDigest":"sha256:593d93571801a085bb6c7ed79c2a35b50fda4a47c9950268b9560bf364ced252","platformManifestDigest":"sha256:0b91089799a352821a912b39a23c1b6f18947f16c9585f041a64a263428a027c"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"kde","hardwareScope":"generic","platform":"linux/amd64","variant":"skipjack"},"targetKey":"skipjack:kde:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2978944275,"desktop":"kde","digest":"sha256:64db2f353a8cd05c63318086ae31a5567c7407a5d67d9b1dd7f45a7e9a216a51","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:kde","repository":"ghcr.io/tuna-os/skipjack","tag":"kde"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:1bcfebcb27ac9dbfa40bbae9ab4032e4ad0622a178bf24eff5bb2d7fab980efe","engineRevision":null,"indexDigest":"sha256:5919995020af198cd6e337f57ef93d6df584a56aa92e442b1bd895e156e5457b","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:64db2f353a8cd05c63318086ae31a5567c7407a5d67d9b1dd7f45a7e9a216a51"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"kde","hardwareScope":"generic","platform":"linux/arm64","variant":"skipjack"},"targetKey":"skipjack:kde:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1895369500,"desktop":"niri","digest":"sha256:3eb17c7d90d72e84e41ab7dbe69228086cff9061b10ce16e2d9e5d214a20efc6","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:niri-hwe","repository":"ghcr.io/tuna-os/skipjack","tag":"niri-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:317414e4bb4d8ce6455e2e60a91cea32ee1321d7d8949ebf35a722fae81b4bb9","engineRevision":null,"indexDigest":"sha256:5db0ea71d28e70557c15e5f5423af72f9fe107d0cfe37012d85cf5347aaa0e85","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:3eb17c7d90d72e84e41ab7dbe69228086cff9061b10ce16e2d9e5d214a20efc6"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"niri-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"skipjack"},"targetKey":"skipjack:niri-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1777736814,"desktop":"niri","digest":"sha256:7208436519dc80eb2193f7da8fe2694516bc032622342136a9a1551be919bebd","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:niri-hwe","repository":"ghcr.io/tuna-os/skipjack","tag":"niri-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:66dba3a82f8c245ca264deaec42f759f9a170d411f083bb5848ce15ada3a62ab","engineRevision":null,"indexDigest":"sha256:5db0ea71d28e70557c15e5f5423af72f9fe107d0cfe37012d85cf5347aaa0e85","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:7208436519dc80eb2193f7da8fe2694516bc032622342136a9a1551be919bebd"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"niri-hwe","hardwareScope":"generic","platform":"linux/arm64","variant":"skipjack"},"targetKey":"skipjack:niri-hwe:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2531418358,"desktop":"niri","digest":"sha256:a20aa76668f517231e384905d330e22ee7d848da535336ea257e2dd1cf7926b9","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:niri-nvidia","repository":"ghcr.io/tuna-os/skipjack","tag":"niri-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:02405163f2d8cdde171ac5a4f58a4740bd9fb9276f9d3fa5929a377449cde009","engineRevision":null,"indexDigest":"sha256:9b464b74a326e9ba8baf3663140f8df19c6985dda81df1074433f42bd318857a","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:a20aa76668f517231e384905d330e22ee7d848da535336ea257e2dd1cf7926b9"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"niri-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"skipjack"},"targetKey":"skipjack:niri-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1895132332,"desktop":"niri","digest":"sha256:64c3af7cf61078514fc7b08144bd8fcfca74397d4663a3de3d62ff4d1511566d","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:niri","repository":"ghcr.io/tuna-os/skipjack","tag":"niri"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:7150ef42a2ab1d94e77cb2d15dc5937d7bd709da6012dfcb38fc367cd5b69f11","engineRevision":null,"indexDigest":"sha256:aefea496311784efb2ee3eeeb8489381b54d2916ade0e8bcc74ea02f5b5b0e27","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:64c3af7cf61078514fc7b08144bd8fcfca74397d4663a3de3d62ff4d1511566d"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"niri","hardwareScope":"generic","platform":"linux/amd64","variant":"skipjack"},"targetKey":"skipjack:niri:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1777402297,"desktop":"niri","digest":"sha256:d0f67e56ab5a9833e7400e2ba5c8ba2fc4817f12263e41e94adc49170e3d84b6","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:niri","repository":"ghcr.io/tuna-os/skipjack","tag":"niri"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:b24b137dfc5313c5a5cb4707c29467fae195d6bd7165872c929c14b10e38d6cb","engineRevision":null,"indexDigest":"sha256:aefea496311784efb2ee3eeeb8489381b54d2916ade0e8bcc74ea02f5b5b0e27","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:d0f67e56ab5a9833e7400e2ba5c8ba2fc4817f12263e41e94adc49170e3d84b6"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"niri","hardwareScope":"generic","platform":"linux/arm64","variant":"skipjack"},"targetKey":"skipjack:niri:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1830143099,"desktop":"tuna","digest":"sha256:cea3a3ff6a508085d3ad59b53fe2ce9a28e2febc8fa8ca35d6b43bde7825cf23","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:tuna","repository":"ghcr.io/tuna-os/skipjack","tag":"tuna"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:e77d61adf06ffd84eb29b53009de196999ceb547f2d199a4c1f66427002feff8","engineRevision":null,"indexDigest":"sha256:7a39145048c5b9ad9e35836c9c3b261a1e4797b23606dbe42625fecdcc6a0153","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:cea3a3ff6a508085d3ad59b53fe2ce9a28e2febc8fa8ca35d6b43bde7825cf23"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"tuna","hardwareScope":"generic","platform":"linux/amd64","variant":"skipjack"},"targetKey":"skipjack:tuna:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1687232964,"desktop":"xfce","digest":"sha256:e73106cd6f6722d50b60e24e14084c48294fada4c1130350a3e55d1fb17fa188","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/skipjack:xfce","repository":"ghcr.io/tuna-os/skipjack","tag":"xfce"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:6fd30f211fb1ffe99a22f975d7a1625133c4c162704656eecd2dcbe2080d9245","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":44803765481,"sha":"5823657f78d515f3ae5525c4a2b81ad42af9f78b","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-21T00:12:09Z","reason":null,"receiptDigest":"sha256:058a2b79a7563c0cdab007c76df049088a40c514ba9dad3b6ab07852e5a92e03","receiptImageDigest":"sha256:860ec630c3f6174f398fd43d2a448041b3d706a757e93c84e9d09f23e45d0096","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:64daaa9a48028bbd8c82c02756c1f0459503288db719a69f683e07cff367a411","engineRevision":"sha256:b7373922a826a803b410da2a7f8a6aaaa4a928cc09ebca363bef70074c590d1a","indexDigest":null,"installerRevision":"sha256:1333f2fb7c44f20be82cee46cbc23b0eebc19a8be7e3f31f7e8739036ff772a3","liveOverlayBaseDigest":"sha256:860ec630c3f6174f398fd43d2a448041b3d706a757e93c84e9d09f23e45d0096","liveOverlayDigest":"sha256:5ce82993c8f9713690bc2e0c0cfed580b18df41ca909490bce65207d71605c6c","platformManifestDigest":"sha256:860ec630c3f6174f398fd43d2a448041b3d706a757e93c84e9d09f23e45d0096"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"xfce","hardwareScope":"generic","platform":"linux/amd64","variant":"skipjack"},"targetKey":"skipjack:xfce:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1883151476,"desktop":"","digest":"sha256:e45652a2690c28cc1cbbe7b7d71c80f1325a6382ababa6ad926e10f3b572f8bb","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/stingray:base","repository":"ghcr.io/tuna-os/stingray","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:2fda5672a614e836db83ee38373bf0e7abeebbaf7cd3e47bf4d16b3f88825eb1","engineRevision":null,"indexDigest":"sha256:e7aeec5cef955abef147800c656c69af8a336d5f3089227de0b1632339b509eb","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:e45652a2690c28cc1cbbe7b7d71c80f1325a6382ababa6ad926e10f3b572f8bb"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base","hardwareScope":"generic","platform":"linux/amd64","variant":"stingray"},"targetKey":"stingray:base:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1936559441,"desktop":"","digest":"sha256:99f5b48d1980646270e04246d0310a8d66a19eff41b924b09690034db8938bf9","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/stingray:base","repository":"ghcr.io/tuna-os/stingray","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:dd78d17b8ce7095f3f2137b27431bd4f0b3518d4728d0a18bbf2b5e7632e6e29","engineRevision":null,"indexDigest":"sha256:e7aeec5cef955abef147800c656c69af8a336d5f3089227de0b1632339b509eb","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:99f5b48d1980646270e04246d0310a8d66a19eff41b924b09690034db8938bf9"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"base","hardwareScope":"generic","platform":"linux/arm64","variant":"stingray"},"targetKey":"stingray:base:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2471616566,"desktop":"gnome","digest":"sha256:dbc9160b266e6dd04482d24669afe6662b5801ca62000e8c7c1ce463ec45485d","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/stingray:gnome","repository":"ghcr.io/tuna-os/stingray","tag":"gnome"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:91d9921c2c653d68f0cf216602c4b86784e0396719844f13ea0a6690322e7d79","engineRevision":null,"indexDigest":"sha256:10e68cd77090defee0a461364141eede5c2689c55e416d5930931f7f5e7fc48d","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:dbc9160b266e6dd04482d24669afe6662b5801ca62000e8c7c1ce463ec45485d"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome","hardwareScope":"generic","platform":"linux/amd64","variant":"stingray"},"targetKey":"stingray:gnome:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2519179747,"desktop":"gnome","digest":"sha256:498eecd1f3824fd1a6c333603d56d0e181f9150e70b1d8451cad67f1df88a230","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/stingray:gnome","repository":"ghcr.io/tuna-os/stingray","tag":"gnome"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:04091e3cf420088dff5682d7bbed8461a0bb51cc5de08c10653997150f31a410","engineRevision":null,"indexDigest":"sha256:10e68cd77090defee0a461364141eede5c2689c55e416d5930931f7f5e7fc48d","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:498eecd1f3824fd1a6c333603d56d0e181f9150e70b1d8451cad67f1df88a230"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"gnome","hardwareScope":"generic","platform":"linux/arm64","variant":"stingray"},"targetKey":"stingray:gnome:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2193181003,"desktop":"kde","digest":"sha256:d69ce3e8778c53cf2f8631f5e0bff49b589fad98c5c69f32d55c1faf0ee454e0","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/stingray:kde","repository":"ghcr.io/tuna-os/stingray","tag":"kde"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:ed0c9c3ba2d46f74b2059fd96f67e57a9bbb3e71653ffc129f0090689d3eb45c","engineRevision":null,"indexDigest":"sha256:e727983f5b9bf65f7cf9f9c38e94587816febf2e2136f7d493371d5ab35bf989","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:d69ce3e8778c53cf2f8631f5e0bff49b589fad98c5c69f32d55c1faf0ee454e0"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde","hardwareScope":"generic","platform":"linux/amd64","variant":"stingray"},"targetKey":"stingray:kde:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2243253913,"desktop":"kde","digest":"sha256:b80458c1089f063f191c10cd099167eab99b38a27701312067b57aa4149dfa17","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/stingray:kde","repository":"ghcr.io/tuna-os/stingray","tag":"kde"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:20d2b7d77e63b25e491f3518141279241752c181977e575eb1e3c5ee0f5d23cc","engineRevision":null,"indexDigest":"sha256:e727983f5b9bf65f7cf9f9c38e94587816febf2e2136f7d493371d5ab35bf989","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:b80458c1089f063f191c10cd099167eab99b38a27701312067b57aa4149dfa17"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"kde","hardwareScope":"generic","platform":"linux/arm64","variant":"stingray"},"targetKey":"stingray:kde:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2449484293,"desktop":"tuna","digest":"sha256:711000a2fc10c6e2f8c512cb4f606c249b8d55f584b76669d32a3212a722307d","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/stingray:tuna","repository":"ghcr.io/tuna-os/stingray","tag":"tuna"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:691daf27c53a22a7d740a3b5ad8cafdfb8537624baa21977f647447cdc92b8a0","engineRevision":null,"indexDigest":"sha256:6851052d92eaa1e17203c1fcd1110e684ba81b5e60a7b4a14b11f21ca50116d0","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:711000a2fc10c6e2f8c512cb4f606c249b8d55f584b76669d32a3212a722307d"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"tuna","hardwareScope":"generic","platform":"linux/amd64","variant":"stingray"},"targetKey":"stingray:tuna:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1936702146,"desktop":"xfce","digest":"sha256:f7862b85dd61ddc5c5816e8d3be1dd55df1ed957334e5a00e81faeebaf961128","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/stingray:xfce","repository":"ghcr.io/tuna-os/stingray","tag":"xfce"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:bae530338c096f261e3ff577598e0641619834d6b5264970af41cd054dbe677e","engineRevision":null,"indexDigest":"sha256:7633c46376d23c0e20167fd74d480ef3a2dc4081e5faa361d10a9dfd6392cabc","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:f7862b85dd61ddc5c5816e8d3be1dd55df1ed957334e5a00e81faeebaf961128"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce","hardwareScope":"generic","platform":"linux/amd64","variant":"stingray"},"targetKey":"stingray:xfce:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1990878011,"desktop":"xfce","digest":"sha256:4b0743d08d69260ce7af3b1600ce557b2d7f2299eec0056912afeda6556fcf04","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apt","repoFamily":"debian"},"publication":{"ref":"ghcr.io/tuna-os/stingray:xfce","repository":"ghcr.io/tuna-os/stingray","tag":"xfce"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:9cdb1b5492570f957bea670d7a206784fa21c7663d5ba52f4e0c641d3ae2dda2","engineRevision":null,"indexDigest":"sha256:7633c46376d23c0e20167fd74d480ef3a2dc4081e5faa361d10a9dfd6392cabc","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:4b0743d08d69260ce7af3b1600ce557b2d7f2299eec0056912afeda6556fcf04"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"xfce","hardwareScope":"generic","platform":"linux/arm64","variant":"stingray"},"targetKey":"stingray:xfce:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1674814253,"desktop":"","digest":"sha256:c088cce379271bf1b0144b5e32df009f6cafd8976ae9665a6fa201048b0951e5","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/wahoo:base","repository":"ghcr.io/tuna-os/wahoo","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:54f1813a53321fa700e118c5d07cea29a681f1862d6141e015516940ed04cb29","engineRevision":null,"indexDigest":"sha256:1afcea922a326979768980581ad54a3e4aaf4f1580be5b9e12df01f1a770b9ff","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:c088cce379271bf1b0144b5e32df009f6cafd8976ae9665a6fa201048b0951e5"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"base","hardwareScope":"generic","platform":"linux/amd64","variant":"wahoo"},"targetKey":"wahoo:base:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1527993226,"desktop":"","digest":"sha256:c762084ad6ce005a266640448deb6fa825674885124d0cef43d878890c8ec3b8","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/wahoo:base","repository":"ghcr.io/tuna-os/wahoo","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:4574d25e08e7b12c77df8e73a89b35252c0c01a9403a31fe86dd4c4320a4eabf","engineRevision":null,"indexDigest":"sha256:1afcea922a326979768980581ad54a3e4aaf4f1580be5b9e12df01f1a770b9ff","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:c762084ad6ce005a266640448deb6fa825674885124d0cef43d878890c8ec3b8"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"base","hardwareScope":"generic","platform":"linux/arm64","variant":"wahoo"},"targetKey":"wahoo:base:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2111635624,"desktop":"cosmic","digest":"sha256:fce2bc32d886d0a5db1f2808f9037d125dbccebd16d7d1f14c6ae530664c71de","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/wahoo:cosmic","repository":"ghcr.io/tuna-os/wahoo","tag":"cosmic"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:cfd4cf6aed0d9a3930d232ade806d73c877244d49058e2b2933426f255f7d9c3","engineRevision":null,"indexDigest":"sha256:401986e9bef32129281a62dc88a1be40c473d30bd2b32996b22a83927292ca4b","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:fce2bc32d886d0a5db1f2808f9037d125dbccebd16d7d1f14c6ae530664c71de"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"cosmic","hardwareScope":"generic","platform":"linux/amd64","variant":"wahoo"},"targetKey":"wahoo:cosmic:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1949327417,"desktop":"cosmic","digest":"sha256:a3831de9a70efa3310e34dd9fb799fc9d2fc24ad103340092f32bb2efbbe580b","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/wahoo:cosmic","repository":"ghcr.io/tuna-os/wahoo","tag":"cosmic"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:2386d2a829b3a541ac3de4816929c03952ac0598c8e4c598d224d3441a64ae18","engineRevision":null,"indexDigest":"sha256:401986e9bef32129281a62dc88a1be40c473d30bd2b32996b22a83927292ca4b","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:a3831de9a70efa3310e34dd9fb799fc9d2fc24ad103340092f32bb2efbbe580b"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"cosmic","hardwareScope":"generic","platform":"linux/arm64","variant":"wahoo"},"targetKey":"wahoo:cosmic:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2125348959,"desktop":"gnome","digest":"sha256:af5928771467224f102b9784b3920a24b8f8a89bc9fd1f80d2a72e68273cb7e1","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/wahoo:gnome","repository":"ghcr.io/tuna-os/wahoo","tag":"gnome"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:4a569a81506efffc94ecefba29fa4a8be26798a534c23def7d8a6b00be7b7ec4","engineRevision":null,"indexDigest":"sha256:a2e65bc895bfb54e68427781910a4ce77b918e6f85477850a750f0bdfdbfaa63","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:af5928771467224f102b9784b3920a24b8f8a89bc9fd1f80d2a72e68273cb7e1"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"gnome","hardwareScope":"generic","platform":"linux/amd64","variant":"wahoo"},"targetKey":"wahoo:gnome:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1970399312,"desktop":"gnome","digest":"sha256:34e4a508fa15e7396e1c01d64823a6cb37093c836a569046641b2335822ab180","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/wahoo:gnome","repository":"ghcr.io/tuna-os/wahoo","tag":"gnome"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:729069d9856b42393b54f5feccfcd01d8574a5df28321b1b9154f70f874d3d64","engineRevision":null,"indexDigest":"sha256:a2e65bc895bfb54e68427781910a4ce77b918e6f85477850a750f0bdfdbfaa63","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:34e4a508fa15e7396e1c01d64823a6cb37093c836a569046641b2335822ab180"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"gnome","hardwareScope":"generic","platform":"linux/arm64","variant":"wahoo"},"targetKey":"wahoo:gnome:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2932847069,"desktop":"kde","digest":"sha256:4da9db0ba48f26514a084bab7a770015046a2b7a1387594e6924c142563e3054","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/wahoo:kde","repository":"ghcr.io/tuna-os/wahoo","tag":"kde"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:162bfd00e4d4c682609cade47048fd8b575ca119afd9abe41666aab154a2646e","engineRevision":null,"indexDigest":"sha256:4b0746d25abb09aaf26e00b7b9da4e363230d209d2c121d9b03ec2d61501c967","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:4da9db0ba48f26514a084bab7a770015046a2b7a1387594e6924c142563e3054"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"kde","hardwareScope":"generic","platform":"linux/amd64","variant":"wahoo"},"targetKey":"wahoo:kde:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2748007726,"desktop":"kde","digest":"sha256:460dead7f46b373513d7640a23d162ee73171983cd733fba3a754c7b9e885a5d","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/wahoo:kde","repository":"ghcr.io/tuna-os/wahoo","tag":"kde"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:aec73d828b523f724e5344d6992138e4f42b7f195040c3a53dfdde8987243987","engineRevision":null,"indexDigest":"sha256:4b0746d25abb09aaf26e00b7b9da4e363230d209d2c121d9b03ec2d61501c967","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:460dead7f46b373513d7640a23d162ee73171983cd733fba3a754c7b9e885a5d"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"kde","hardwareScope":"generic","platform":"linux/arm64","variant":"wahoo"},"targetKey":"wahoo:kde:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1969959653,"desktop":"tuna","digest":"sha256:810541fb8304a4ef762682611ccea5c0b58c9a745f6852723e0c8123ce29bad5","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/wahoo:tuna","repository":"ghcr.io/tuna-os/wahoo","tag":"tuna"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:a56e26abc2ebac8f2655bbc75999ed8b40b5a0685c33f5b53d0d259c05223a6a","engineRevision":null,"indexDigest":"sha256:2af29dea9a238a4527f909c0fc13109a018e9e1ccfead26f5649622b60a80428","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:810541fb8304a4ef762682611ccea5c0b58c9a745f6852723e0c8123ce29bad5"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v3","flavor":"tuna","hardwareScope":"generic","platform":"linux/amd64","variant":"wahoo"},"targetKey":"wahoo:tuna:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":460275238,"desktop":"","digest":"sha256:7ea98257786efe269f3c4f7d5fdf41ae4e5f247e5762f51be9351ccbe12706e6","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apk","repoFamily":""},"publication":{"ref":"ghcr.io/tuna-os/wolffish:base","repository":"ghcr.io/tuna-os/wolffish","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:5e9923db11b6dcb9d25623eb2ed91c376ab59eeea5e8ca18c456583c74c8004f","engineRevision":null,"indexDigest":"sha256:da7e96f8293e150b627cb5da77ef3108337c14f1f83acfde9d4c79902f3a27a1","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:7ea98257786efe269f3c4f7d5fdf41ae4e5f247e5762f51be9351ccbe12706e6"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base","hardwareScope":"generic","platform":"linux/amd64","variant":"wolffish"},"targetKey":"wolffish:base:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1321397810,"desktop":"cosmic","digest":"sha256:9da5436da8d1a92b07bf032bc8c3b82e8bd30d456d5b2144422d2ebd29d5b0db","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apk","repoFamily":""},"publication":{"ref":"ghcr.io/tuna-os/wolffish:cosmic","repository":"ghcr.io/tuna-os/wolffish","tag":"cosmic"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:9797abc5ec2f43dc112725e988a07e02942c23a2c141f1c8914bdcc585e8b28c","engineRevision":null,"indexDigest":"sha256:558aeca44622abcae34345179cd77473299d49bf6713782c828e9f15d04ffe35","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:9da5436da8d1a92b07bf032bc8c3b82e8bd30d456d5b2144422d2ebd29d5b0db"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"cosmic","hardwareScope":"generic","platform":"linux/amd64","variant":"wolffish"},"targetKey":"wolffish:cosmic:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1191000738,"desktop":"gnome","digest":"sha256:2ed625daab25208ad5f4503ab3d7eae98d60e7e58bc3486ef6ce07293b866f85","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apk","repoFamily":""},"publication":{"ref":"ghcr.io/tuna-os/wolffish:gnome","repository":"ghcr.io/tuna-os/wolffish","tag":"gnome"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:8893649cb414dc0a9a4ea6ad10bbab429a40b660e48187918eca4f3c214c2c0e","engineRevision":null,"indexDigest":"sha256:f83eaf9693c6ad517aa7ed858a1a89bbb046a35f2818ad1ed425f0f6cf43a908","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:2ed625daab25208ad5f4503ab3d7eae98d60e7e58bc3486ef6ce07293b866f85"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome","hardwareScope":"generic","platform":"linux/amd64","variant":"wolffish"},"targetKey":"wolffish:gnome:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1350310726,"desktop":"kde","digest":"sha256:7580a8940ca0dbf4e291b8a768d19c065637eb31adacbfe0a1e7aca9ca90fc11","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apk","repoFamily":""},"publication":{"ref":"ghcr.io/tuna-os/wolffish:kde","repository":"ghcr.io/tuna-os/wolffish","tag":"kde"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:476deff830d8433d13e683af1808c3dba438b99af51e757dfc83baee53f1e604","engineRevision":null,"indexDigest":"sha256:5f41014584b43c9346e701054e7bf0665cdef0dff67cf6da720418bd3ce098c6","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:7580a8940ca0dbf4e291b8a768d19c065637eb31adacbfe0a1e7aca9ca90fc11"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde","hardwareScope":"generic","platform":"linux/amd64","variant":"wolffish"},"targetKey":"wolffish:kde:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1145532878,"desktop":"niri","digest":"sha256:5717b048ebcc91b71fe1091fb331f0119d1d1186ab7566694bd9d5b190d382c6","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apk","repoFamily":""},"publication":{"ref":"ghcr.io/tuna-os/wolffish:niri","repository":"ghcr.io/tuna-os/wolffish","tag":"niri"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:ac2581522285cc9ecd0580548ab3dbe9b79157a6431061734d03a2f9f1da000e","engineRevision":null,"indexDigest":"sha256:37c42e79e38c9ee95408b0a1516629def95ff9e70ca42379ddd9ec01f94527a7","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:5717b048ebcc91b71fe1091fb331f0119d1d1186ab7566694bd9d5b190d382c6"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"niri","hardwareScope":"generic","platform":"linux/amd64","variant":"wolffish"},"targetKey":"wolffish:niri:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1124211928,"desktop":"tuna","digest":"sha256:3823e9a842a7b1614427648e225e38a9cf590b2381f46272531b2039275aa4cf","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apk","repoFamily":""},"publication":{"ref":"ghcr.io/tuna-os/wolffish:tuna","repository":"ghcr.io/tuna-os/wolffish","tag":"tuna"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:e0447e39cebcea10b0bf781c23522a63f12909a5f6d7094243c88b9d3d0b5625","engineRevision":null,"indexDigest":"sha256:78def03c85536509706d7ae3acb0ab76f39676167a408818c363d8d8f2f2e7e5","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:3823e9a842a7b1614427648e225e38a9cf590b2381f46272531b2039275aa4cf"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"tuna","hardwareScope":"generic","platform":"linux/amd64","variant":"wolffish"},"targetKey":"wolffish:tuna:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1067657978,"desktop":"xfce","digest":"sha256:1471c5e0cb08dc66455d3571e8811cf23b189e2ac96a8580ae627f3e204a86df","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"apk","repoFamily":""},"publication":{"ref":"ghcr.io/tuna-os/wolffish:xfce","repository":"ghcr.io/tuna-os/wolffish","tag":"xfce"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:5cb0a7189fe948187aeba3c825c66259b3125c0f6968a2f4710a1321500340db","engineRevision":null,"indexDigest":"sha256:04b7cc81ab7826d72209b726144d3f7dc59d97ae85397edeffa4c0effe00ee5a","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:1471c5e0cb08dc66455d3571e8811cf23b189e2ac96a8580ae627f3e204a86df"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce","hardwareScope":"generic","platform":"linux/amd64","variant":"wolffish"},"targetKey":"wolffish:xfce:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1564100991,"desktop":"","digest":"sha256:145a984fe0457fd5986afe18cac695ee2f01bbfae51d852e10c17bfcb2da5ba0","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:base-hwe","repository":"ghcr.io/tuna-os/yellowfin","tag":"base-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:f7b8f65f0de9b57309472cf4eed687d8adbcff96bdaa492963491e8d5f852c06","engineRevision":null,"indexDigest":"sha256:e695f9586a7d5b37b65718eb004fb62a7b02b2937bcf4d0b8819882992aadc3d","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:145a984fe0457fd5986afe18cac695ee2f01bbfae51d852e10c17bfcb2da5ba0"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"yellowfin"},"targetKey":"yellowfin:base-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1558646360,"desktop":"","digest":"sha256:2e6c768de21ee3cfea5d9477d0a731d1e9fc8f7a63bba46a8e42ba4b812d076d","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:base-hwe","repository":"ghcr.io/tuna-os/yellowfin","tag":"base-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:947b567682c24e4c6adc83fa9446353919522fc8d3aba0373219d92431715cd4","engineRevision":null,"indexDigest":"sha256:e695f9586a7d5b37b65718eb004fb62a7b02b2937bcf4d0b8819882992aadc3d","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:2e6c768de21ee3cfea5d9477d0a731d1e9fc8f7a63bba46a8e42ba4b812d076d"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"base-hwe","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"yellowfin"},"targetKey":"yellowfin:base-hwe:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1465872449,"desktop":"","digest":"sha256:370e2e38a2daa1facae19dba9c97314f7f8794afa5c64faee541afda91a7644c","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:base-hwe","repository":"ghcr.io/tuna-os/yellowfin","tag":"base-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:f6f516dcc736a95f1e9eb479e88a05feb7e01d9606415ac708a76bf9b6ce0a88","engineRevision":null,"indexDigest":"sha256:e695f9586a7d5b37b65718eb004fb62a7b02b2937bcf4d0b8819882992aadc3d","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:370e2e38a2daa1facae19dba9c97314f7f8794afa5c64faee541afda91a7644c"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"base-hwe","hardwareScope":"generic","platform":"linux/arm64","variant":"yellowfin"},"targetKey":"yellowfin:base-hwe:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2195906504,"desktop":"","digest":"sha256:e74ceaebfdc87a327b0e2e48595b757e08d50e0df6d87de15d31dd0362dd4e65","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:base-nvidia","repository":"ghcr.io/tuna-os/yellowfin","tag":"base-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:d2b8f01cab9d6f2e459587e8b68c3ce971492d400fefb73066131946eef01e23","engineRevision":null,"indexDigest":"sha256:2287e333e5d3315b5754784f47f4c367b2058db42b15c8cbdbdcbd063da1d2ff","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:e74ceaebfdc87a327b0e2e48595b757e08d50e0df6d87de15d31dd0362dd4e65"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"yellowfin"},"targetKey":"yellowfin:base-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1526298276,"desktop":"","digest":"sha256:7830482ff6068db1cf56cc48ccb8d277a9cc57d77eab921615390cbcbec3ab5e","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:base","repository":"ghcr.io/tuna-os/yellowfin","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:cea8cd16df9f62f3c099527a5f48f64240e4dc3c75728011c0b9046ed478b90e","engineRevision":null,"indexDigest":"sha256:335be0fef3cc515c5bc1496fb95ab51a03e9d97213d19100dd419f45b42db4a1","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:7830482ff6068db1cf56cc48ccb8d277a9cc57d77eab921615390cbcbec3ab5e"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"base","hardwareScope":"generic","platform":"linux/amd64","variant":"yellowfin"},"targetKey":"yellowfin:base:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1524944740,"desktop":"","digest":"sha256:ab364e69c11718dccc63afea45be3a157397d61d0e6b999944de9c9bf9e24d23","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:base","repository":"ghcr.io/tuna-os/yellowfin","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:4e5556683bcbdc324e6416d0f95f386153a31f1a1b6d83b9b8231b4ad2e4aae1","engineRevision":null,"indexDigest":"sha256:335be0fef3cc515c5bc1496fb95ab51a03e9d97213d19100dd419f45b42db4a1","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:ab364e69c11718dccc63afea45be3a157397d61d0e6b999944de9c9bf9e24d23"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"base","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"yellowfin"},"targetKey":"yellowfin:base:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1425110160,"desktop":"","digest":"sha256:ea83ff0c14a26bc28a81d3b8f5a6bc03d359a2bcec0aa97bd09b780dc7bf44d7","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:base","repository":"ghcr.io/tuna-os/yellowfin","tag":"base"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"hardware-scope-unsupported","receiptDigest":null,"resources":null,"status":"unsupported"},"required":true,"resolvedInputs":{"configDigest":"sha256:2c291225ee7aea7559057f5935071e3c1b49818a09217385233e755181209f95","engineRevision":null,"indexDigest":"sha256:335be0fef3cc515c5bc1496fb95ab51a03e9d97213d19100dd419f45b42db4a1","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:ea83ff0c14a26bc28a81d3b8f5a6bc03d359a2bcec0aa97bd09b780dc7bf44d7"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"base","hardwareScope":"generic","platform":"linux/arm64","variant":"yellowfin"},"targetKey":"yellowfin:base:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2005302202,"desktop":"cosmic","digest":"sha256:914945d5aff38eb3db1f0449dd40ec574a4d1d56db24a64e2cfa7b2d505ddd7a","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:cosmic-hwe","repository":"ghcr.io/tuna-os/yellowfin","tag":"cosmic-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:c2cc6d02754679bde0a89089478a36c4e8da24adbc89e4c510070957e54d6b55","engineRevision":null,"indexDigest":"sha256:ef28fbfbe87a6bfcd482dc68c7a87186bb883f105ccd7a2df129d184b105e55c","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:914945d5aff38eb3db1f0449dd40ec574a4d1d56db24a64e2cfa7b2d505ddd7a"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"cosmic-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"yellowfin"},"targetKey":"yellowfin:cosmic-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2640456771,"desktop":"cosmic","digest":"sha256:7c35358562f69e98ab088991bd5270cd722c850d502e3bcd4a9d48171c857cad","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:cosmic-nvidia","repository":"ghcr.io/tuna-os/yellowfin","tag":"cosmic-nvidia"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","inheritedFrom":"yellowfin:cosmic:linux/amd64","isoDigest":"sha256:43495acf00ac32d4e2c074b0322108c74c08604a612798197345dde2f7f79b11","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43429623777,"sha":"d9caeb74007553b3fce16ae846e0863eab7da36f","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-13T14:31:27Z","reason":null,"receiptDigest":"sha256:cdfe079183527408416e772a2d4f0fd0f5cf8cf7244bd277f74e93d00d9d58a6","receiptImageDigest":"sha256:3bb7ec5fc63b27f9468967a8fe6df90f72c705a88f9707754186ada5377a5e1a","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:144f4cf025f90b0238e756e301e5652ed7bcb394136d16e8b1aa7c5ab07030f9","engineRevision":"sha256:399389ecea74de0b9fe8495766a6e33a3592675e2106600f90ea44ae023a1bdd","indexDigest":"sha256:06122644b0844e6cdac4971dd8b8227fb5d32f1c6abdfa04f8eb9dfe325247df","installerRevision":"sha256:735ea3881ba71bf42d24fdd495f6e31cc6e9c595e024e1f9565fa11fb9e4c22c","liveOverlayBaseDigest":"sha256:7c35358562f69e98ab088991bd5270cd722c850d502e3bcd4a9d48171c857cad","liveOverlayDigest":"sha256:8d5b191b6e9884de94e06faf966e21e22e3d9e81574543b4a82808fdd27d69f7","platformManifestDigest":"sha256:7c35358562f69e98ab088991bd5270cd722c850d502e3bcd4a9d48171c857cad"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"cosmic-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"yellowfin"},"targetKey":"yellowfin:cosmic-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2004462726,"desktop":"cosmic","digest":"sha256:2ecb25a3b86c63717b32c80c5c16ab5a483b2c16422cbad65351fca548747012","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:cosmic","repository":"ghcr.io/tuna-os/yellowfin","tag":"cosmic"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:43495acf00ac32d4e2c074b0322108c74c08604a612798197345dde2f7f79b11","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43429623777,"sha":"d9caeb74007553b3fce16ae846e0863eab7da36f","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-13T14:31:27Z","reason":null,"receiptDigest":"sha256:cdfe079183527408416e772a2d4f0fd0f5cf8cf7244bd277f74e93d00d9d58a6","receiptImageDigest":"sha256:3bb7ec5fc63b27f9468967a8fe6df90f72c705a88f9707754186ada5377a5e1a","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:6642fe37b5f7058165cb3738e7da0245ed51f0a1e4c46a788988a758d7957bc5","engineRevision":"sha256:399389ecea74de0b9fe8495766a6e33a3592675e2106600f90ea44ae023a1bdd","indexDigest":"sha256:894b9d7f05c49ab7cb588239fe6e64a174c9c94d6331667f06d4186835a17260","installerRevision":"sha256:735ea3881ba71bf42d24fdd495f6e31cc6e9c595e024e1f9565fa11fb9e4c22c","liveOverlayBaseDigest":"sha256:3bb7ec5fc63b27f9468967a8fe6df90f72c705a88f9707754186ada5377a5e1a","liveOverlayDigest":"sha256:4083156e51717d96ab8f101b5acb55c6209d278fba64c830b619e078cc0db1af","platformManifestDigest":"sha256:3bb7ec5fc63b27f9468967a8fe6df90f72c705a88f9707754186ada5377a5e1a"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"cosmic","hardwareScope":"generic","platform":"linux/amd64","variant":"yellowfin"},"targetKey":"yellowfin:cosmic:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2399904819,"desktop":"gnome","digest":"sha256:260d88d701fbd7d93c5245decbe69f920c30b47b546027229106471ed1020d45","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:gnome-hwe","repository":"ghcr.io/tuna-os/yellowfin","tag":"gnome-hwe"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:b89810de251bd5e795e348a33929209a1ae14ec6d0587ba16cf8b1f8d4f9bc47","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43435708021,"sha":"d9caeb74007553b3fce16ae846e0863eab7da36f","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-13T15:41:35Z","reason":null,"receiptDigest":"sha256:813854e8ba9646f8ba52fa4f2bbdec5a1dcb44619950f036511424952c5f20c0","receiptImageDigest":"sha256:e604d63099bacd621e26ea04fcb8973d1a25fa2d2c0692bf1cac14ffd886fdec","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:4f5c8e12f8a9cbab0f599b739266a73b8e9ee0de44707c8cc190128156c08fba","engineRevision":"sha256:399389ecea74de0b9fe8495766a6e33a3592675e2106600f90ea44ae023a1bdd","indexDigest":"sha256:fb5515e8352c50d057ccf957fe9b548f415a507c44ede0f93001eb8932f0d6f9","installerRevision":"sha256:ff28c254d0f0c3fc303cdcd2d7cae1632a55e6f92f1f887c4c6f00559d82417b","liveOverlayBaseDigest":"sha256:e604d63099bacd621e26ea04fcb8973d1a25fa2d2c0692bf1cac14ffd886fdec","liveOverlayDigest":"sha256:b648c9756f292c5bfde83600a9a5a420dbf900762e76928235e902130fc9ac21","platformManifestDigest":"sha256:e604d63099bacd621e26ea04fcb8973d1a25fa2d2c0692bf1cac14ffd886fdec"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"yellowfin"},"targetKey":"yellowfin:gnome-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2396937009,"desktop":"gnome","digest":"sha256:35f15d228233bb8740e3fd427d17ea687b71aceb6f5c18a325220621d902b3df","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:gnome-hwe","repository":"ghcr.io/tuna-os/yellowfin","tag":"gnome-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:0aab265fbeea0a6d08ff7f56546f4b33e7dd0fb0ea2d87b977ad0c4a52f56766","engineRevision":null,"indexDigest":"sha256:84faf0d6c253562ee892ed44b8c82a6d2eafdf0d6be7b36750271fd3ea3dad18","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:35f15d228233bb8740e3fd427d17ea687b71aceb6f5c18a325220621d902b3df"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"gnome-hwe","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"yellowfin"},"targetKey":"yellowfin:gnome-hwe:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3034567868,"desktop":"gnome","digest":"sha256:445cc6ed2eb4f9c974f11da282db2909b6e1b48b583314112a9e963ccea4b22e","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:gnome-nvidia","repository":"ghcr.io/tuna-os/yellowfin","tag":"gnome-nvidia"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","inheritedFrom":"yellowfin:gnome:linux/amd64","isoDigest":"sha256:ed605fb99c95707e2b52f87f3e981029d555d8337016d71d6d0291c9fb82a6f7","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":42433495020,"sha":"47d73427cbc09559c2112b649701207a40e4cb71","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-08T03:11:11Z","reason":null,"receiptDigest":"sha256:27ca38794686c4a40fee4ebf80ac5d42bc4ecbf73e9999915f96fef0a07049ed","receiptImageDigest":"sha256:04aa1acf6115143eaa0674d04edb6f3cc5c4222e4fe01831b238324748b5a786","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:a10ca4aca6df3a717a40aa5aa384fe51630c0b770c0cf369a15906f3eca691fa","engineRevision":"sha256:2b47b4b078edd5172b4d920a4863d269fd45a5905c1bfb859e91ab9c071c23f5","indexDigest":"sha256:f474c039d23bb478cc0d0e3a8f04da6a4cdc5c86c2af1708032796165c2f3662","installerRevision":"sha256:ff28c254d0f0c3fc303cdcd2d7cae1632a55e6f92f1f887c4c6f00559d82417b","liveOverlayBaseDigest":"sha256:445cc6ed2eb4f9c974f11da282db2909b6e1b48b583314112a9e963ccea4b22e","liveOverlayDigest":"sha256:204aeac62fa71d2a95ec63411892a1cd3e887915f5cb98604539345f4516760e","platformManifestDigest":"sha256:445cc6ed2eb4f9c974f11da282db2909b6e1b48b583314112a9e963ccea4b22e"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"yellowfin"},"targetKey":"yellowfin:gnome-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2399082745,"desktop":"gnome","digest":"sha256:ce2efebe74f2ff4a43456501dbd2cb32c05d0cc0ddec0f91c5da57d913a4038d","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:gnome","repository":"ghcr.io/tuna-os/yellowfin","tag":"gnome"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:ed605fb99c95707e2b52f87f3e981029d555d8337016d71d6d0291c9fb82a6f7","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":42433495020,"sha":"47d73427cbc09559c2112b649701207a40e4cb71","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-08T03:11:11Z","reason":null,"receiptDigest":"sha256:27ca38794686c4a40fee4ebf80ac5d42bc4ecbf73e9999915f96fef0a07049ed","receiptImageDigest":"sha256:04aa1acf6115143eaa0674d04edb6f3cc5c4222e4fe01831b238324748b5a786","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:1f0e8b00eb48b0960a5e983ad7b556ec1c223934c9c08ee6cac4cc3649df610c","engineRevision":"sha256:2b47b4b078edd5172b4d920a4863d269fd45a5905c1bfb859e91ab9c071c23f5","indexDigest":null,"installerRevision":"sha256:ff28c254d0f0c3fc303cdcd2d7cae1632a55e6f92f1f887c4c6f00559d82417b","liveOverlayBaseDigest":"sha256:04aa1acf6115143eaa0674d04edb6f3cc5c4222e4fe01831b238324748b5a786","liveOverlayDigest":"sha256:99585c88442b91202f314e4e151f49b93c1419d252720401436b5269c3918a17","platformManifestDigest":"sha256:04aa1acf6115143eaa0674d04edb6f3cc5c4222e4fe01831b238324748b5a786"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"gnome","hardwareScope":"generic","platform":"linux/amd64","variant":"yellowfin"},"targetKey":"yellowfin:gnome:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2396137342,"desktop":"gnome","digest":"sha256:f89bec7235084d2230890ab4ebd808c6eb86e9cd8b4f7cc7809196bfed20ab29","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:gnome","repository":"ghcr.io/tuna-os/yellowfin","tag":"gnome"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:020c244364854cd31f1b256700bbe7986eec8d810efae7bacc24fc1470e1c7f2","engineRevision":null,"indexDigest":"sha256:4e15b40ff09af5c57923a5181aa84389de0ecbc59261330c6ff51c15d588545a","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:f89bec7235084d2230890ab4ebd808c6eb86e9cd8b4f7cc7809196bfed20ab29"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"gnome","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"yellowfin"},"targetKey":"yellowfin:gnome:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3089689807,"desktop":"kde","digest":"sha256:18588cd6ea7c915b42c72828f803264d5e754ad2f69312e1089612952a0f1c0b","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:kde-hwe","repository":"ghcr.io/tuna-os/yellowfin","tag":"kde-hwe"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:35b361c992ed2f6eddb2252fec0b6adc096dd266fb24878e234a4a0d5323e728","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43800951249,"sha":"5e451a3bdea49104ca88f81af7ef3e9ef704af44","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-16T06:21:36Z","reason":null,"receiptDigest":"sha256:fb1294fcf69bb9b29ca9211b06eb21c569bd21d9e51640862a04c4c73cff3641","receiptImageDigest":"sha256:9d23845656fe3c3d53840eecbdbf851092686d6d89067ca6e01c2dcbcd8d3a49","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:24dd93fda5f571e4bb30e576a43ae5438245d24627f67b92e865339a8fd3befd","engineRevision":"sha256:53f9d21b2cbc2d87cfb012ce613f6e9b7e94374c80ca20ead678d2ecadedc550","indexDigest":"sha256:33b280759d58305076f64a7893f3abedbd1b848642261897fbf4cc1e8f5bbe42","installerRevision":"sha256:63d65eb8e758a7625d711004d3043110dac4757b847a57b5166718c8827b2322","liveOverlayBaseDigest":"sha256:9d23845656fe3c3d53840eecbdbf851092686d6d89067ca6e01c2dcbcd8d3a49","liveOverlayDigest":"sha256:d41f3cfff202fdf0b01219954c386616a1ecb4fe085689bb32c0591bd521358c","platformManifestDigest":"sha256:9d23845656fe3c3d53840eecbdbf851092686d6d89067ca6e01c2dcbcd8d3a49"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"yellowfin"},"targetKey":"yellowfin:kde-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3083028511,"desktop":"kde","digest":"sha256:6a34e6d90d52d5135ec6d273df3e22623f6b84fa8ab49805d61d0e49f288ef74","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:kde-hwe","repository":"ghcr.io/tuna-os/yellowfin","tag":"kde-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:725df7ad3c2b73470197e73ae291238e2d5df28db06d9da82ae08db414fed63a","engineRevision":null,"indexDigest":"sha256:c0d714838b370e3273468d656f87e2d1705f505e923d3538b31132bde96d1b30","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:6a34e6d90d52d5135ec6d273df3e22623f6b84fa8ab49805d61d0e49f288ef74"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"kde-hwe","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"yellowfin"},"targetKey":"yellowfin:kde-hwe:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2960417638,"desktop":"kde","digest":"sha256:298a373e1a10a08b9ae7675a7a580685ff34e8faf80ea640e13bfad795cb3a32","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:kde-hwe","repository":"ghcr.io/tuna-os/yellowfin","tag":"kde-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:ae6367de549446b1faef354b4b6625d6ab1cf2a70848c46ed4955aabb02d73b6","engineRevision":null,"indexDigest":"sha256:c0d714838b370e3273468d656f87e2d1705f505e923d3538b31132bde96d1b30","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:298a373e1a10a08b9ae7675a7a580685ff34e8faf80ea640e13bfad795cb3a32"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"kde-hwe","hardwareScope":"generic","platform":"linux/arm64","variant":"yellowfin"},"targetKey":"yellowfin:kde-hwe:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3725335578,"desktop":"kde","digest":"sha256:5b09da05c10ff626ab88eb15c2d4f7935ab1d6e4733bdbd3beca4d9e62efb36c","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:kde-nvidia","repository":"ghcr.io/tuna-os/yellowfin","tag":"kde-nvidia"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","inheritedFrom":"yellowfin:kde:linux/amd64","isoDigest":"sha256:be967696ff080299dd0466895e889b80e5121b55f7434b8f07e8445b77c264dc","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43656483731,"sha":"c7c19fc023191d3f1fe54f7b0e8d8087b23ad2a4","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-15T02:31:06Z","reason":null,"receiptDigest":"sha256:484e267667d7e1d07e0d4756875d23617cb967a324a6309d9bf64e6b5cba0fac","receiptImageDigest":"sha256:e23433e450e23c338a4982027486bfbc4d0f433fe3c84d89f13fb07da922c22c","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:c1fe92dd001a85c05d8945504892bb091a0981d3606c1cb25cbc5a025e190033","engineRevision":"sha256:53f9d21b2cbc2d87cfb012ce613f6e9b7e94374c80ca20ead678d2ecadedc550","indexDigest":"sha256:510e735e5de9c14cd471606c397c9d27d4c2753449973c0d6aba7edd54ec56e4","installerRevision":"sha256:393513f6ce1008c0ad4453ed631bed8376f78b0a540d2093c78af0d5d05c184d","liveOverlayBaseDigest":"sha256:5b09da05c10ff626ab88eb15c2d4f7935ab1d6e4733bdbd3beca4d9e62efb36c","liveOverlayDigest":"sha256:f8c72872e8b4f313cb6108b985bb85a5fc492be19111e77e74dfcda95015cb41","platformManifestDigest":"sha256:5b09da05c10ff626ab88eb15c2d4f7935ab1d6e4733bdbd3beca4d9e62efb36c"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"yellowfin"},"targetKey":"yellowfin:kde-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3090561496,"desktop":"kde","digest":"sha256:6dbb5248898be2f60464e5a14ddb9fa7cf5e1827a90cb551ce6bddfaa79bcf4e","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:kde","repository":"ghcr.io/tuna-os/yellowfin","tag":"kde"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:be967696ff080299dd0466895e889b80e5121b55f7434b8f07e8445b77c264dc","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":43656483731,"sha":"c7c19fc023191d3f1fe54f7b0e8d8087b23ad2a4","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-15T02:31:06Z","reason":null,"receiptDigest":"sha256:484e267667d7e1d07e0d4756875d23617cb967a324a6309d9bf64e6b5cba0fac","receiptImageDigest":"sha256:e23433e450e23c338a4982027486bfbc4d0f433fe3c84d89f13fb07da922c22c","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:da6d14960001841f00754942943e478052fc7abcc3c563bb4cffae925a02d2d1","engineRevision":"sha256:53f9d21b2cbc2d87cfb012ce613f6e9b7e94374c80ca20ead678d2ecadedc550","indexDigest":"sha256:47555f0aaf900c26894676df31579e422408734379197d66359e42611862a3b4","installerRevision":"sha256:393513f6ce1008c0ad4453ed631bed8376f78b0a540d2093c78af0d5d05c184d","liveOverlayBaseDigest":"sha256:e23433e450e23c338a4982027486bfbc4d0f433fe3c84d89f13fb07da922c22c","liveOverlayDigest":"sha256:db1ff14f2e500baf0731ca25e6624b62f20e31f57af8857e7fcc0fcd7aaf1c1d","platformManifestDigest":"sha256:e23433e450e23c338a4982027486bfbc4d0f433fe3c84d89f13fb07da922c22c"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"kde","hardwareScope":"generic","platform":"linux/amd64","variant":"yellowfin"},"targetKey":"yellowfin:kde:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":3084234303,"desktop":"kde","digest":"sha256:8b886c5e5df2ff22dcdcad6fa7aec2228830a2503496a0eeef849f46118f1d72","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:kde","repository":"ghcr.io/tuna-os/yellowfin","tag":"kde"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:76f230ce2523feb5ba89ccd4f6697fb93d19703ff24292f5b3e5afc949ad6d2f","engineRevision":null,"indexDigest":"sha256:f854678b3977f884439396fa9f4e99a96639a5d603c24e26a1b1b816aff85668","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:8b886c5e5df2ff22dcdcad6fa7aec2228830a2503496a0eeef849f46118f1d72"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"kde","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"yellowfin"},"targetKey":"yellowfin:kde:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2962237218,"desktop":"kde","digest":"sha256:8f3be040d61471be96cabfc0484952258444d9bffaad1268f012a07b3caa7238","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:kde","repository":"ghcr.io/tuna-os/yellowfin","tag":"kde"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:dabc31c9393d2cf507e6e6bc13c439252e8549fcb8eeeabde2f3dc0ae1e35f6b","engineRevision":null,"indexDigest":"sha256:f854678b3977f884439396fa9f4e99a96639a5d603c24e26a1b1b816aff85668","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:8f3be040d61471be96cabfc0484952258444d9bffaad1268f012a07b3caa7238"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"kde","hardwareScope":"generic","platform":"linux/arm64","variant":"yellowfin"},"targetKey":"yellowfin:kde:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1869092124,"desktop":"niri","digest":"sha256:98da57f9e66aedefa10721603d7fa92efb23c21a3c50bad080286388287f51c8","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:niri-hwe","repository":"ghcr.io/tuna-os/yellowfin","tag":"niri-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:bb7ddeea8a6338680ebd68929625d0a403b16f70e8de4b77fe1022a6f2dc3f62","engineRevision":null,"indexDigest":"sha256:aa05a49f8320a50a82ca27849efe27d2090bd4b7f32ef6cf368cdf7c15a963d8","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:98da57f9e66aedefa10721603d7fa92efb23c21a3c50bad080286388287f51c8"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"niri-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"yellowfin"},"targetKey":"yellowfin:niri-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1878307978,"desktop":"niri","digest":"sha256:915f946f9be2942fb17b0a667c963b605c9e160028b22d613498c36622185443","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:niri-hwe","repository":"ghcr.io/tuna-os/yellowfin","tag":"niri-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:c7fc5deef7cae98eaa5b3dbb4c42d1a39640242f226d8af2ca1cf3944516c654","engineRevision":null,"indexDigest":"sha256:aa05a49f8320a50a82ca27849efe27d2090bd4b7f32ef6cf368cdf7c15a963d8","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:915f946f9be2942fb17b0a667c963b605c9e160028b22d613498c36622185443"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"niri-hwe","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"yellowfin"},"targetKey":"yellowfin:niri-hwe:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1757857190,"desktop":"niri","digest":"sha256:580dafd1a101583a92b342d990e05c4c76499e345facb942d1df355ecfb8c3d8","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:niri-hwe","repository":"ghcr.io/tuna-os/yellowfin","tag":"niri-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:29da10f2314bd6c503596e1669d67b22faa1e80fadb7ccfc827019c665e71f64","engineRevision":null,"indexDigest":"sha256:aa05a49f8320a50a82ca27849efe27d2090bd4b7f32ef6cf368cdf7c15a963d8","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:580dafd1a101583a92b342d990e05c4c76499e345facb942d1df355ecfb8c3d8"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"niri-hwe","hardwareScope":"generic","platform":"linux/arm64","variant":"yellowfin"},"targetKey":"yellowfin:niri-hwe:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2505891616,"desktop":"niri","digest":"sha256:3b1b778fcd298a1782992f67f8b4b68418f95254913a935e3cf74f9b6d521abd","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:niri-nvidia","repository":"ghcr.io/tuna-os/yellowfin","tag":"niri-nvidia"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:10e8264031c54266e31594977790c8b4debc723a0efdcb11f83a47c090ac6e7b","engineRevision":null,"indexDigest":"sha256:af73cf3892ff91db2c57c89f0fa3bad6a0c42c0f93a05bb16a0d6271ae30eba9","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:3b1b778fcd298a1782992f67f8b4b68418f95254913a935e3cf74f9b6d521abd"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"niri-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"yellowfin"},"targetKey":"yellowfin:niri-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1872043091,"desktop":"niri","digest":"sha256:bde2afcc7f4ed8f888286cab88cbe673083c8a5790d3bb6002fe3854e238b867","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:niri","repository":"ghcr.io/tuna-os/yellowfin","tag":"niri"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:68c1b98f3166c47d3ca97728346a7e985c0267540716995b274764bd98880b31","engineRevision":null,"indexDigest":"sha256:23abf5d961b0115cca21ef048de36ed8b6ce93c1a83ba02280d0e2dd8069d8bd","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:bde2afcc7f4ed8f888286cab88cbe673083c8a5790d3bb6002fe3854e238b867"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"niri","hardwareScope":"generic","platform":"linux/amd64","variant":"yellowfin"},"targetKey":"yellowfin:niri:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1881393476,"desktop":"niri","digest":"sha256:a4f9d83e5abe950f413df2ba5cbc6279db5bcf938f1e7d8ca94bb69b4f3a9621","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:niri","repository":"ghcr.io/tuna-os/yellowfin","tag":"niri"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:983de340dc538310835448bc811a41998336f5d21a8650fac0970af649919422","engineRevision":null,"indexDigest":"sha256:23abf5d961b0115cca21ef048de36ed8b6ce93c1a83ba02280d0e2dd8069d8bd","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:a4f9d83e5abe950f413df2ba5cbc6279db5bcf938f1e7d8ca94bb69b4f3a9621"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"niri","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"yellowfin"},"targetKey":"yellowfin:niri:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"arm64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1761048450,"desktop":"niri","digest":"sha256:2bba22b34f1fcfcf8090310c18d44a53dc7c53204340e9a41dd6b80e4d8e8753","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:niri","repository":"ghcr.io/tuna-os/yellowfin","tag":"niri"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:5b48991a503ab0eec0a94d29ba8da357e3ea0ce35e24c097a471a682c3c45c6e","engineRevision":null,"indexDigest":"sha256:23abf5d961b0115cca21ef048de36ed8b6ce93c1a83ba02280d0e2dd8069d8bd","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:2bba22b34f1fcfcf8090310c18d44a53dc7c53204340e9a41dd6b80e4d8e8753"},"scheduled":true,"target":{"cpuBaseline":"armv8-a","flavor":"niri","hardwareScope":"generic","platform":"linux/arm64","variant":"yellowfin"},"targetKey":"yellowfin:niri:linux/arm64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1808255287,"desktop":"tuna","digest":"sha256:3f96b02c82aa267351c9114ffaf6f256a68cf871d7e801b85ab59ea3a614f685","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:tuna","repository":"ghcr.io/tuna-os/yellowfin","tag":"tuna"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:cd73a2cc61e66f2a7bc1994751a354da02fd5d4714cc2727ae26b4118b553948","engineRevision":null,"indexDigest":"sha256:68cbe935f2a2519f711be7ec919ff6609e475dc12cad806151d12f42d7858d29","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:3f96b02c82aa267351c9114ffaf6f256a68cf871d7e801b85ab59ea3a614f685"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"tuna","hardwareScope":"generic","platform":"linux/amd64","variant":"yellowfin"},"targetKey":"yellowfin:tuna:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1667496050,"desktop":"xfce","digest":"sha256:64cf57dd5ade3ac17870ff37f107ee3a2d10b218d8b1769dc553b4b1bea142b8","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:xfce-hwe","repository":"ghcr.io/tuna-os/yellowfin","tag":"xfce-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"no-qualification-receipt","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:53bf4116ddf301b6c87d91cd603c6b510c04bb979c8dccc1b8c26b0fdb1e77fc","engineRevision":null,"indexDigest":"sha256:4ef2a89647fdecec9131380845f3f534d24185b911e657cfba399ece498e42be","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:64cf57dd5ade3ac17870ff37f107ee3a2d10b218d8b1769dc553b4b1bea142b8"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce-hwe","hardwareScope":"generic","platform":"linux/amd64","variant":"yellowfin"},"targetKey":"yellowfin:xfce-hwe:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1667819535,"desktop":"xfce","digest":"sha256:f563ec567589248fe05eace8a55734513a0c44142563994ba6c84410a806ddaf","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:xfce-hwe","repository":"ghcr.io/tuna-os/yellowfin","tag":"xfce-hwe"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:aac4cc3747766cc273b7a24fb1ca2572eef0bd7812a18ea43683a4fc03074585","engineRevision":null,"indexDigest":"sha256:4ef2a89647fdecec9131380845f3f534d24185b911e657cfba399ece498e42be","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:f563ec567589248fe05eace8a55734513a0c44142563994ba6c84410a806ddaf"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"xfce-hwe","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"yellowfin"},"targetKey":"yellowfin:xfce-hwe:linux/amd64/v2"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":2301474154,"desktop":"xfce","digest":"sha256:4d2f9a0de368c94e13afee955aa5fad7dcc973e898411365bbc1b32a108339ed","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:xfce-nvidia","repository":"ghcr.io/tuna-os/yellowfin","tag":"xfce-nvidia"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","inheritedFrom":"yellowfin:xfce:linux/amd64","isoDigest":"sha256:359c3029bdd829b18b88927f3844bde37d4f4f6b7a1a8421801cd4c820d9437a","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":44803712242,"sha":"5823657f78d515f3ae5525c4a2b81ad42af9f78b","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-20T22:16:01Z","reason":null,"receiptDigest":"sha256:5ae36b52acf2a1559d70fbcddd4c740c69841839e6d76ccc49f4a8a7c2487eac","receiptImageDigest":"sha256:4f4c38d84666a18097c0b5d8cc2fe9829059d7ff23bf9da5f823ed3fd8beffc5","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:851a3b63ccdb4d23ec22326631bb4ae726586ca8f3523337cc372f3469a69a70","engineRevision":"sha256:b7373922a826a803b410da2a7f8a6aaaa4a928cc09ebca363bef70074c590d1a","indexDigest":"sha256:c6b541742cfcc33363ecba8994fd4f0800b1a334cf3c787c0a145c3e0b2ff409","installerRevision":"sha256:1333f2fb7c44f20be82cee46cbc23b0eebc19a8be7e3f31f7e8739036ff772a3","liveOverlayBaseDigest":"sha256:4d2f9a0de368c94e13afee955aa5fad7dcc973e898411365bbc1b32a108339ed","liveOverlayDigest":"sha256:de33011ecd445949730a32a8f3ef01b874cf441ecdda338291e56fbbab8cf200","platformManifestDigest":"sha256:4d2f9a0de368c94e13afee955aa5fad7dcc973e898411365bbc1b32a108339ed"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce-nvidia","hardwareScope":"generic","platform":"linux/amd64","variant":"yellowfin"},"targetKey":"yellowfin:xfce-nvidia:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":null}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1666735995,"desktop":"xfce","digest":"sha256:15f28aecc3c23a9023ebf5d72eb944103aa73673a8110c5745cce65853fc9509","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:xfce","repository":"ghcr.io/tuna-os/yellowfin","tag":"xfce"},"qualification":{"browser":null,"browserBuildReceiptDigest":null,"buildOrigin":"browser","isoDigest":"sha256:359c3029bdd829b18b88927f3844bde37d4f4f6b7a1a8421801cd4c820d9437a","producer":{"ref":"refs/heads/main","repository":"tuna-os/iso-builder","runAttempt":1,"runId":44803712242,"sha":"5823657f78d515f3ae5525c4a2b81ad42af9f78b","workflow":".github/workflows/ci.yml"},"qualifiedAt":"2026-11-20T22:16:01Z","reason":null,"receiptDigest":"sha256:5ae36b52acf2a1559d70fbcddd4c740c69841839e6d76ccc49f4a8a7c2487eac","receiptImageDigest":"sha256:4f4c38d84666a18097c0b5d8cc2fe9829059d7ff23bf9da5f823ed3fd8beffc5","receiptPlatform":"linux/amd64","receiptSchema":"BrowserIsoQualificationReceipt/v1","resources":null,"status":"qualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:ec19283e4e43e8a9f6c75a4453c38860b8296da8bdd574f0bfff7dbdf192bbd8","engineRevision":"sha256:b7373922a826a803b410da2a7f8a6aaaa4a928cc09ebca363bef70074c590d1a","indexDigest":null,"installerRevision":"sha256:1333f2fb7c44f20be82cee46cbc23b0eebc19a8be7e3f31f7e8739036ff772a3","liveOverlayBaseDigest":"sha256:4f4c38d84666a18097c0b5d8cc2fe9829059d7ff23bf9da5f823ed3fd8beffc5","liveOverlayDigest":"sha256:1e58c332712d84e9eb80f8672e2303441c6e823696b64ebb68ac745cb8110ea5","platformManifestDigest":"sha256:4f4c38d84666a18097c0b5d8cc2fe9829059d7ff23bf9da5f823ed3fd8beffc5"},"scheduled":true,"target":{"cpuBaseline":"x86-64","flavor":"xfce","hardwareScope":"generic","platform":"linux/amd64","variant":"yellowfin"},"targetKey":"yellowfin:xfce:linux/amd64"},{"availability":{"available":true,"ociPlatform":{"architecture":"amd64","os":"linux","variant":"v2"}},"facts":{"bootBackend":null,"bootc":true,"compressedSize":1666973249,"desktop":"xfce","digest":"sha256:1945dee62066c0529426dd4d9f74d7b4cafe61b88e50d8ef3cf2230285b6c18e","hasSdBoot":false,"kernelVer":"","layerCount":65,"pkgManager":"dnf","repoFamily":"fedora"},"publication":{"ref":"ghcr.io/tuna-os/yellowfin:xfce","repository":"ghcr.io/tuna-os/yellowfin","tag":"xfce"},"qualification":{"browser":null,"qualifiedAt":null,"reason":"platform-has-no-receipt-basis","receiptDigest":null,"resources":null,"status":"unqualified"},"required":true,"resolvedInputs":{"configDigest":"sha256:1e39b2e330751f16019fc668e375514b01590790eea5f810839c26dfe3a3332c","engineRevision":null,"indexDigest":"sha256:0c548959ce6b8af3d0308c199e96758bd6419cd12dfb2e8a0af4285aa9350a7e","installerRevision":null,"liveOverlayBaseDigest":null,"liveOverlayDigest":null,"platformManifestDigest":"sha256:1945dee62066c0529426dd4d9f74d7b4cafe61b88e50d8ef3cf2230285b6c18e"},"scheduled":true,"target":{"cpuBaseline":"x86-64-v2","flavor":"xfce","hardwareScope":"generic","platform":"linux/amd64/v2","variant":"yellowfin"},"targetKey":"yellowfin:xfce:linux/amd64/v2"}]};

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
    // Historical producers remain valid alongside the current repository.
    const producer = (p.repository === "tuna-os/escape-hatch" && p.workflow === ".github/workflows/iso-builder-ci.yml") ||
      (p.repository === "tuna-os/media-writer" && p.workflow === ".github/workflows/iso-builder-ci.yml") ||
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
