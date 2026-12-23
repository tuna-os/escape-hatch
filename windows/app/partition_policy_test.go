package main

import (
	"go/ast"
	"go/parser"
	"go/token"
	"os"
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
	"wootc/cache/deployer-scratch.img":        "the deployer's download cache; the engine only measures it",
	"wootc/debian/shimx64.efi":                "a boot file read from beside the app",
	"wootc/debian/systemd-bootx64.efi.signed": "a boot file read from beside the app",
	"wootc/install/linux-graduation.json":     "an armed move of Linux to its own partitions",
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
