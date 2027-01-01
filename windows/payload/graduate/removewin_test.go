//go:build linux

package main

import (
	"bytes"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"hash/crc32"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"
)

// A native system after stage 3, on files: the Windows disk vda with ESP,
// MSR, C:, the room's /boot and root, and WinRE; mountinfo with the root on
// vda5, the Windows volume and one bridged folder; the records on the
// Windows volume; a fake ESP.

const (
	rwDisk     = "11111111-2222-3333-4444-555555555555"
	rwC        = "aaaaaaaa-0000-0000-0000-000000000001"
	rwBoot     = "bbbbbbbb-0000-0000-0000-000000000002"
	rwRoot     = "cccccccc-0000-0000-0000-000000000003"
	rwESPGUID  = "eeeeeeee-0000-0000-0000-000000000001"
	rwMSRGUID  = "eeeeeeee-0000-0000-0000-000000000002"
	rwWinREGUI = "eeeeeeee-0000-0000-0000-000000000006"
)

type rwFixture struct {
	t     *testing.T
	root  string
	r     *removeWindows
	sys   *fakeRW
	parts []part
	now   time.Time
	ms    []string
}

func (fx *rwFixture) path(p string) string { return filepath.Join(fx.root, p) }

func (fx *rwFixture) writeDisk() {
	writeGPTSlots(fx.t, fx.path("dev/vda"), rwDisk, fx.parts, 300000)
	// sysfs mirrors the GPT: vdaN for entry N.
	os.RemoveAll(fx.path("sys"))
	os.MkdirAll(fx.path("sys/class/block"), 0o755)
	real := fx.path("sys/devices/vda")
	os.MkdirAll(filepath.Join(real, "queue"), 0o755)
	os.WriteFile(filepath.Join(real, "queue/logical_block_size"), []byte("512"), 0o644)
	os.Symlink(real, fx.path("sys/class/block/vda"))
	for i, p := range fx.parts {
		if p.typ == "" {
			continue
		}
		n := strconv.Itoa(i + 1)
		dir := filepath.Join(real, "vda"+n)
		os.MkdirAll(dir, 0o755)
		os.WriteFile(filepath.Join(dir, "partition"), []byte(n), 0o644)
		os.WriteFile(filepath.Join(dir, "dev"), []byte("8:"+n), 0o644)
		os.Symlink(dir, fx.path("sys/class/block/vda"+n))
	}
}

func (fx *rwFixture) mountinfo(lines ...string) {
	fx.ms = append([]string(nil), lines...)
	var b strings.Builder
	for i, l := range lines {
		f := strings.Fields(l) // majmin point fstype source
		fmt.Fprintf(&b, "%d 1 %s / %s rw - %s %s rw\n", 20+i, f[0], f[1], f[2], f[3])
	}
	writeFile(fx.t, fx.path("proc/self/mountinfo"), []byte(b.String()))
}

const (
	mRoot   = "8:5 /sysroot xfs /dev/vda5"
	mHost   = "8:3 /run/initramfs/wootc-host ntfs3 /dev/vda3"
	mBridge = "8:3 /var/home/alice/Documents ntfs3 /dev/vda3"
)

// rwBridgeUnits are the units that deploy.sh enables and that cannot start
// without the Windows drive, with the target that wants each one.
var rwBridgeUnits = map[string]string{
	"wootc-games-overlay.service":      "multi-user.target",
	"wootc-firstboot-evidence.service": "multi-user.target",
	"wootc-passthrough.service":        "multi-user.target",
	"wootc-host-bind.service":          "local-fs.target",
}

func newRWFixture(t *testing.T) *rwFixture {
	fx := &rwFixture{t: t, root: t.TempDir(), now: time.Date(2026, 12, 6, 12, 0, 0, 0, time.UTC)}
	fx.parts = []part{
		{typeESP, rwESPGUID, 2048, 2048},
		{typeMSR, rwMSRGUID, 4096, 2048},
		{typeBasicData, rwC, 6144, 100000},
		{linuxPartitionType, rwBoot, 106144, 4096},
		{linuxPartitionType, rwRoot, 110240, 150000},
		{typeWinRE, rwWinREGUI, 260240, 20000},
	}
	fx.writeDisk()
	fx.mountinfo(mRoot, mHost, mBridge)
	writeFile(t, fx.path("proc/cmdline"), []byte("BOOT_IMAGE=/EFI/wootc/native-vmlinuz root=UUID=x rw wootc.host_uuid=1234\n"))
	writeFile(t, fx.path("proc/sys/kernel/random/boot_id"), []byte("boot-1\n"))
	room, _ := json.Marshal(map[string]any{"schemaVersion": 1, "diskGuid": rwDisk, "sourceCPartitionGuid": rwC,
		"bootPartitionGuid": rwBoot, "bootSizeBytes": 4096 * 512, "rootPartitionGuid": rwRoot, "rootSizeBytes": 150000 * 512,
		"partitionType": linuxPartitionType})
	writeFile(t, fx.path(rwHostInstall+"/linux-room.json"), room)
	rec, _ := json.Marshal(graduationRecord{SchemaVersion: 1, State: stateGraduated, BootPartitionGUID: rwBoot, RootPartitionGUID: rwRoot,
		Filesystem: "xfs", SourceRootUUID: "0f0f0f0f-2222-4222-8222-222222222222", NativeRootUUID: "0f0f0f0f-9999-4999-8999-999999999999"})
	writeFile(t, fx.path(rwHostInstall+"/linux-graduation.json"), rec)
	os.MkdirAll(fx.path("var/home/alice"), 0o755)
	writeFile(t, fx.path("esp/EFI/Microsoft/Boot/bootmgfw.efi"), []byte("windows boot manager"))
	writeFile(t, fx.path("esp/EFI/Boot/bootx64.efi"), []byte("windows boot manager"))
	writeFile(t, fx.path("esp/EFI/almalinux/shimx64.efi"), []byte("shim"))
	writeFile(t, fx.path("esp/EFI/almalinux/grubx64.efi"), []byte("grub"))
	writeFile(t, fx.path("esp/EFI/almalinux/grub.cfg"), []byte("# wootc Phase 2\n"))
	writeFile(t, fx.path("esp/EFI/wootc/phase2-vmlinuz"), []byte("k"))
	writeFile(t, fx.path("esp/EFI/wootc/native-vmlinuz"), []byte("k"))
	// The deployer installs the bridge units as files in /etc (deploy.sh).
	for unit, target := range rwBridgeUnits {
		writeFile(t, fx.path("etc/systemd/system/"+unit), []byte("[Unit]\n"))
		os.MkdirAll(fx.path("etc/systemd/system/"+target+".wants"), 0o755)
		os.Symlink("../"+unit, fx.path("etc/systemd/system/"+target+".wants/"+unit))
	}
	t.Setenv("WOOTC_ESP_DIR", "/esp")
	fx.sys = &fakeRW{fx: fx}
	fx.r = &removeWindows{Root: fx.root, Sys: fx.sys, Now: func() time.Time { return fx.now }, Out: &bytes.Buffer{}}
	return fx
}

func (fx *rwFixture) boots(n int, first time.Time) {
	var b []nativeBoot
	for i := 0; i < n; i++ {
		b = append(b, nativeBoot{BootID: fmt.Sprint("b", i), At: first.Add(time.Duration(i) * time.Hour).Format(time.RFC3339)})
	}
	data, _ := json.Marshal(b)
	writeFile(fx.t, fx.path(rwBootsFile), data)
}

