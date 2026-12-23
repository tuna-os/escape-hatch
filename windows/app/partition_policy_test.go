package main

import (
	"context"
	"go/ast"
	"go/parser"
	"go/token"
	"os"
	"os/exec"
	"path"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"testing"
)

// notInstallProductFiles are the paths under \wootc that the scan finds and
// the partition removal audit leaves out on purpose, with the reason. No
// install step writes them. A new file belongs in
// Get-WootcPartitionProductFiles, not here, unless the audit must stop for it.
var notInstallProductFiles = map[string]string{
	"wootc/.run-account-*.json":               "a search pattern of the Linux window feature",
	"wootc/SHA256SUMS.sig":                    "read from the release, beside the runtime of the Linux window feature",
	"wootc/vm/firmware-vars.fd":               "state of the Linux window feature",
	"wootc/vm/qemu.log":                       "state of the Linux window feature",
	"wootc/vm/state.json":                     "state of the Linux window feature",
	"wootc/debian/shimx64.efi":                "a boot file read from beside the app",
	"wootc/debian/systemd-bootx64.efi.signed": "a boot file read from beside the app",
}

// installPathNames gives the wootc-relative value of the names that stand for
// the wootc directory or its install directory across the engine.
var installPathNames = map[string]string{
	"root": "wootc", "wDir": "wootc",
}

// enginePaths is every file under \wootc that the engine's sources name with
// filepath.Join, relative to the drive, with the source position.
func enginePaths(t *testing.T) map[string]string {
	t.Helper()
	sources, err := filepath.Glob("*.go")
	if err != nil {
		t.Fatal(err)
	}
	fset := token.NewFileSet()
	var files []*ast.File
	constants := map[string]string{}
	for _, name := range sources {
		if strings.HasSuffix(name, "_test.go") {
			continue
		}
		file, err := parser.ParseFile(fset, name, nil, 0)
		if err != nil {
			t.Fatal(err)
		}
		files = append(files, file)
		ast.Inspect(file, func(node ast.Node) bool {
			spec, ok := node.(*ast.ValueSpec)
			if !ok || len(spec.Names) != len(spec.Values) {
				return true
			}
			for i, value := range spec.Values {
				if text, ok := stringLiteral(value); ok {
					constants[spec.Names[i].Name] = text
				}
			}
			return true
		})
	}
	found := map[string]string{}
	for _, file := range files {
		for _, decl := range file.Decls {
			fn, ok := decl.(*ast.FuncDecl)
			if !ok || fn.Body == nil {
				continue
			}
			locals := map[string]string{}
			ast.Inspect(fn.Body, func(node ast.Node) bool {
				switch node := node.(type) {
				case *ast.AssignStmt:
					if len(node.Lhs) == 1 && len(node.Rhs) == 1 {
						if name, ok := node.Lhs[0].(*ast.Ident); ok {
							if value, ok := enginePath(node.Rhs[0], locals, constants); ok {
								locals[name.Name] = value
							}
						}
					}
				case *ast.CallExpr:
					value, ok := enginePath(node, locals, constants)
					if ok && strings.HasPrefix(value, "wootc/") && path.Ext(value) != "" {
						found[value] = fset.Position(node.Pos()).String()
					}
				}
				return true
			})
		}
	}
	return found
}

func stringLiteral(expr ast.Expr) (string, bool) {
	literal, ok := expr.(*ast.BasicLit)
	if !ok || literal.Kind != token.STRING {
		return "", false
	}
	text, err := strconv.Unquote(literal.Value)
	return text, err == nil
}

func enginePath(expr ast.Expr, locals, constants map[string]string) (string, bool) {
	if text, ok := stringLiteral(expr); ok {
		return text, true
	}
	switch expr := expr.(type) {
	case *ast.Ident:
		for _, names := range []map[string]string{locals, installPathNames, constants} {
			if value, ok := names[expr.Name]; ok {
				return value, true
			}
		}
	case *ast.CallExpr:
		if name, ok := expr.Fun.(*ast.Ident); ok && (name.Name == "wootcDir" || name.Name == "storageWootcDir") {
			return "wootc", true
		}
		selector, ok := expr.Fun.(*ast.SelectorExpr)
		if !ok || selector.Sel.Name != "Join" {
			return "", false
		}
		var parts []string
		for _, arg := range expr.Args {
			part, ok := enginePath(arg, locals, constants)
			if !ok {
				return "", false
			}
			parts = append(parts, part)
		}
		return path.Join(parts...), true
	}
	return "", false
}

