//go:build windows

package main

import (
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"golang.org/x/sys/windows"
)

const conditionalRead = `(XA;;0x1200a9;;;BU;(WIN://SYSAPPID Contains "ESCAPEHATCH.ESCAPEHATCH_FJYGZ19JRDJSA"))`

// A conditional allow rule counts as if its condition were always true, and
// only for the installed Store package. Installer state never accepts one.
func TestConditionalPackageRules(t *testing.T) {
	const base = "O:SYD:P(A;;FA;;;SY)(A;;FA;;;BA)"
	for _, tc := range []struct {
		name, sddl string
		accept     bool
	}{
		{"read", base + conditionalRead, true},
		{"trusted write", base + `(XA;;FA;;;BA;(WIN://SYSAPPID Contains "ESCAPEHATCH.ESCAPEHATCH_FJYGZ19JRDJSA"))`, true},
		{"write", base + `(XA;;FW;;;BU;(WIN://SYSAPPID Contains "ESCAPEHATCH.ESCAPEHATCH_FJYGZ19JRDJSA"))`, false},
		{"delete", base + `(XA;;SD;;;BU;(WIN://SYSAPPID Contains "ESCAPEHATCH.ESCAPEHATCH_FJYGZ19JRDJSA"))`, false},
		{"inherited write", base + `(XA;OICIIO;FW;;;BU;(WIN://SYSAPPID Contains "ESCAPEHATCH.ESCAPEHATCH_FJYGZ19JRDJSA"))`, false},
		{"plain write", base + `(A;;FW;;;BU)`, false},
		{"conditional deny", base + `(XD;;FW;;;BU;(WIN://SYSAPPID Contains "ESCAPEHATCH.ESCAPEHATCH_FJYGZ19JRDJSA"))`, false},
		{"object rule", base + `(OA;;0x1200a9;00000000-0000-0000-0000-000000000001;;BU)`, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			sd, err := windows.SecurityDescriptorFromString(tc.sddl)
			if err != nil {
				t.Fatal(err)
			}
			if err := validateDescriptorRules(sd, false, false, true); (err == nil) != tc.accept {
				t.Fatalf("package accept=%v, error=%v", tc.accept, err)
			}
			if strings.Contains(tc.sddl, "(X") && validateStateDescriptor(sd, false) == nil {
				t.Fatal("installer state accepted a conditional rule")
			}
		})
	}
}

