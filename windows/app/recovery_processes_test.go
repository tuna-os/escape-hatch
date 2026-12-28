package main

import (
	"slices"
	"testing"
)

func TestOnlyRecoveryTasksOfThisInstallAreLeftover(t *testing.T) {
	const engine = `C:\wootc\install\wootc.exe`
	const self = 100
	cases := []struct {
		name string
		proc engineProcess
		want bool
	}{
		{"startup task", engineProcess{1, engine, engine + " recover --startup"}, true},
		{"logon task, quoted", engineProcess{2, engine, `"` + engine + `"  recover --prompt `}, true},
		{"quoted path with a space", engineProcess{3, engine, `"C:\a b\wootc.exe" recover --prompt`}, true},
		{"other case, second drive", engineProcess{4, `d:\WOOTC\install\Wootc.exe`, "wootc.exe recover --prompt"}, true},
		{"this process", engineProcess{self, engine, engine + " recover --prompt"}, false},
		{"same file name elsewhere", engineProcess{5, `C:\Users\a\wootc.exe`, engine + " recover --prompt"}, false},
		{"unknown path", engineProcess{6, "", engine + " recover --prompt"}, false},
		{"unknown command line", engineProcess{7, engine, ""}, false},
		{"uninstaller", engineProcess{8, engine, engine + " uninstall"}, false},
		{"removal from recovery", engineProcess{9, engine, engine + " recover --remove"}, false},
		{"more arguments", engineProcess{10, engine, engine + " recover --prompt --remove"}, false},
		{"arguments only at the end", engineProcess{11, engine, engine + " serve recover --prompt"}, false},
		{"no arguments", engineProcess{12, engine, engine}, false},
		{"unclosed quote", engineProcess{13, engine, `"` + engine + " recover --prompt"}, false},
	}
	for _, c := range cases {
		got := leftoverRecoveryProcesses([]engineProcess{c.proc}, []string{engine, `D:\wootc\install\wootc.exe`}, self)
		if slices.Contains(got, c.proc) != c.want {
			t.Errorf("%s: selected %v, want %t", c.name, got, c.want)
		}
	}
}

func TestEngineProcessListParsing(t *testing.T) {
	got, err := parseEngineProcesses("\r\n" + `{"pid":7,"path":"C:\\wootc\\install\\wootc.exe","commandLine":"wootc.exe recover --prompt"}` + "\r\n" +
		`{"pid":8,"path":"","commandLine":""}` + "\r\n")
	want := []engineProcess{{7, `C:\wootc\install\wootc.exe`, "wootc.exe recover --prompt"}, {8, "", ""}}
	if err != nil || !slices.Equal(got, want) {
		t.Fatalf("got %+v, %v", got, err)
	}
	if got, err := parseEngineProcesses(""); err != nil || len(got) != 0 {
		t.Fatalf("no processes: %+v, %v", got, err)
	}
	if _, err := parseEngineProcesses("Get-CimInstance : failed"); err == nil {
		t.Fatal("unreadable output counts as no processes")
	}
}
