package main

import "testing"

func TestE2EFilesystemCmdline(t *testing.T) {
	tests := []struct {
		name       string
		drive      string
		filesystem string
		want       string
		wantErr    bool
	}{
		{name: "default has no override", want: ""},
		{name: "btrfs in drive mode", drive: "1", filesystem: "btrfs", want: " wootc.filesystem=btrfs"},
		{name: "ext4 in drive mode", drive: "1", filesystem: "ext4", want: " wootc.filesystem=ext4"},
		{name: "outside drive mode", filesystem: "btrfs", wantErr: true},
		{name: "unsupported filesystem", drive: "1", filesystem: "ntfs", wantErr: true},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			t.Setenv("WOOTC_E2E_DRIVE", tt.drive)
			t.Setenv("WOOTC_E2E_FILESYSTEM", tt.filesystem)
			got, err := e2eFilesystemCmdline()
			if (err != nil) != tt.wantErr {
				t.Fatalf("e2eFilesystemCmdline() error = %v, wantErr %v", err, tt.wantErr)
			}
			if got != tt.want {
				t.Fatalf("e2eFilesystemCmdline() = %q, want %q", got, tt.want)
			}
		})
	}
}
