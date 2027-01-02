package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"testing"
	"time"
)

func discoverRoots(t *testing.T, withFile ...bool) func() ([]string, error) {
	t.Helper()
	var roots []string
	for _, has := range withFile {
		root := t.TempDir()
		if has {
			if err := os.MkdirAll(filepath.Join(root, "tunaos"), 0o755); err != nil {
				t.Fatal(err)
			}
			if err := os.WriteFile(filepath.Join(root, "tunaos", "bootstrap.json"), []byte(bootstrapTry), 0o600); err != nil {
				t.Fatal(err)
			}
		}
		roots = append(roots, root)
	}
	return func() ([]string, error) { return roots, nil }
}

func TestDiscoverBootstrapConfig(t *testing.T) {
	for name, tc := range map[string]struct {
		roots  []bool
		reason string
	}{
		"none":     {nil, reasonConfigNotFound},
		"empty":    {[]bool{false, false}, reasonConfigNotFound},
		"one":      {[]bool{false, true}, ""},
		"multiple": {[]bool{true, true}, reasonConfigMultipleFound},
	} {
		t.Run(name, func(t *testing.T) {
			path, reason, err := discoverBootstrapConfig(discoverRoots(t, tc.roots...))
			if reason != tc.reason || (err != nil) != (tc.reason != "") || (path != "") != (tc.reason == "") {
				t.Fatalf("path %q reason %q err %v", path, reason, err)
			}
		})
	}
	if _, reason, _ := discoverBootstrapConfig(nil); reason != reasonConfigNotFound {
		t.Errorf("nil roots: %q", reason)
	}
}