// fakeRW plays the system tools on the fixture.
type fakeRW struct {
	fx       *rwFixture
	calls    []string
	failConv bool
	busyConv bool
	convOut  string // when set: wootc-convert-dir fails with this output
	varUUID  string
	docsOut  string // when set: wootc-copy-windows-documents fails with this output
}

func (f *fakeRW) Run(name string, args ...string) (string, error) {
	return f.RunInput("", name, args...)
}

func (f *fakeRW) RunInput(input, name string, args ...string) (string, error) {
	call := strings.TrimSpace(name + " " + strings.Join(args, " "))
	f.calls = append(f.calls, call)
	fx := f.fx
	switch name {
	case "wootc-copy-windows-documents":
		if f.docsOut != "" {
			return f.docsOut, errors.New("wootc-copy-windows-documents: exit status 1")
		}
		return "[wootc-files-copy] every Windows document already has an identical copy in Linux\n", nil
	case "wootc-convert-dir":
		if f.failConv {
			return "", errors.New("rsync failed")
		}
		if f.convOut != "" {
			return f.convOut, errors.New("wootc-convert-dir: exit status 23")
		}
		if f.busyConv {
			return "PROGRESS 100\n[wootc-convert-dir] BUSY: Music is open in rhythmbox. Close these apps and try again.\n",
				errors.New("wootc-convert-dir: exit status 75")
		}
		var keep []string
		for _, l := range fx.ms {
			if !strings.Contains(l, " /var/home/"+args[0]+"/"+args[1]+" ") {
				keep = append(keep, l)
			}
		}
		fx.mountinfo(keep...)
	case "efibootmgr":
		if len(args) > 0 && args[0] == "-v" {
			return "BootCurrent: 0003\nBootOrder: 0001,0003\n" +
				"Boot0001* Windows Boot Manager\tHD(1,GPT,...)/File(\\EFI\\Microsoft\\Boot\\bootmgfw.efi)\n" +
				"Boot0003* wootc\tHD(1,GPT,...)/File(\\EFI\\fedora\\shimx64.efi)\n", nil
		}
	case "sfdisk":
		if contains(args, "--delete") {
			for _, a := range args[4:] {
				n, _ := strconv.Atoi(a)
				fx.parts[n-1] = part{}
			}
			fx.writeDiskKeepingSlots()
		}
		if contains(args, "--append") {
			var start, size uint64
			fmt.Sscanf(input, "start=%d, size=%d", &start, &size)
			fx.parts = append(fx.parts, part{linuxPartitionType, "dddddddd-0000-0000-0000-000000000007", start, size})
			fx.writeDiskKeepingSlots()
		}
		if contains(args, "-N") {
			fx.parts[4].size = 280240 - fx.parts[4].first
			fx.writeDiskKeepingSlots()
		}
	case "mkfs.xfs":
		for _, a := range args {
			if v, ok := strings.CutPrefix(a, "uuid="); ok {
				f.varUUID = v
			}
		}
	case "blkid":
		return f.varUUID + "\n", nil
	case "systemctl":
		// Like systemd: mask refuses to replace a unit file in /etc.
		if len(args) == 2 && args[0] == "mask" {
			unit := fx.path("etc/systemd/system/" + args[1])
			if fi, err := os.Lstat(unit); err == nil && fi.Mode().IsRegular() {
				return "", fmt.Errorf("Failed to mask unit: File '/etc/systemd/system/%s' already exists", args[1])
			}
			os.MkdirAll(filepath.Dir(unit), 0o755)
			os.Remove(unit)
			if err := os.Symlink("/dev/null", unit); err != nil {
				return "", err
			}
		}
	}
	return "", nil
}

// writeDiskKeepingSlots rewrites the GPT with empty slots for deleted
// entries, so the other partitions keep their numbers.
func (fx *rwFixture) writeDiskKeepingSlots() { fx.writeDisk() }

// writeGPTSlots is writeGPT with an empty slot for each part{}.
func writeGPTSlots(t *testing.T, path, disk string, parts []part, sectors uint64) {
	t.Helper()
	os.MkdirAll(filepath.Dir(path), 0o755)
	f, err := os.Create(path)
	if err != nil {
		t.Fatal(err)
	}
	defer f.Close()
	f.Truncate(int64(sectors * 512))
	entries := make([]byte, 128*128)
	for i, p := range parts {
		if p.typ == "" {
			continue
		}
		e := entries[i*128:]
		copy(e[0:], guidBytes(t, p.typ))
		copy(e[16:], guidBytes(t, p.guid))
		binary.LittleEndian.PutUint64(e[32:], p.first)
		binary.LittleEndian.PutUint64(e[40:], p.first+p.size-1)
	}
	h := make([]byte, 92)
	copy(h, "EFI PART")
	binary.LittleEndian.PutUint32(h[8:], 0x00010000)
	binary.LittleEndian.PutUint32(h[12:], 92)
	binary.LittleEndian.PutUint64(h[24:], 1)
	copy(h[56:], guidBytes(t, disk))
	binary.LittleEndian.PutUint64(h[72:], 2)
	binary.LittleEndian.PutUint32(h[80:], 128)
	binary.LittleEndian.PutUint32(h[84:], 128)
	binary.LittleEndian.PutUint32(h[88:], crc32.ChecksumIEEE(entries))
	binary.LittleEndian.PutUint32(h[16:], crc32.ChecksumIEEE(h))
	f.WriteAt(h, 512)
	f.WriteAt(entries, 1024)
}

func (fx *rwFixture) state() *rwState {
	s, err := fx.r.loadState()
	if err != nil {
		fx.t.Fatal(err)
	}
	return s
}

func TestRemoveWindowsIsOfferedOnlyAfterThreeBootsAndADay(t *testing.T) {
	fx := newRWFixture(t)
	st, err := fx.r.status()
	if err != nil || st.Offered {
		t.Fatalf("offered with no native boots: %+v %v", st, err)
	}
	fx.boots(3, fx.now.Add(-2*time.Hour))
	if st, _ = fx.r.status(); st.Offered {
		t.Fatal("offered before a day passed")
	}
	fx.boots(3, fx.now.Add(-25*time.Hour))
	if st, _ = fx.r.status(); !st.Offered || len(st.Windows) != 2 || len(st.WinRE) != 1 || len(st.Bridged) != 1 {
		t.Fatalf("not offered after 3 boots and a day: %+v", st)
	}
	// E2E drive mode skips the wait.
	fx.boots(0, fx.now)
	fx.r.Drive = true
	if st, _ = fx.r.status(); !st.Offered {
		t.Fatalf("drive mode still waits: %+v", st.Reasons)
	}
	// On battery, or with less than 2 GiB free on the root, it is not offered.
	writeFile(t, fx.path("sys/class/power_supply/BAT0/type"), []byte("Battery\n"))
	writeFile(t, fx.path("sys/class/power_supply/AC/type"), []byte("Mains\n"))
	writeFile(t, fx.path("sys/class/power_supply/AC/online"), []byte("0\n"))
	if st, _ = fx.r.status(); st.Offered {
		t.Fatal("offered on battery")
	}
	writeFile(t, fx.path("sys/class/power_supply/AC/online"), []byte("1\n"))
	if st, _ = fx.r.status(); !st.Offered {
		t.Fatalf("not offered on mains: %+v", st.Reasons)
	}
	fx.r.Free = func(string) (uint64, error) { return 1 << 30, nil }
	if st, _ = fx.r.status(); st.Offered {
		t.Fatal("offered with 1 GiB free")
	}
	fx.r.Free = nil
	// A Phase 2 boot (root.disk) is never offered.
	writeFile(t, fx.path("proc/cmdline"), []byte("root=UUID=x loop=/wootc/disks/root.disk\n"))
	if st, _ = fx.r.status(); st.Offered {
		t.Fatal("offered on a Phase 2 boot")
	}
}

