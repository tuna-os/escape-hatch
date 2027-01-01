package main

import (
	"bytes"
	"fmt"
	"io"
	"strings"
	"testing"
)

const vmNativeCopyBlock = 4 << 20

// vmNativeDiskOptions is the kernel command line of native-entry.conf for the
// CI boot of a copy of the disk: the host volume of the export is replaced by
// the volume that holds the copy. The entry must name the loop file and one
// host volume, or the boot would not test the attach. A serial console is added
// when the entry has none, so that the log shows a failing initramfs.
func vmNativeDiskOptions(entry, hostUUID string) (string, error) {
	var options []string
	for _, line := range strings.Split(entry, "\n") {
		if fields := strings.Fields(line); len(fields) > 1 && fields[0] == "options" {
			if options != nil {
				return "", fmt.Errorf("ambiguous native boot options")
			}
			options = fields[1:]
		}
	}
	hosts, loops, console := 0, 0, false
	for i, option := range options {
		switch {
		case strings.HasPrefix(option, "wootc.host_uuid="):
			options[i] = "wootc.host_uuid=" + strings.ToUpper(hostUUID)
			hosts++
		case strings.HasPrefix(option, "loop="):
			loops++
		case strings.HasPrefix(option, "console="):
			console = true
		}
	}
	if hosts != 1 || loops != 1 {
		return "", fmt.Errorf("native boot options lack one host volume and one loop file")
	}
	if !console {
		options = append(options, "console=ttyS0")
	}
	return strings.Join(options, " "), nil
}

// copyNonZero copies size bytes and writes only the blocks that are not all
// zero. The destination must read as zero where nothing was written: a new
// sparse file of that size does. It returns the bytes written.
func copyNonZero(dst io.WriterAt, src io.ReaderAt, size int64) (int64, error) {
	buf := make([]byte, vmNativeCopyBlock)
	zero := make([]byte, vmNativeCopyBlock)
	var written int64
	for offset := int64(0); offset < size; offset += vmNativeCopyBlock {
		block := buf[:min(int64(len(buf)), size-offset)]
		if _, err := src.ReadAt(block, offset); err != nil && !(err == io.EOF && offset+int64(len(block)) == size) {
			return written, err
		}
		if bytes.Equal(block, zero[:len(block)]) {
			continue
		}
		if _, err := dst.WriteAt(block, offset); err != nil {
			return written, err
		}
		written += int64(len(block))
	}
	return written, nil
}

type countingFile struct {
	data   []byte
	writes int
}

func (c *countingFile) WriteAt(p []byte, off int64) (int, error) {
	c.writes++
	copy(c.data[off:], p)
	return len(p), nil
}

func TestVMNativeDiskOptions(t *testing.T) {
	entry := "title x\nlinux /k\ninitrd /i\noptions root=UUID=aaaa rw wootc.host_uuid=1111222233334444 loop=/wootc/disks/root.disk\n"
	got, err := vmNativeDiskOptions(entry, "abcdef0123456789")
	if err != nil {
		t.Fatal(err)
	}
	fields := strings.Fields(got)
	for _, want := range []string{"root=UUID=aaaa", "rw", "wootc.host_uuid=ABCDEF0123456789", "loop=/wootc/disks/root.disk", "console=ttyS0"} {
		found := false
		for _, field := range fields {
			found = found || field == want
		}
		if !found {
			t.Fatalf("no %q in %q", want, got)
		}
	}
	if strings.Contains(got, "1111222233334444") {
		t.Fatalf("the export's host volume is still named: %q", got)
	}
	for _, bad := range []string{
		"options root=UUID=aaaa loop=/wootc/disks/root.disk\n",
		"options root=UUID=aaaa wootc.host_uuid=1111222233334444\n",
		"options a wootc.host_uuid=1 loop=/x\noptions b\n",
		"title only\n",
	} {
		if _, err := vmNativeDiskOptions(bad, "abcdef0123456789"); err == nil {
			t.Fatalf("accepted %q", bad)
		}
	}
	kept, err := vmNativeDiskOptions("options console=tty0 wootc.host_uuid=1 loop=/x\n", "2")
	if err != nil || strings.Contains(kept, "ttyS0") {
		t.Fatalf("console changed: %q %v", kept, err)
	}
}

func TestCopyNonZeroSkipsZeroBlocks(t *testing.T) {
	size := int64(3*vmNativeCopyBlock + 123)
	src := make([]byte, size)
	src[vmNativeCopyBlock+5] = 7
	src[size-1] = 9
	dst := &countingFile{data: make([]byte, size)}
	written, err := copyNonZero(dst, bytes.NewReader(src), size)
	if err != nil {
		t.Fatal(err)
	}
	if !bytes.Equal(dst.data, src) {
		t.Fatal("the copy differs from the source")
	}
	if dst.writes != 2 || written != vmNativeCopyBlock+123 {
		t.Fatalf("wrote %d blocks, %d bytes", dst.writes, written)
	}
}