// installPaths is every fixed file name under \wootc that the engine, its
// download list and the deployer name, with where it was found.
func installPaths(t *testing.T) map[string]string {
	t.Helper()
	named := enginePaths(t)
	// Each of these is written by another code shape. Without them the scan
	// below could pass because it found nothing.
	for _, known := range []string{
		"wootc/known-folders.json", "wootc/install/journal.json", "wootc/install/boot-txn.json",
		"wootc/install/clock.json", "wootc/install/locale.json", "wootc/install/printers.json",
		"wootc/install/slurp/session/candidates.json",
	} {
		if named[known] == "" {
			t.Errorf("the scan of the engine's sources did not find %s", known)
		}
	}
	for _, name := range deployerArtifacts {
		named["wootc/install/"+name] = "deployerArtifacts"
	}
	// The deployer leaves its own records on the same drive.
	deployer, err := os.ReadFile("../payload/deployer/deploy.sh")
	if err != nil {
		t.Fatal(err)
	}
	records := regexp.MustCompile(`/mnt/ntfs/(wootc/(?:install|logs)/[\w./-]+\.(?:json|log))\b`).FindAllStringSubmatch(string(deployer), -1)
	if len(records) == 0 {
		t.Error("the scan of deploy.sh found no record")
	}
	for _, record := range records {
		named[record[1]] = "deploy.sh"
	}
	// Joined by code that the scan of the engine cannot follow.
	for _, file := range []string{mokNewFileName, mokAuthFileName} {
		named["wootc/install/"+mokRequestDirName+"/"+file] = "mok_request.go"
	}
	named["wootc/install/"+linuxGraduationLogName] = "payload/graduate"
	for _, name := range []string{e2eRestartRecordName, nativeExitRecordName, "e2e-ready.json"} {
		named["wootc/"+name] = "e2eDrivePath"
	}
	return named
}

// The partition removal audit stops at every file that it does not list. A
// file that the engine writes under \wootc and that the list lacks blocks the
// removal of every installation that has it (#620: clock.json, printers.json
// and others did).
func TestPartitionPolicyListsEveryEngineFile(t *testing.T) {
	policy, err := os.ReadFile("partition-policy.ps1")
	if err != nil {
		t.Fatal(err)
	}
	_, list, ok := strings.Cut(string(policy), "function Get-WootcPartitionProductFiles {")
	if !ok {
		t.Fatal("no product file list in partition-policy.ps1")
	}
	list, _, _ = strings.Cut(list, "\n}")
	listed := map[string]bool{}
	for _, match := range regexp.MustCompile(`'([^']+)'`).FindAllStringSubmatch(list, -1) {
		listed[match[1]] = true
	}

	named := installPaths(t)
	for file, position := range named {
		if !listed[file] && notInstallProductFiles[file] == "" {
			t.Errorf("%s (%s) is not in Get-WootcPartitionProductFiles: it would block partition removal", file, position)
		}
	}
	for file := range notInstallProductFiles {
		if named[file] == "" || listed[file] {
			t.Errorf("%s no longer needs its exception", file)
		}
	}
}

// policyShell is the PowerShell that runs the policy: on Windows the one that
// the engine uses. The CI runners have one, so a missing one fails there
// instead of skipping the contract.
func policyShell(t *testing.T) string {
	t.Helper()
	for _, name := range []string{"powershell", "pwsh"} {
		if shell, err := exec.LookPath(name); err == nil {
			return shell
		}
	}
	if os.Getenv("GITHUB_ACTIONS") != "" {
		t.Fatal("no PowerShell on this runner to run partition-policy.ps1")
	}
	t.Skip("no PowerShell here to run partition-policy.ps1")
	return ""
}