func TestNoteBootCountsNativeBootsOnce(t *testing.T) {
	fx := newRWFixture(t)
	for i := 0; i < 2; i++ {
		if err := fx.r.noteBoot(); err != nil {
			t.Fatal(err)
		}
	}
	if n := len(fx.r.boots()); n != 1 {
		t.Fatalf("%d boots recorded for one boot", n)
	}
	writeFile(t, fx.path("proc/sys/kernel/random/boot_id"), []byte("boot-2\n"))
	writeFile(t, fx.path("proc/cmdline"), []byte("root=UUID=x loop=/wootc/disks/root.disk\n"))
	fx.r.noteBoot()
	if n := len(fx.r.boots()); n != 1 {
		t.Fatal("a Phase 2 boot was counted")
	}
}

func TestRemoveWindowsWalksEveryStepToDone(t *testing.T) {
	fx := newRWFixture(t)
	fx.r.Drive = true
	writeFile(t, fx.path(rwGoBackEntry), []byte("[Desktop Entry]\n"))
	if err := fx.r.run(false); err == nil {
		t.Fatal("started without confirmation")
	}
	// 1. Confirm, copy the bridged folder, detach, Linux first: restart.
	if err := fx.r.run(true); !errors.Is(err, errRebootRequired) {
		t.Fatalf("first run: %v", err)
	}
	s := fx.state()
	if s.Stage != "detach-armed" || len(s.Converted) != 1 || s.Converted[0] != "alice/Documents" {
		t.Fatalf("state %+v", s)
	}
	calls := strings.Join(fx.sys.calls, "\n")
	for _, want := range []string{"wootc-convert-dir alice Documents", "systemctl mask wootc-host-bind.service", "wootc-esp-sync", "efibootmgr -o 0003,0001"} {
		if !strings.Contains(calls, want) {
			t.Fatalf("missing %q in\n%s", want, calls)
		}
	}
	if strings.Contains(calls, "sfdisk") {
		t.Fatal("partitions changed before the detached boot")
	}
	if _, err := os.Stat(fx.path(rwRecordCopy)); err != nil {
		t.Fatal("the records were not kept on the Linux root")
	}
	if _, err := os.Stat(fx.path(rwGoBackEntry)); err != nil {
		t.Fatal("Go Back to Windows went while Windows is still there")
	}
	// A boot that still mounts Windows does not pass.
	if err := fx.r.run(false); err == nil || errors.Is(err, errRebootRequired) {
		t.Fatalf("a boot with the Windows drive passed: %v", err)
	}
	// 2. The detached boot: commit, /var partition, restart.
	writeFile(t, fx.path("proc/cmdline"), []byte("root=UUID=x rw\n"))
	fx.mountinfo(mRoot)
	fx.sys.calls = nil
	if err := fx.r.run(false); !errors.Is(err, errRebootRequired) {
		t.Fatalf("second run: %v", err)
	}
	s = fx.state()
	if s.Stage != "var-armed" || s.VarPartUUID == "" || s.VarFSUUID == "" || s.VarFS != "xfs" {
		t.Fatalf("state %+v", s)
	}
	if _, err := os.Stat(fx.path(rwGoBackEntry)); !os.IsNotExist(err) {
		t.Fatal("Go Back to Windows is still offered with Windows deleted")
	}
	calls = strings.Join(fx.sys.calls, "\n")
	if !strings.Contains(calls, "sfdisk --no-reread --no-tell-kernel --delete /dev/vda 2 3") {
		t.Fatalf("C: and the MSR were not deleted in one write:\n%s", calls)
	}
	if strings.Contains(calls, "--delete /dev/vda 2 3 6") || strings.Contains(calls, "--delete /dev/vda 6") {
		t.Fatal("WinRE went before /var was moved")
	}
	if fx.parts[6].first != 6144 {
		t.Fatalf("/var does not start where C: started: %+v", fx.parts[6])
	}
	env, _ := os.ReadFile(fx.path("esp/EFI/wootc/grubenv"))
	if len(env) != 1024 || !bytes.Contains(env, []byte("wootc_varmove="+s.VarPartUUID+"\n")) {
		t.Fatalf("the one-time /var move is not armed: %q", env[:80])
	}
	// 3. The initramfs moved /var (wootc-varmove): grow, clean, done.
	fx.mountinfo(mRoot, "8:7 /var xfs /dev/vda7")
	fx.sys.calls = nil
	if err := fx.r.run(false); err != nil {
		t.Fatalf("third run: %v", err)
	}
	if s = fx.state(); s.Stage != "done" {
		t.Fatalf("stage %s", s.Stage)
	}
	calls = strings.Join(fx.sys.calls, "\n")
	for _, want := range []string{"--delete /dev/vda 6", "-N 5 /dev/vda", "xfs_growfs /sysroot", "efibootmgr -B -b 0001"} {
		if !strings.Contains(calls, want) {
			t.Fatalf("missing %q in\n%s", want, calls)
		}
	}
	for _, gone := range []string{"esp/EFI/Microsoft", "esp/EFI/wootc/phase2-vmlinuz", "esp/EFI/wootc/grubenv"} {
		if _, err := os.Stat(fx.path(gone)); !os.IsNotExist(err) {
			t.Fatalf("%s remains", gone)
		}
	}
	if b, _ := os.ReadFile(fx.path("esp/EFI/Boot/bootx64.efi")); string(b) != "shim" {
		t.Fatalf("the fallback loader is %q, not the Linux shim", b)
	}
	if _, err := os.Stat(fx.path("esp/EFI/wootc/native-vmlinuz")); err != nil {
		t.Fatal("the native kernel was removed")
	}
	// A run after done does nothing.
	fx.sys.calls = nil
	if err := fx.r.run(false); err != nil || len(fx.sys.calls) != 0 {
		t.Fatalf("a run after done acted: %v %v", err, fx.sys.calls)
	}
}

