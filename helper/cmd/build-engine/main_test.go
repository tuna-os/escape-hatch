package main

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

// tackleboxFixture is a stand-in for tacklebox: write_medium.go needs only
// main.go, and another command of the same package does not compile for
// Windows, as tacklebox's treediff does not.
func tackleboxFixture(t *testing.T) string {
	t.Helper()
	dir := t.TempDir()
	for name, body := range map[string]string{
		"go.mod":                        "module example.test/tacklebox\n\ngo 1.21\n",
		"cmd/tacklebox/main.go":         "package main\n\nvar commands []string\n\nfunc main() { println(len(commands)) }\n",
		"cmd/tacklebox/write_medium.go": "package main\n\nfunc init() { commands = append(commands, \"write-medium\") }\n",
		"cmd/tacklebox/treediff.go":     "package main\n\nimport \"syscall\"\n\nvar _ = syscall.Mknod\n",
	} {
		p := filepath.Join(dir, filepath.FromSlash(name))
		if err := os.MkdirAll(filepath.Dir(p), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(p, []byte(body), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	return dir
}

func TestWriteMediumBuildsForWindows(t *testing.T) {
	out := filepath.Join(t.TempDir(), "write-medium.exe")
	if err := run(out, writeMediumPkg, tackleboxFixture(t), false, "windows", "amd64"); err != nil {
		t.Fatal(err)
	}
	b, err := os.ReadFile(out)
	if err != nil {
		t.Fatal(err)
	}
	if !strings.HasPrefix(string(b), "MZ") {
		t.Fatal("the output is not a Windows executable")
	}
}

func TestPinnedRevision(t *testing.T) {
	for version, want := range map[string]string{
		"v0.2.1-0.20261205072050-6c77538bc970":      "6c77538bc970",
		"v0.0.0-20261205072050-6c77538bc970":        "6c77538bc970",
		"v0.2.1-rc.1.0.20261205072050-6c77538bc970": "6c77538bc970",
		"v0.2.1":      "v0.2.1",
		"v0.2.1-rc.1": "v0.2.1-rc.1",
	} {
		if got := pinnedRevision(version); got != want {
			t.Errorf("pinnedRevision(%q) = %q, want %q", version, got, want)
		}
	}
}

func TestCheckoutTakesThePinnedRevision(t *testing.T) {
	repo := tackleboxFixture(t)
	git := func(args ...string) string {
		t.Helper()
		cmd := exec.Command("git", append([]string{"-C", repo, "-c", "user.name=t", "-c", "user.email=t@example.test",
			"-c", "commit.gpgsign=false"}, args...)...)
		b, err := cmd.CombinedOutput()
		if err != nil {
			t.Fatalf("git %v: %v: %s", args, err, b)
		}
		return strings.TrimSpace(string(b))
	}
	git("init", "--quiet")
	git("add", ".")
	git("commit", "--quiet", "-m", "pinned")
	pin := git("rev-parse", "HEAD")
	git("commit", "--quiet", "--allow-empty", "-m", "newer")

	dst := filepath.Join(t.TempDir(), "tacklebox")
	if err := checkout(repo, pin[:12], dst); err != nil {
		t.Fatal(err)
	}
	b, err := exec.Command("git", "-C", dst, "rev-parse", "HEAD").Output()
	if err != nil {
		t.Fatal(err)
	}
	if got := strings.TrimSpace(string(b)); got != pin {
		t.Errorf("checked out %s, want the pin %s", got, pin)
	}
	if err := checkout(repo, "0123456789ab", filepath.Join(t.TempDir(), "tacklebox")); err == nil {
		t.Error("a revision that does not exist was accepted")
	}
}