func writePolicyFixture(t *testing.T, drive, name string) {
	t.Helper()
	file := filepath.Join(drive, filepath.FromSlash(name))
	if err := os.MkdirAll(filepath.Dir(file), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(file, []byte("fixture"), 0o600); err != nil {
		t.Fatal(err)
	}
}

// installedDrive is a drive after an install, a failed boot and a visit to
// the Manage screen. The writers whose file names vary run for real; every
// file with a fixed name comes from the scan of the sources.
func installedDrive(t *testing.T) string {
	t.Helper()
	drive := t.TempDir()
	root := filepath.Join(drive, "wootc")
	for name := range installPaths(t) {
		if notInstallProductFiles[name] == "" {
			writePolicyFixture(t, drive, name)
		}
	}
	if err := os.MkdirAll(filepath.Join(root, "install", "wifi"), 0o700); err != nil {
		t.Fatal(err)
	}

	registry, _, _ := newPinRegistry(t)
	image := registry.srv.Listener.Addr().String() + "/owner/name:latest"
	if err := stageImageBundleAt(context.Background(), filepath.Join(root, "bundle"), image, "", customImageSigner{}, nil); err != nil {
		t.Fatal(err)
	}
	// A download that was cut off.
	writePolicyFixture(t, drive, "wootc/bundle/oci/blobs/sha256/"+strings.Repeat("a1", 32)+".part")

	// Every source of the repair bundle is there, so it has every name.
	for _, source := range repairBundleSources {
		file := filepath.Join(root, source)
		if _, err := os.Stat(file); err == nil {
			continue
		}
		if err := os.WriteFile(file, []byte("fixture"), 0o600); err != nil {
			t.Fatal(err)
		}
		defer os.Remove(file)
	}
	obs := armedObservation(firmwareDump([]string{"{bootmgr}"}, []string{testWootcGUID}, wootcApp))
	bundle, err := writeRepairBundle(root, obs, planBootRepair(obs))
	if err != nil {
		t.Fatal(err)
	}
	if entries, err := os.ReadDir(bundle); err != nil || len(entries) != len(repairBundleSources)+4 {
		t.Fatalf("the repair bundle has %d files: %v", len(entries), err)
	}

	profile := newFakeProfile(t)
	pictures := filepath.Join(profile.profile, "Pictures")
	in := profile.inputs()
	in.History = []string{
		writeFixture(t, filepath.Join(pictures, "Our Summer (2024) at the very long beach of the north.JPG"), jpegBytes("a")),
		writeFixture(t, filepath.Join(pictures, "\u6d77.png"), pngBytes("b")),
		writeFixture(t, filepath.Join(pictures, "c.bmp"), []byte("BM bitmap")),
		writeFixture(t, filepath.Join(pictures, "d.webp"), []byte("RIFF0000WEBPVP8 ")),
	}
	wallpapers := filepath.Join(root, "install", "slurp", "wallpapers")
	if err := os.MkdirAll(wallpapers, 0o755); err != nil {
		t.Fatal(err)
	}
	if report := collectWallpapers(in, wallpapers); len(report.Collected) != len(in.History) {
		t.Fatalf("collected %d wallpapers of %d: %+v", len(report.Collected), len(in.History), report.Skipped)
	}
	return drive
}

func runPartitionPolicy(t *testing.T, shell, drive, call string) (string, error) {
	t.Helper()
	script := filepath.Join(t.TempDir(), "run.ps1")
	policy, err := filepath.Abs("partition-policy.ps1")
	if err != nil {
		t.Fatal(err)
	}
	text := "param([string]$Policy, [string]$Root)\n$ErrorActionPreference = 'Stop'\n. $Policy\n" + call + "\n"
	if err := os.WriteFile(script, []byte(text), 0o600); err != nil {
		t.Fatal(err)
	}
	out, err := exec.Command(shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", script, policy, drive).CombinedOutput()
	return strings.TrimSpace(string(out)), err
}

// The audit accepts what a real install leaves, and still stops at anything
// else, in each directory where file names vary (#611).
func TestPartitionPolicyAcceptsARealInstallAndNothingElse(t *testing.T) {
	shell := policyShell(t)
	drive := installedDrive(t)
	const audit = "Assert-WootcPartitionContents -Root $Root\n'contents-verified'"
	if out, err := runPartitionPolicy(t, shell, drive, audit); err != nil || out != "contents-verified" {
		t.Fatalf("the audit refuses a real install: %v\n%s", err, out)
	}

	stamps, err := os.ReadDir(filepath.Join(drive, "wootc", "install", "repair"))
	if err != nil || len(stamps) != 1 {
		t.Fatalf("repair bundles: %v, %v", stamps, err)
	}
	repair := "wootc/install/repair/" + stamps[0].Name()
	digest := strings.Repeat("b2", 32)
	for _, foreign := range []string{
		"photo.jpg",
		"wootc/photo.jpg",
		"wootc/install/other.txt",
		"wootc/install/wifi/Home.xml",
		"wootc/install/mok-request/other.efivar",
		"wootc/install/repair/notes.txt",
		"wootc/install/repair/mine/report.json",
		repair + "/photo.jpg",
		repair + "/more/report.json",
		"wootc/install/slurp/wallpapers/beach.jpg",
		"wootc/install/slurp/wallpapers/beach-0123456789ab.docx",
		"wootc/install/slurp/wallpapers/more/beach-0123456789ab.jpg",
		"wootc/bundle/photo.jpg",
		"wootc/bundle/oci/blobs/sha256/photo.jpg",
		"wootc/bundle/oci/blobs/sha256/" + digest + ".jpg",
		"wootc/bundle/oci/blobs/sha256/" + digest + "0",
		"wootc/bundle/oci/blobs/sha256/more/" + digest,
		"wootc/bundle/oci/blobs/" + digest,
		"wootc/cache/photo.jpg",
	} {
		file := filepath.Join(drive, filepath.FromSlash(foreign))
		parent := filepath.Dir(file)
		_, statErr := os.Stat(parent)
		writePolicyFixture(t, drive, foreign)
		if out, err := runPartitionPolicy(t, shell, drive, audit); err == nil || !strings.Contains(out, "unattributed") {
			t.Errorf("the audit accepts %s: %v\n%s", foreign, err, out)
		}
		if err := os.Remove(file); err != nil {
			t.Fatal(err)
		}
		if os.IsNotExist(statErr) {
			if err := os.Remove(parent); err != nil {
				t.Fatal(err)
			}
		}
	}

	// A link with a product name is not followed and not accepted.
	outside := t.TempDir()
	for _, link := range []string{repair + "/link", "wootc/bundle/oci/blobs/sha256/" + digest, "wootc/install/repair/20260101T000000Z"} {
		file := filepath.Join(drive, filepath.FromSlash(link))
		if err := os.Symlink(outside, file); err != nil {
			t.Skipf("no links here: %v", err)
		}
		if out, err := runPartitionPolicy(t, shell, drive, audit); err == nil || !strings.Contains(out, "reparse point") {
			t.Errorf("the audit accepts the link %s: %v\n%s", link, err, out)
		}
		if err := os.Remove(file); err != nil {
			t.Fatal(err)
		}
	}
}

// The companion cleanup on C: goes through the same audit, so it must remove
// everything that the audit accepts, and nothing when the audit refuses.
func TestCompanionCleanupRemovesARealInstall(t *testing.T) {
	shell := policyShell(t)
	drive := installedDrive(t)
	const cleanup = "Remove-WootcInstallerFiles -Root $Root"
	foreign := filepath.Join(drive, "wootc", "bundle", "oci", "blobs", "sha256", "photo.jpg")
	if err := os.WriteFile(foreign, []byte("personal"), 0o600); err != nil {
		t.Fatal(err)
	}
	if out, err := runPartitionPolicy(t, shell, drive, cleanup); err == nil {
		t.Fatalf("the cleanup accepts a personal file:\n%s", out)
	}
	for _, kept := range []string{foreign, filepath.Join(drive, "wootc", "install", "journal.json")} {
		if _, err := os.Stat(kept); err != nil {
			t.Fatalf("a refused cleanup changed the drive: %v", err)
		}
	}
	if err := os.Remove(foreign); err != nil {
		t.Fatal(err)
	}
	beside := filepath.Join(drive, "photo.jpg")
	if err := os.WriteFile(beside, []byte("personal"), 0o600); err != nil {
		t.Fatal(err)
	}
	if out, err := runPartitionPolicy(t, shell, drive, cleanup); err != nil || out != "companion-cleanup-verified" {
		t.Fatalf("cleanup: %v\n%s", err, out)
	}
	if _, err := os.Stat(filepath.Join(drive, "wootc")); !os.IsNotExist(err) {
		t.Errorf("the installer directory is still there: %v", err)
	}
	if _, err := os.Stat(beside); err != nil {
		t.Errorf("the cleanup went outside the installer directory: %v", err)
	}
}