func TestRemoveWindowsRefusesBeforeTheCommitPoint(t *testing.T) {
	setup := func(t *testing.T) *rwFixture {
		fx := newRWFixture(t)
		fx.r.Drive = true
		if err := fx.r.run(true); !errors.Is(err, errRebootRequired) {
			t.Fatal(err)
		}
		writeFile(t, fx.path("proc/cmdline"), []byte("root=UUID=x rw\n"))
		fx.mountinfo(mRoot)
		fx.sys.calls = nil
		return fx
	}
	cases := map[string]func(fx *rwFixture){
		"C: changed type": func(fx *rwFixture) {
			fx.parts[2].typ = linuxPartitionType
			fx.writeDisk()
		},
		"another partition took the MSR's place": func(fx *rwFixture) {
			fx.parts[1].guid = "99999999-0000-0000-0000-000000000002"
			fx.writeDisk()
		},
		"C: is held": func(fx *rwFixture) {
			os.MkdirAll(fx.path("sys/devices/vda/vda3/holders/dm-0"), 0o755)
		},
		"C: is mounted": func(fx *rwFixture) {
			fx.mountinfo(mRoot, "8:3 /mnt ntfs3 /dev/vda3")
		},
		"the root is not the room's": func(fx *rwFixture) {
			fx.mountinfo("8:4 /sysroot xfs /dev/vda4")
		},
		"/var does not fit in the space of Windows": func(fx *rwFixture) {
			f, _ := os.Create(fx.path("var/home/alice/big.img"))
			f.Truncate(64 * mib) // C: is 100000 sectors, about 49 MiB
			f.Close()
		},
	}
	for name, change := range cases {
		t.Run(name, func(t *testing.T) {
			fx := setup(t)
			change(fx)
			err := fx.r.run(false)
			if err == nil || errors.Is(err, errRebootRequired) {
				t.Fatalf("not refused: %v", err)
			}
			for _, c := range fx.sys.calls {
				if strings.HasPrefix(c, "sfdisk") {
					t.Fatalf("partitions changed: %s", c)
				}
			}
			if s := fx.state(); stageIndex(s.Stage) >= stageIndex("windows-deleted") {
				t.Fatalf("stage %s after a refusal", s.Stage)
			}
		})
	}
}

func TestAFailedCopyIsNotAnEmptyFolder(t *testing.T) {
	const empty = "[wootc-convert-dir] ERROR: /run/wootc/host/Users/alice/Documents exists but is empty (no files to migrate) — nothing to convert\n"
	for name, c := range map[string]struct {
		out     string
		retired bool
	}{
		"the tool's own line":            {empty, true},
		"a file name in a copy error":    {"rsync: [sender] read errors mapping \"/run/wootc/host/Users/alice/Documents/why the inbox is empty.txt\": Input/output error (5)\n", false},
		"the line inside a copy error":   {"rsync: [sender] send_files failed to open \"/x/" + strings.TrimSpace(empty) + "\": Permission denied (13)\n", false},
		"a file name that ends the line": {"cp: cannot open '/x/a exists but is empty (no files to migrate) — nothing to convert\n", false},
	} {
		t.Run(name, func(t *testing.T) {
			fx := newRWFixture(t)
			fx.r.Drive = true
			fx.sys.convOut = c.out
			err := fx.r.run(true)
			if err == nil || errors.Is(err, errRebootRequired) {
				t.Fatalf("the removal went on: %v", err)
			}
			retired := contains(fx.sys.calls, "umount /var/home/alice/Documents")
			if retired != c.retired {
				t.Fatalf("folder retired: %v, want %v\n%s", retired, c.retired, strings.Join(fx.sys.calls, "\n"))
			}
			if s := fx.state(); s.Stage != "confirmed" || len(s.Converted) != 0 {
				t.Fatalf("state %+v", s)
			}
		})
	}
}

func TestTheBootServiceStopsArmingTheVarMove(t *testing.T) {
	fx := newRWFixture(t)
	fx.r.Drive = true
	if err := fx.r.run(true); !errors.Is(err, errRebootRequired) {
		t.Fatal(err)
	}
	writeFile(t, fx.path("proc/cmdline"), []byte("root=UUID=x rw\n"))
	fx.mountinfo(mRoot)
	if err := fx.r.run(false); !errors.Is(err, errRebootRequired) {
		t.Fatalf("to var-armed: %v", err)
	}
	// /var never moves. The boot service arms the move again, but not for
	// ever.
	fx.r.Auto = true
	for i := 1; i <= rwVarArmsMax; i++ {
		if err := fx.r.run(false); !errors.Is(err, errRebootRequired) {
			t.Fatalf("restart %d: %v", i, err)
		}
	}
	s := fx.state()
	s.VarMoveError = "the files in /var take 9.0 GiB and the new partition has room for 8.0 GiB"
	if err := fx.r.saveState(s); err != nil {
		t.Fatal(err)
	}
	os.Remove(fx.path("esp/EFI/wootc/grubenv"))
	err := fx.r.run(false)
	var ref refusal
	if !errors.As(err, &ref) || !strings.Contains(ref.msg, "9.0 GiB") {
		t.Fatalf("not refused with the reason: %v", err)
	}
	if _, serr := os.Stat(fx.path("esp/EFI/wootc/grubenv")); serr == nil {
		t.Fatal("the move was armed once more")
	}
	if s := fx.state(); s.Stage != "var-armed" {
		t.Fatalf("stage %s", s.Stage)
	}
	// A person's run arms it and starts the count again.
	fx.r.Auto = false
	if err := fx.r.run(false); !errors.Is(err, errRebootRequired) {
		t.Fatalf("a person's run: %v", err)
	}
	if s := fx.state(); s.VarArms != 1 {
		t.Fatalf("count %d", s.VarArms)
	}
}

// The reason a /var copy refused belongs to that try. Arming the next try
// clears it, so the final refusal does not show an earlier try's reason when
// a later try failed before the copy could record one.
func TestArmingTheVarMoveClearsTheLastTrysReason(t *testing.T) {
	fx := newRWFixture(t)
	fx.r.Drive = true
	if err := fx.r.run(true); !errors.Is(err, errRebootRequired) {
		t.Fatal(err)
	}
	writeFile(t, fx.path("proc/cmdline"), []byte("root=UUID=x rw\n"))
	fx.mountinfo(mRoot)
	if err := fx.r.run(false); !errors.Is(err, errRebootRequired) {
		t.Fatalf("to var-armed: %v", err)
	}
	fx.r.Auto = true
	for i := 1; i <= rwVarArmsMax; i++ {
		s := fx.state()
		s.VarMoveError = fmt.Sprintf("old reason %d", i)
		if err := fx.r.saveState(s); err != nil {
			t.Fatal(err)
		}
		if err := fx.r.run(false); !errors.Is(err, errRebootRequired) {
			t.Fatalf("restart %d: %v", i, err)
		}
		if s := fx.state(); s.VarMoveError != "" {
			t.Fatalf("restart %d kept the reason %q", i, s.VarMoveError)
		}
	}
	err := fx.r.run(false)
	var ref refusal
	if !errors.As(err, &ref) || strings.Contains(ref.msg, "old reason") {
		t.Fatalf("refusal %v", err)
	}
}

func TestConversionMustLeaveNothingFromWindows(t *testing.T) {
	fx := newRWFixture(t)
	fx.r.Drive = true
	fx.sys.failConv = true
	if err := fx.r.run(true); err == nil || errors.Is(err, errRebootRequired) {
		t.Fatalf("a failed copy passed: %v", err)
	}
	if s := fx.state(); s.Stage != "confirmed" || s.Reason == "" {
		t.Fatalf("state %+v", s)
	}
	// Another mount from Windows (an Office bridge, say) also blocks.
	fx.sys.failConv = false
	fx.mountinfo(mRoot, mHost, mBridge, "8:3 /var/home/alice/.local/share/fonts ntfs3 /dev/vda3")
	err := fx.r.run(false)
	var r refusal
	if !errors.As(err, &r) || !strings.Contains(r.msg, "fonts") {
		t.Fatalf("a remaining Windows mount passed: %v", err)
	}
}