func TestDiscoverBootstrapConfigRefusesUnsafeEntries(t *testing.T) {
	root := t.TempDir()
	dir := filepath.Join(root, "tunaos")
	roots := func() ([]string, error) { return []string{root}, nil }
	if err := os.WriteFile(dir, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	if _, reason, _ := discoverBootstrapConfig(roots); reason != reasonConfigUnreadable {
		t.Errorf("tunaos as a file: %q", reason)
	}
	os.Remove(dir)
	if err := os.Mkdir(dir, 0o755); err != nil {
		t.Fatal(err)
	}
	file := filepath.Join(dir, "bootstrap.json")
	target := filepath.Join(t.TempDir(), "real.json")
	if err := os.WriteFile(target, []byte(bootstrapTry), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(target, file); err == nil {
		if _, reason, _ := discoverBootstrapConfig(roots); reason != reasonConfigUnreadable {
			t.Errorf("symlink: %q", reason)
		}
		os.Remove(file)
	}
	if err := os.Mkdir(file, 0o755); err != nil {
		t.Fatal(err)
	}
	if _, reason, _ := discoverBootstrapConfig(roots); reason != reasonConfigUnreadable {
		t.Errorf("directory: %q", reason)
	}
}

func TestAssessDiscover(t *testing.T) {
	d := bootstrapDeps(ManagedPolicy{})
	d.removableRoots = discoverRoots(t, false, true)
	var stdout, stderr bytes.Buffer
	if code := runAssess([]string{"--discover", "--json"}, d, &stdout, &stderr); code != exitManagedOK {
		t.Fatalf("code %d: %s %s", code, stdout.String(), stderr.String())
	}
	var r AssessReport
	if err := json.Unmarshal(stdout.Bytes(), &r); err != nil || r.Plan == nil || r.Plan.Username != "alice" {
		t.Fatalf("%v: %+v", err, r)
	}

	for name, tc := range map[string]struct {
		roots []bool
		want  string
	}{
		"none":     {[]bool{false}, reasonConfigNotFound},
		"multiple": {[]bool{true, true}, reasonConfigMultipleFound},
	} {
		d.removableRoots = discoverRoots(t, tc.roots...)
		stdout.Reset()
		if code := runAssess([]string{"--discover", "--json"}, d, &stdout, &stderr); code != exitManagedFailed {
			t.Errorf("%s: code %d", name, code)
		}
		var r AssessReport
		if err := json.Unmarshal(stdout.Bytes(), &r); err != nil {
			t.Fatal(err)
		}
		if r.State != "blocked" || len(r.Reasons) != 1 || r.Reasons[0].Code != tc.want || r.Plan != nil {
			t.Errorf("%s: %+v", name, r)
		}
	}
}

func TestAssessDiscoverRefusesConflictsBeforeScanning(t *testing.T) {
	d := bootstrapDeps(ManagedPolicy{})
	d.removableRoots = func() ([]string, error) { t.Fatal("drives scanned"); return nil, nil }
	for _, args := range [][]string{{"--discover", "--config", "x.json"}, {"--discover", "--image", "dakota"}} {
		if code := runAssess(args, d, io.Discard, io.Discard); code != 2 {
			t.Errorf("%v: code %d", args, code)
		}
	}
}

func TestInstallDiscover(t *testing.T) {
	var rec installConfigRun
	d := configInstallDeps(ManagedPolicy{}, "yes\nsecret\n", &rec)
	d.removableRoots = discoverRoots(t, true)
	var stdout, stderr bytes.Buffer
	code := runInstallConfig(d, installConfigOptions{discover: true, noReboot: true, json: true}, &stdout, &stderr)
	if code != exitManagedOK || len(rec.runs) != 1 || rec.runs[0].Username != "alice" {
		t.Fatalf("code %d runs %+v: %s", code, rec.runs, stderr.String())
	}

	rec = installConfigRun{}
	d = configInstallDeps(ManagedPolicy{}, "yes\nsecret\n", &rec)
	d.removableRoots = discoverRoots(t, true, true)
	stdout.Reset()
	code = runInstallConfig(d, installConfigOptions{discover: true, noReboot: true, json: true}, &stdout, &stderr)
	var r ManagedInstallResult
	if err := json.Unmarshal(stdout.Bytes(), &r); err != nil {
		t.Fatal(err)
	}
	if code != exitManagedFailed || r.State != "failed" || r.ReasonCode != reasonConfigMultipleFound || r.NextAction == "" || len(rec.runs) != 0 {
		t.Fatalf("code %d %+v runs %d", code, r, len(rec.runs))
	}
}

func TestInstallDiscoverRefusesConflictsBeforeScanning(t *testing.T) {
	saved := headlessManagedDeps
	t.Cleanup(func() { headlessManagedDeps = saved })
	headlessManagedDeps = func() managedDeps { t.Fatal("deps used before the flags were checked"); return managedDeps{} }
	for _, args := range [][]string{
		{"--discover", "--config", "x.json"},
		{"--discover", "--password", "x"},
		{"--discover", "--managed"},
		{"--discover", "stray"},
	} {
		if code := headlessInstall(args); code != 2 {
			t.Errorf("%v: code %d, want 2", args, code)
		}
	}
}

// A removable drive with no disk in it must not stop the search of the next one.
func TestDiscoverBootstrapConfigSkipsDrivesWithNoMedia(t *testing.T) {
	noMedia := errors.New("the device is not ready")
	withFile := discoverRoots(t, true)
	full, _ := withFile()
	empty := t.TempDir()
	emptyDrive := filepath.Join(empty, "tunaos")
	gone := t.TempDir()
	goneFile := filepath.Join(gone, "tunaos", "bootstrap.json")
	if err := os.MkdirAll(filepath.Dir(goneFile), 0o755); err != nil {
		t.Fatal(err)
	}
	realLstat, realNoMedia := discoverLstat, discoverNoMedia
	t.Cleanup(func() { discoverLstat, discoverNoMedia = realLstat, realNoMedia })
	discoverNoMedia = func(err error) bool { return errors.Is(err, noMedia) }
	discoverLstat = func(path string) (fs.FileInfo, error) {
		if path == emptyDrive || path == goneFile {
			return nil, &fs.PathError{Op: "lstat", Path: path, Err: noMedia}
		}
		return realLstat(path)
	}
	// The no-media drive comes first, and one drive loses its media between the two checks.
	for name, roots := range map[string][]string{
		"no media at tunaos":       {empty, full[0]},
		"media gone at bootstrap":  {gone, full[0]},
		"all drives without media": {empty, gone},
	} {
		path, reason, err := discoverBootstrapConfig(func() ([]string, error) { return roots, nil })
		if name == "all drives without media" {
			if reason != reasonConfigNotFound || err == nil {
				t.Errorf("%s: %q %v", name, reason, err)
			}
			continue
		}
		if reason != "" || err != nil || path != filepath.Join(full[0], "tunaos", "bootstrap.json") {
			t.Errorf("%s: path %q reason %q err %v", name, path, reason, err)
		}
	}
	// Any other error still refuses, so a drive that cannot be read is not skipped.
	discoverLstat = func(path string) (fs.FileInfo, error) {
		return nil, &fs.PathError{Op: "lstat", Path: path, Err: errors.New("access denied")}
	}
	if _, reason, _ := discoverBootstrapConfig(func() ([]string, error) { return []string{empty}, nil }); reason != reasonConfigUnreadable {
		t.Errorf("other error: %q", reason)
	}
}

type fakeInfo struct {
	name string
	mode fs.FileMode
}

func (f fakeInfo) Name() string       { return f.name }
func (f fakeInfo) Size() int64        { return 0 }
func (f fakeInfo) Mode() fs.FileMode  { return f.mode }
func (f fakeInfo) ModTime() time.Time { return time.Time{} }
func (f fakeInfo) IsDir() bool        { return f.mode.IsDir() }
func (f fakeInfo) Sys() any           { return nil }

func TestDiscoverBootstrapConfigRefusesLinkedStickFolder(t *testing.T) {
	root := t.TempDir()
	dir := filepath.Join(root, "tunaos")
	roots := func() ([]string, error) { return []string{root}, nil }
	realLstat := discoverLstat
	t.Cleanup(func() { discoverLstat = realLstat })
	// A junction shows as a directory with the irregular bit set.
	discoverLstat = func(path string) (fs.FileInfo, error) {
		if path == dir {
			return fakeInfo{"tunaos", fs.ModeDir | fs.ModeIrregular}, nil
		}
		return realLstat(path)
	}
	if path, reason, err := discoverBootstrapConfig(roots); reason != reasonConfigUnreadable || err == nil || path != "" {
		t.Errorf("junction: path %q reason %q err %v", path, reason, err)
	}
	discoverLstat = realLstat

	target := t.TempDir()
	if err := os.WriteFile(filepath.Join(target, "bootstrap.json"), []byte(bootstrapTry), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(target, dir); err != nil {
		t.Skipf("no symlink: %v", err)
	}
	if path, reason, err := discoverBootstrapConfig(roots); reason != reasonConfigUnreadable || err == nil || path != "" {
		t.Errorf("symlink: path %q reason %q err %v", path, reason, err)
	}
}