func TestNativePackageProtectedFilesAndManifest(t *testing.T) {
	// Fresh hosted-test folder only, never installation state or actual packages.
	parent, err := windows.KnownFolderPath(windows.FOLDERID_ProgramData, 0)
	if err != nil {
		t.Fatal(err)
	}
	var nonce [16]byte
	if _, err := rand.Read(nonce[:]); err != nil {
		t.Fatal(err)
	}
	root := filepath.Join(parent, "wootc-native-package-test-"+hex.EncodeToString(nonce[:]))
	if err := prepareTrustedStateTree(root); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		if err := os.RemoveAll(root); err != nil {
			t.Error(err)
		}
	})
	oldBuild := nativeBuildID
	nativeBuildID = strings.Repeat("a", 40)
	t.Cleanup(func() { nativeBuildID = oldBuild })
	manifest := nativePackageManifest{SchemaVersion: 1, ProtocolVersion: 1, BuildID: nativeBuildID, BrandID: brandID, Files: map[string]string{}}
	for _, relative := range []string{"wootc-engine.exe", "Wootc.Shell.exe", "Wootc.Shell.dll", "Wootc.Shell.pri", "Branding/brand.json"} {
		path := filepath.Join(root, filepath.FromSlash(relative))
		if err := os.MkdirAll(filepath.Dir(path), 0700); err != nil {
			t.Fatal(err)
		}
		data := []byte("public package fixture " + relative)
		if err := os.WriteFile(path, data, 0600); err != nil {
			t.Fatal(err)
		}
		digest := sha256.Sum256(data)
		manifest.Files[relative] = hex.EncodeToString(digest[:])
	}
	writeManifest := func() {
		t.Helper()
		data, err := json.Marshal(manifest)
		if err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(root, "native-package.json"), data, 0600); err != nil {
			t.Fatal(err)
		}
	}
	writeManifest()
	engine := filepath.Join(root, "wootc-engine.exe")
	if _, err := readNativePackage(engine); err != nil {
		t.Fatal(err)
	}
	t.Run("changed managed assembly", func(t *testing.T) {
		path := filepath.Join(root, "Wootc.Shell.dll")
		original, err := os.ReadFile(path)
		if err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, []byte("other build"), 0600); err != nil {
			t.Fatal(err)
		}
		defer os.WriteFile(path, original, 0600)
		if _, err := readNativePackage(engine); err == nil {
			t.Fatal("changed managed code accepted")
		}
	})
	t.Run("unrecorded dependency", func(t *testing.T) {
		path := filepath.Join(root, "foreign.dll")
		if err := os.WriteFile(path, []byte("foreign"), 0600); err != nil {
			t.Fatal(err)
		}
		defer os.Remove(path)
		if _, err := readNativePackage(engine); err == nil {
			t.Fatal("unrecorded dependency accepted")
		}
	})
	t.Run("package file of Windows outside WindowsApps", func(t *testing.T) {
		for _, relative := range storeOwnedFiles {
			path := filepath.Join(root, filepath.FromSlash(relative))
			if err := os.MkdirAll(filepath.Dir(path), 0700); err != nil {
				t.Fatal(err)
			}
			if err := os.WriteFile(path, []byte("store"), 0600); err != nil {
				t.Fatal(err)
			}
			_, err := readNativePackage(engine)
			if removeErr := os.Remove(path); removeErr != nil {
				t.Fatal(removeErr)
			}
			if err == nil {
				t.Fatalf("unrecorded %s accepted outside WindowsApps", relative)
			}
		}
		if _, err := readNativePackage(engine); err != nil {
			t.Fatal(err)
		}
	})
	t.Run("read-only conditional rule outside WindowsApps", func(t *testing.T) {
		path := filepath.Join(root, "Wootc.Shell.pri")
		applyTestDACL(t, path, "O:BAD:P(A;;FA;;;SY)(A;;FA;;;BA)"+conditionalRead)
		_, err := readNativePackage(engine)
		applyTestDACL(t, path, "O:BAD:P(A;;FA;;;SY)(A;;FA;;;BA)")
		if err == nil {
			t.Fatal("conditional rule accepted outside WindowsApps")
		}
		if _, err := readNativePackage(engine); err != nil {
			t.Fatal(err)
		}
	})
	for _, entry := range []string{"../outside", "C:/outside", "Branding\\brand.json", "Branding/../outside", "/outside"} {
		t.Run("invalid manifest "+entry, func(t *testing.T) {
			manifest.Files[entry] = strings.Repeat("b", 64)
			writeManifest()
			defer func() { delete(manifest.Files, entry); writeManifest() }()
			if _, err := readNativePackage(engine); err == nil {
				t.Fatal("unsafe artifact path accepted")
			}
		})
	}
	t.Run("wrong build", func(t *testing.T) {
		manifest.BuildID = strings.Repeat("b", 40)
		writeManifest()
		defer func() { manifest.BuildID = nativeBuildID; writeManifest() }()
		if _, err := readNativePackage(engine); err == nil {
			t.Fatal("other build manifest accepted")
		}
	})
	t.Run("writable assembly", func(t *testing.T) {
		applyTestDACL(t, filepath.Join(root, "Wootc.Shell.dll"), "O:BAD:P(A;;FA;;;BA)(A;;FW;;;BU)")
		if _, err := readNativePackage(engine); err == nil {
			t.Fatal("user-writable managed assembly accepted")
		}
	})
}