// A music player holding ~/Music open must reach the person as a plain
// refusal naming the app, and leave the removal where it was so that the
// next run converts the folder.
func TestBusyFolderIsARefusalThatResumes(t *testing.T) {
	fx := newRWFixture(t)
	fx.r.Drive = true
	fx.sys.busyConv = true
	err := fx.r.run(true)
	var r refusal
	if !errors.As(err, &r) || !strings.Contains(r.msg, "rhythmbox") || strings.Contains(r.msg, "BUSY") || strings.Contains(r.msg, "exit status") {
		t.Fatalf("a busy folder was not a plain refusal: %v", err)
	}
	if s := fx.state(); s.Stage != "confirmed" || !strings.Contains(s.Reason, "rhythmbox") {
		t.Fatalf("state %+v", s)
	}
	fx.sys.busyConv = false
	if err := fx.r.run(false); !errors.Is(err, errRebootRequired) {
		t.Fatalf("the retry did not continue: %v", err)
	}
	if s := fx.state(); s.Stage != "detach-armed" {
		t.Fatalf("stage %s after the retry", s.Stage)
	}
}

func TestFirmwareEntryIsTheOneLinuxShim(t *testing.T) {
	ours, order := firmwareEntries("BootOrder: 0001,0003,0004\n" +
		"Boot0001* Windows Boot Manager\tFile(\\EFI\\Microsoft\\Boot\\bootmgfw.efi)\n" +
		"Boot0003* wootc\tFile(\\EFI\\fedora\\shimx64.efi)\n" +
		"Boot0004* UEFI fallback\tFile(\\EFI\\Boot\\bootx64.efi)\n")
	if ours != "0003" || strings.Join(order, ",") != "0001,0003,0004" {
		t.Fatalf("%s %v", ours, order)
	}
	if ours, _ := firmwareEntries("Boot0003* a\tFile(\\EFI\\fedora\\shimx64.efi)\nBoot0005* b\tFile(\\EFI\\almalinux\\shimx64.efi)\n"); ours != "" {
		t.Fatal("two Linux shims are ambiguous, not a choice")
	}
	if got := windowsEntries("Boot0001* Windows Boot Manager\tFile(\\EFI\\Microsoft\\Boot\\bootmgfw.efi)\nBoot0003* wootc\tFile(\\EFI\\fedora\\shimx64.efi)\n"); strings.Join(got, ",") != "0001" {
		t.Fatalf("%v", got)
	}
}

func TestRemoveWindowsMasksBridgeUnitsInstalledInEtc(t *testing.T) {
	fx := newRWFixture(t)
	fx.r.Drive = true
	if err := fx.r.run(true); !errors.Is(err, errRebootRequired) {
		t.Fatalf("first run: %v", err)
	}
	for unit := range rwBridgeUnits {
		if dst, err := os.Readlink(fx.path("etc/systemd/system/" + unit)); err != nil || dst != "/dev/null" {
			t.Errorf("%s not masked: %q %v", unit, dst, err)
		}
	}
	if links, _ := filepath.Glob(fx.path("etc/systemd/system/*.wants/wootc-*")); len(links) != 0 {
		t.Fatalf("wants links left: %v", links)
	}
	// Retiring again (a retried run) is harmless.
	if err := fx.r.retireUnit("wootc-passthrough.service"); err != nil {
		t.Fatal(err)
	}
}

// A unit that requires a masked unit can never start again. So detach must
// also retire each unit that needs a bridge unit, and must do it first: the
// unit then never depends on a masked one, also when detach stops halfway.
func TestDetachRetiresEveryUnitThatNeedsABridgeUnit(t *testing.T) {
	fx := newRWFixture(t)
	fx.r.Drive = true
	if err := fx.r.run(true); !errors.Is(err, errRebootRequired) {
		t.Fatalf("first run: %v", err)
	}
	masked := map[string]int{}
	for i, c := range callsOf(fx, "systemctl mask") {
		masked[strings.TrimPrefix(c, "systemctl mask ")] = i
	}
	files, err := filepath.Glob("../migration/*.service")
	if err != nil || len(files) == 0 {
		t.Fatalf("no units to check: %v %v", files, err)
	}
	needs := 0
	for _, file := range files {
		data, err := os.ReadFile(file)
		if err != nil {
			t.Fatal(err)
		}
		unit := filepath.Base(file)
		for _, line := range strings.Split(string(data), "\n") {
			key, value, _ := strings.Cut(line, "=")
			if key != "Requires" && key != "Requisite" && key != "BindsTo" {
				continue
			}
			for _, dep := range strings.Fields(value) {
				at, gone := masked[dep]
				if !gone {
					continue
				}
				needs++
				if own, ok := masked[unit]; !ok || own > at {
					t.Errorf("%s has %s, but is not retired before %s", unit, line, dep)
				}
			}
		}
	}
	if needs == 0 {
		t.Fatal("found no unit that needs a bridge unit")
	}
}

// A C: that is not open on this start (BitLocker locked, host bind failed)
// shows no bridged folder. Stage 4 must not take that as "nothing to copy".
func TestRemoveWindowsRefusesWhileTheWindowsDriveIsClosed(t *testing.T) {
	fx := newRWFixture(t)
	fx.r.Drive = true
	fx.mountinfo(mRoot)
	st, err := fx.r.status()
	if err != nil || st.Offered {
		t.Fatalf("offered with the Windows drive closed: %+v %v", st, err)
	}
	if err := fx.r.run(true); err == nil {
		t.Fatal("started with the Windows drive closed")
	}
	if _, err := os.Stat(fx.path("var/lib/wootc/remove-windows.json")); err == nil {
		t.Fatal("a refused start wrote the stage record")
	}
	// A run confirmed earlier that resumes on a start without the drive
	// refuses at the copy step instead of passing it with nothing copied.
	fx.mountinfo(mRoot, mHost, mBridge)
	s, err := fx.r.start()
	if err != nil {
		t.Fatal(err)
	}
	fx.mountinfo(mRoot)
	if next, err := fx.r.convert(s); err == nil || next != "" {
		t.Fatalf("convert passed with the Windows drive closed: %q %v", next, err)
	}
}

// The login notice (#231) reads one world-readable file that root writes at
// each boot: offered only once the gates pass, and never once a removal
// started.
func TestPublishOfferTellsTheLoginNotice(t *testing.T) {
	fx := newRWFixture(t)
	read := func() (rwOffer, os.FileMode) {
		t.Helper()
		data, err := os.ReadFile(fx.path(rwOfferFile))
		if err != nil {
			t.Fatal(err)
		}
		info, _ := os.Stat(fx.path(rwOfferFile))
		var o rwOffer
		if err := json.Unmarshal(data, &o); err != nil {
			t.Fatal(err)
		}
		return o, info.Mode().Perm()
	}
	if err := fx.r.publishOffer(); err != nil {
		t.Fatal(err)
	}
	if o, mode := read(); o.Offered || mode != 0o644 {
		t.Fatalf("offered before the gates, or not world-readable: %+v %o", o, mode)
	}
	fx.boots(3, fx.now.Add(-25*time.Hour))
	if err := fx.r.publishOffer(); err != nil {
		t.Fatal(err)
	}
	if o, _ := read(); !o.Offered || o.Stage != "" || len(o.Bridged) != 1 {
		t.Fatalf("not offered after 3 boots and a day: %+v", o)
	}
	if err := fx.r.saveState(&rwState{Stage: "done"}); err != nil {
		t.Fatal(err)
	}
	if err := fx.r.publishOffer(); err != nil {
		t.Fatal(err)
	}
	if o, _ := read(); o.Offered || o.Stage != "done" {
		t.Fatalf("still offered after Windows was removed: %+v", o)
	}
}

// A BitLocker PC (#232): root.disk lives on an unencrypted volume, which is
// the host mount; C: is vda3, and the bridge unlocks it as a device-mapper
// device stacked on vda3 (ntfs-3g, so the mounts carry a FUSE number).
const (
	mStorage   = "8:17 /run/initramfs/wootc-host fuseblk /dev/vdb1"
	mBitlk     = "0:50 /run/wootc/bitlk-tmp fuseblk /dev/mapper/wootc-bitlk-1"
	mBitlkPics = "0:50 /var/home/alice/Pictures fuseblk /dev/mapper/wootc-bitlk-1"
)

func newBitLockerFixture(t *testing.T) *rwFixture {
	fx := newRWFixture(t)
	fx.r.Drive = true
	fx.mountinfo(mRoot, mStorage)
	return fx
}

// unlock is what wootc-passthrough does when the recovery key opens C:.
func (fx *rwFixture) unlock() {
	os.MkdirAll(fx.path("sys/devices/vda/vda3/holders/dm-0"), 0o755)
	writeFile(fx.t, fx.path("sys/class/block/dm-0/dev"), []byte("253:0\n"))
	writeFile(fx.t, fx.path("dev/dm-0"), nil)
	os.MkdirAll(fx.path("dev/mapper"), 0o755)
	os.Symlink("../dm-0", fx.path("dev/mapper/wootc-bitlk-1"))
	fx.mountinfo(mRoot, mStorage, mBitlk, mBitlkPics)
}

func (fx *rwFixture) documentCopy(source string) {
	writeFile(fx.t, fx.path(rwDocumentCopies), []byte("alice\t/var/home/alice\t"+source+"\t/run/wootc/bitlk-tmp/Users/alice/\n"))
}

func callsOf(fx *rwFixture, prefix string) []string {
	var out []string
	for _, c := range fx.sys.calls {
		if strings.HasPrefix(c, prefix) {
			out = append(out, c)
		}
	}
	return out
}

// The host volume alone is not C:. With C: locked, nothing is offered and
// nothing starts, though the host volume is mounted.
func TestBitLockerRemovalNeedsCItselfOpen(t *testing.T) {
	fx := newBitLockerFixture(t)
	st, err := fx.r.status()
	if err != nil || st.Offered {
		t.Fatalf("offered with a locked BitLocker C:: %+v %v", st, err)
	}
	if !strings.Contains(strings.Join(st.Reasons, ";"), "not open") {
		t.Fatalf("no reason names the closed drive: %v", st.Reasons)
	}
	if err := fx.r.run(true); err == nil {
		t.Fatal("started with a locked BitLocker C:")
	}
	fx.unlock()
	if st, err = fx.r.status(); err != nil || !st.Offered || strings.Join(st.Bridged, ",") != "/var/home/alice/Pictures" {
		t.Fatalf("not offered with C: unlocked: %+v %v", st, err)
	}
}

// Documents of a BitLocker C: is a copy, made once; it is brought up to date
// before the bound folders are converted (and the recovery key retired).
func TestBitLockerRemovalCopiesDocumentsFirst(t *testing.T) {
	fx := newBitLockerFixture(t)
	fx.unlock()
	fx.documentCopy("/run/wootc/bitlk-tmp/Users/alice/Documents")
	if err := fx.r.run(true); !errors.Is(err, errRebootRequired) {
		t.Fatalf("first run: %v", err)
	}
	s := fx.state()
	if s.Stage != "detach-armed" || strings.Join(s.Converted, ",") != "alice/Documents,alice/Pictures" {
		t.Fatalf("state %+v", s)
	}
	docs := callsOf(fx, "wootc-copy-windows-documents")
	if len(docs) != 1 || docs[0] != "wootc-copy-windows-documents --final /run/wootc/bitlk-tmp/Users/alice/Documents /var/home/alice alice /run/wootc/bitlk-tmp/Users/alice/" {
		t.Fatalf("documents copy calls: %v", docs)
	}
	first := -1
	for i, c := range fx.sys.calls {
		if strings.HasPrefix(c, "wootc-convert-dir") && first < 0 {
			first = i
		}
		if strings.HasPrefix(c, "wootc-copy-windows-documents") && first >= 0 {
			t.Fatal("a folder was converted before the Documents copy was finished")
		}
	}
	// The next boot is detached only when C: is not open either.
	writeFile(t, fx.path("proc/cmdline"), []byte("root=UUID=x rw\n"))
	fx.mountinfo(mRoot, mBitlk)
	if err := fx.r.run(false); err == nil || errors.Is(err, errRebootRequired) {
		t.Fatalf("a boot with C: unlocked passed as detached: %v", err)
	}
	if s := fx.state(); s.Stage != "detach-armed" {
		t.Fatalf("stage %s", s.Stage)
	}
}

func TestBitLockerRemovalRefusesWhileDocumentsAreNotCopied(t *testing.T) {
	cases := map[string]func(fx *rwFixture){
		"the copy fails": func(fx *rwFixture) {
			fx.documentCopy("/run/wootc/bitlk-tmp/Users/alice/Documents")
			fx.sys.docsOut = "[wootc-files-copy] WARNING: not enough free Linux space to copy 3 changed Windows document(s)\n"
		},
		"the source is not on C:": func(fx *rwFixture) {
			fx.documentCopy("/run/initramfs/wootc-host/Users/alice/Documents")
		},
		"the record is damaged": func(fx *rwFixture) {
			writeFile(t, fx.path(rwDocumentCopies), []byte("alice\trelative/home\n"))
		},
	}
	for name, change := range cases {
		t.Run(name, func(t *testing.T) {
			fx := newBitLockerFixture(t)
			fx.unlock()
			change(fx)
			err := fx.r.run(true)
			if err == nil || errors.Is(err, errRebootRequired) {
				t.Fatalf("not refused: %v", err)
			}
			if c := callsOf(fx, "wootc-convert-dir"); len(c) != 0 {
				t.Fatalf("folders converted: %v", c)
			}
			if c := callsOf(fx, "systemctl mask"); len(c) != 0 {
				t.Fatalf("the bridge was turned off: %v", c)
			}
			if s := fx.state(); s.Stage != "confirmed" {
				t.Fatalf("stage %s after a refusal", s.Stage)
			}
		})
	}
}

// #231: the offer is published at boot, and again by
// wootc-remove-windows-offer.timer, so a gate that passes later in the same
// session (AC power, the day of waiting) reaches the login notice without a
// restart. The command only publishes: it counts no boot and does not
// continue a removal.
func TestOfferCommandRepublishesWithinTheSession(t *testing.T) {
	fx := newRWFixture(t)
	rwSysRoot = fx.root
	t.Cleanup(func() { rwSysRoot = "" })
	offered := func() bool {
		t.Helper()
		data, err := os.ReadFile(fx.path(rwOfferFile))
		if err != nil {
			t.Fatal(err)
		}
		var o rwOffer
		if err := json.Unmarshal(data, &o); err != nil {
			t.Fatal(err)
		}
		return o.Offered
	}
	// A day has passed (since the boots), but the laptop is on battery.
	fx.boots(3, time.Now().Add(-25*time.Hour))
	writeFile(t, fx.path("sys/class/power_supply/BAT0/type"), []byte("Battery\n"))
	writeFile(t, fx.path("sys/class/power_supply/AC/type"), []byte("Mains\n"))
	writeFile(t, fx.path("sys/class/power_supply/AC/online"), []byte("0\n"))
	if code := removeWindowsMain([]string{"offer"}); code != 0 || offered() {
		t.Fatalf("offered on battery (exit %d)", code)
	}
	boots, _ := os.ReadFile(fx.path(rwBootsFile))
	// Plugged in later in the same session: the next timer run offers it.
	writeFile(t, fx.path("sys/class/power_supply/AC/online"), []byte("1\n"))
	if code := removeWindowsMain([]string{"offer"}); code != 0 || !offered() {
		t.Fatalf("not offered after AC power came (exit %d)", code)
	}
	if after, _ := os.ReadFile(fx.path(rwBootsFile)); !bytes.Equal(after, boots) {
		t.Fatal("the offer command counted a boot")
	}
	// The 24 hours pass within the session: same.
	fx.boots(3, time.Now().Add(-23*time.Hour))
	if removeWindowsMain([]string{"offer"}); offered() {
		t.Fatal("offered before the day passed")
	}
	fx.boots(3, time.Now().Add(-24*time.Hour-time.Minute))
	if removeWindowsMain([]string{"offer"}); !offered() {
		t.Fatal("not offered once the day passed")
	}
	// A started removal: the offer goes away and nothing continues.
	if err := fx.r.saveState(&rwState{Stage: "confirmed"}); err != nil {
		t.Fatal(err)
	}
	if code := removeWindowsMain([]string{"offer"}); code != 0 || offered() {
		t.Fatalf("still offered after the removal started (exit %d)", code)
	}
	if s := fx.state(); s.Stage != "confirmed" || len(s.Converted) != 0 {
		t.Fatalf("the offer command continued the removal: %+v", s)
	}
}

// adoptedGame writes the state of one game that wootc-games-overlay adopted
// for user, and its native/ folder when native is set.
func (fx *rwFixture) adoptedGame(user, id, state string, native bool) {
	dir := "var/home/" + user + "/.local/share/wootc/games/" + id
	writeFile(fx.t, fx.path(dir+"/state.json"), []byte(state))
	if native {
		if err := os.MkdirAll(fx.path(dir+"/native"), 0o755); err != nil {
			fx.t.Fatal(err)
		}
	}
}

// An adopted game reads its files from the Windows drive until
// `wootc-games-overlay native` copied it (#79). Without that copy, Windows
// must stay.
func TestRemoveWindowsIsNotOfferedWhileAGameNeedsWindows(t *testing.T) {
	cases := map[string]struct {
		change func(fx *rwFixture)
		want   string // named in the reason; "" when the removal is offered
	}{
		"no adopted game": {func(fx *rwFixture) {
			os.MkdirAll(fx.path("var/home/alice/.local/share/wootc/games/left"), 0o755)
			writeFile(t, fx.path("var/home/a-file"), nil)
		}, ""},
		"copied": {func(fx *rwFixture) {
			fx.adoptedGame("alice", "hades-1", `{"status":"ready","title":"Hades","nativeAt":5}`, true)
		}, ""},
		"not copied": {func(fx *rwFixture) {
			fx.adoptedGame("alice", "hades-1", `{"status":"ready","title":"Hades"}`, false)
		}, "Hades"},
		"a second person's game": {func(fx *rwFixture) {
			fx.adoptedGame("alice", "hades-1", `{"title":"Hades","nativeAt":5}`, true)
			fx.adoptedGame("bob", "itch-2", `{"title":"Celeste"}`, false)
		}, "Celeste"},
		"a copy that did not finish": {func(fx *rwFixture) {
			fx.adoptedGame("alice", "hades-1", `{"title":"Hades"}`, true)
		}, "Hades"},
		"the copy was deleted": {func(fx *rwFixture) {
			fx.adoptedGame("alice", "hades-1", `{"title":"Hades","nativeAt":5}`, false)
		}, "Hades"},
		"the copy is a link": {func(fx *rwFixture) {
			fx.adoptedGame("alice", "hades-1", `{"title":"Hades","nativeAt":5}`, false)
			os.Symlink(fx.root, fx.path("var/home/alice/.local/share/wootc/games/hades-1/native"))
		}, "Hades"},
		"the state is damaged": {func(fx *rwFixture) {
			fx.adoptedGame("alice", "hades-1", `{"title":`, true)
		}, "hades-1"},
		"the state is not a file": {func(fx *rwFixture) {
			os.MkdirAll(fx.path("var/home/alice/.local/share/wootc/games/hades-1/state.json"), 0o755)
		}, "hades-1"},
		"set aside with fresh": {func(fx *rwFixture) {
			fx.adoptedGame("alice", "hades-1", `{"status":"fresh","title":"Hades"}`, false)
			writeFile(t, fx.path("var/home/alice/.local/share/wootc/games/hades-1/upper.old-1/save.dat"), nil)
		}, "Hades"},
		"the state is a link to nowhere": {func(fx *rwFixture) {
			fx.adoptedGame("alice", "hades-1", `{}`, true)
			state := fx.path("var/home/alice/.local/share/wootc/games/hades-1/state.json")
			os.Remove(state)
			os.Symlink("nowhere", state)
		}, "hades-1"},
		"the game folder is a link to nowhere": {func(fx *rwFixture) {
			os.MkdirAll(fx.path("var/home/alice/.local/share/wootc/games"), 0o755)
			os.Symlink("/nonexistent/disk", fx.path("var/home/alice/.local/share/wootc/games/hades-1"))
		}, "hades-1"},
		"the games are behind a link to nowhere": {func(fx *rwFixture) {
			os.MkdirAll(fx.path("var/home/bob/.local/share"), 0o755)
			os.Symlink("/nonexistent/disk", fx.path("var/home/bob/.local/share/wootc"))
		}, "bob"},
		// A link to itself fails for root too, unlike a mode of 0.
		"the home cannot be searched": {func(fx *rwFixture) {
			os.MkdirAll(fx.path("var/home/bob/.local/share/wootc"), 0o755)
			os.Symlink("games", fx.path("var/home/bob/.local/share/wootc/games"))
		}, "bob"},
	}
	for name, c := range cases {
		t.Run(name, func(t *testing.T) {
			fx := newRWFixture(t)
			fx.r.Drive = true
			c.change(fx)
			st, err := fx.r.status()
			if err != nil {
				t.Fatal(err)
			}
			if c.want == "" {
				if !st.Offered {
					t.Fatalf("not offered: %v", st.Reasons)
				}
				return
			}
			if st.Offered || len(st.Reasons) != 1 || !strings.Contains(st.Reasons[0], c.want) {
				t.Fatalf("offered=%v reasons=%q, want one that names %s", st.Offered, st.Reasons, c.want)
			}
			var ref refusal
			if err := fx.r.run(true); !errors.As(err, &ref) || !strings.Contains(ref.msg, c.want) {
				t.Fatalf("not refused by name: %v", err)
			}
			if s := fx.state(); s != nil || len(fx.sys.calls) != 0 {
				t.Fatalf("the removal started: %+v %v", s, fx.sys.calls)
			}
		})
	}
}

func TestAGameListedThroughTwoHomePathsIsNamedOnce(t *testing.T) {
	fx := newRWFixture(t)
	fx.adoptedGame("alice", "hades-1", `{"title":"Hades"}`, false)
	os.Symlink("var/home", fx.path("home"))
	if got := fx.r.gamesOnWindows(false); len(got) != 1 {
		t.Fatalf("%q", got)
	}
}

// A game can be adopted after the confirmation. Each step up to the commit
// point looks again, and continues once the game has its copy.
func TestAGameAdoptedAfterTheConfirmationStopsTheRemoval(t *testing.T) {
	const pending, copied = `{"title":"Hades"}`, `{"title":"Hades","nativeAt":5}`
	for stage, setup := range map[string]func(t *testing.T, fx *rwFixture){
		"confirmed": func(t *testing.T, fx *rwFixture) {
			if _, err := fx.r.start(); err != nil {
				t.Fatal(err)
			}
		},
		"converted": func(t *testing.T, fx *rwFixture) {
			s, err := fx.r.start()
			if err != nil {
				t.Fatal(err)
			}
			if s.Stage, err = fx.r.convert(s); err != nil {
				t.Fatal(err)
			}
			if err := fx.r.saveState(s); err != nil {
				t.Fatal(err)
			}
		},
		"detached": func(t *testing.T, fx *rwFixture) {
			if err := fx.r.run(true); !errors.Is(err, errRebootRequired) {
				t.Fatal(err)
			}
			writeFile(t, fx.path("proc/cmdline"), []byte("root=UUID=x rw\n"))
			fx.mountinfo(mRoot)
		},
	} {
		t.Run(stage, func(t *testing.T) {
			fx := newRWFixture(t)
			fx.r.Drive = true
			setup(t, fx)
			fx.sys.calls = nil
			fx.adoptedGame("alice", "hades-1", pending, false)
			err := fx.r.run(false)
			var ref refusal
			if !errors.As(err, &ref) || !strings.Contains(ref.msg, "Hades") {
				t.Fatalf("not refused by name: %v", err)
			}
			// Once the bridge is off, no command can copy the game.
			if advised := strings.Contains(ref.msg, "Copy to Linux"); advised != (stage != "detached") {
				t.Fatalf("at %s, copy advised = %v: %s", stage, advised, ref.msg)
			}
			if s := fx.state(); s.Stage != stage || !strings.Contains(s.Reason, "Hades") {
				t.Fatalf("state %+v", s)
			}
			if len(fx.sys.calls) != 0 {
				t.Fatalf("something changed: %v", fx.sys.calls)
			}
			fx.adoptedGame("alice", "hades-1", copied, true)
			if err := fx.r.run(false); !errors.Is(err, errRebootRequired) {
				t.Fatalf("did not continue after the copy: %v", err)
			}
		})
	}
}

// A detach that failed halfway is retried on a later boot, where the bridge is
// already off: the copy cannot work there either.
func TestTheCopyIsNotAdvisedWhenARetriedDetachHasNoWindowsDrive(t *testing.T) {
	fx := newRWFixture(t)
	fx.r.Drive = true
	s, err := fx.r.start()
	if err != nil {
		t.Fatal(err)
	}
	if s.Stage, err = fx.r.convert(s); err != nil {
		t.Fatal(err)
	}
	fx.mountinfo(mRoot)
	fx.adoptedGame("alice", "hades-1", `{"title":"Hades"}`, false)
	var ref refusal
	if _, err := fx.r.detachArm(s); !errors.As(err, &ref) || !strings.Contains(ref.msg, "Hades") ||
		strings.Contains(ref.msg, "Copy to Linux") {
		t.Fatalf("%v", err)
	}
}

// Your Games has no button for a reset game, and cannot copy a changed or
// damaged one (#79). The refusal names the commands that do work, for that game
// only.
func TestTheRefusalNamesTheStepsForGamesThatTheButtonCannotCopy(t *testing.T) {
	const reset, prepare = "`sudo wootc-games-overlay fresh alice hades-1`", "`sudo wootc-games-overlay prepare alice hades-1`"
	const umount = "`sudo wootc-games-overlay umount alice`"
	for name, c := range map[string]struct {
		state string
		steps []string // in this order, for this game
	}{
		"reset":                  {`{"title":"Hades","status":"fresh"}`, []string{prepare, "Copy to Linux"}},
		"changed":                {`{"title":"Hades","status":"stale"}`, []string{umount, reset, prepare, "Copy to Linux"}},
		"changed, its copy gone": {`{"title":"Hades","status":"stale","nativeAt":5}`, []string{umount, reset, prepare, "Copy to Linux"}},
		"unreadable":             {`{"title":`, []string{umount, reset, prepare, "Copy to Linux"}},
	} {
		t.Run(name, func(t *testing.T) {
			fx := newRWFixture(t)
			fx.adoptedGame("alice", "hades-1", c.state, false)
			games := fx.r.gamesOnWindows(true)
			if len(games) != 1 {
				t.Fatalf("%q", games)
			}
			rest := games[0]
			for _, step := range c.steps {
				var found bool
				if _, rest, found = strings.Cut(rest, step); !found {
					t.Fatalf("%q is missing or out of order: %s", step, games[0])
				}
			}
			if name == "reset" && strings.Contains(games[0], "fresh alice") {
				t.Fatalf("a reset game is reset again: %s", games[0])
			}
			// Without the Windows drive no command can prepare or copy.
			if why := fx.r.gamesReason(false); strings.Contains(why, "wootc-games-overlay") {
				t.Fatal(why)
			}
		})
	}
}

// A user names the folders, and the person who removes Windows pastes the
// commands. Only a name that is a game-id goes into one.
func TestAFolderNameThatIsNotAGameIDIsNeverPutInACommand(t *testing.T) {
	for _, id := range []string{"x;reboot", "hades-1 (copy)", "x\nsudo reboot", "-rf", "Hades"} {
		for _, state := range []string{`{`, `{"status":"stale"}`, `{"status":"fresh"}`, `{"status":"ready"}`} {
			fx := newRWFixture(t)
			fx.adoptedGame("alice", id, state, false)
			games := fx.r.gamesOnWindows(true)
			if len(games) != 1 || strings.Contains(games[0], "sudo wootc") || strings.Contains(games[0], "\n") {
				t.Fatalf("%q %s: %q", id, state, games)
			}
			if !strings.Contains(games[0], "delete") {
				t.Fatalf("%q %s: no way out: %q", id, state, games)
			}
		}
	}
}

// A game can be "ready" and still not copy: Windows changed it since. Only the
// button finds that out, so the refusal says what to do then.
func TestTheRefusalSaysWhatToDoWhenTheButtonCannotCopy(t *testing.T) {
	fx := newRWFixture(t)
	fx.adoptedGame("alice", "hades-1", `{"title":"Hades","status":"ready"}`, false)
	why := fx.r.gamesReason(true)
	for _, want := range []string{"(hades-1)", "wootc-games-overlay fresh <user> <game-id>", "wootc-games-overlay prepare <user> <game-id>"} {
		if !strings.Contains(why, want) {
			t.Fatalf("%q is missing: %s", want, why)
		}
	}
	if strings.Contains(why, "fresh alice") {
		t.Fatalf("a ready game is not to be reset up front: %s", why)
	}
}
