package main

import (
	"bytes"
	"fmt"
	"io"
	"slices"
	"strings"
	"testing"
)

const vmNativeCopyBlock = 4 << 20

// vmNativeDiskOptions is the kernel command line of native-entry.conf for the
// CI boot of a copy of the disk: the host volume of the export is replaced by
// the volume that holds the copy. The entry must name the loop file and one
// host volume, or the boot would not test the attach. A serial console is added
// when the entry has none, so that the log shows a failing initramfs. It also
// returns the loop file of the entry, an absolute path with no "..", which is
// where the copy of the disk must be put on that volume.
func vmNativeDiskOptions(entry, hostUUID string) (string, string, error) {
	var options []string
	for _, line := range strings.Split(entry, "\n") {
		if fields := strings.Fields(line); len(fields) > 1 && fields[0] == "options" {
			if options != nil {
				return "", "", fmt.Errorf("ambiguous native boot options")
			}
			options = fields[1:]
		}
	}
	hosts, loops, console, loop := 0, 0, false, ""
	for i, option := range options {
		switch {
		case strings.HasPrefix(option, "wootc.host_uuid="):
			options[i] = "wootc.host_uuid=" + strings.ToUpper(hostUUID)
			hosts++
		case strings.HasPrefix(option, "loop="):
			loops++
			loop = strings.TrimPrefix(option, "loop=")
		case strings.HasPrefix(option, "console="):
			console = true
		}
	}
	if hosts != 1 || loops != 1 {
		return "", "", fmt.Errorf("native boot options lack one host volume and one loop file")
	}
	if !strings.HasPrefix(loop, "/") || strings.Contains(loop, "\\") || slices.Contains(strings.Split(loop, "/"), "..") {
		return "", "", fmt.Errorf("the loop file is not a path inside the host volume")
	}
	if !console {
		options = append(options, "console=ttyS0")
	}
	return strings.Join(options, " "), loop, nil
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
		n, err := src.ReadAt(block, offset)
		if n < len(block) {
			if err == nil || err == io.EOF {
				err = io.ErrUnexpectedEOF
			}
			return written, err
		}
		if err != nil && err != io.EOF {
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
	got, loop, err := vmNativeDiskOptions(entry, "abcdef0123456789")
	if err != nil {
		t.Fatal(err)
	}
	if loop != "/wootc/disks/root.disk" {
		t.Fatalf("loop file %q", loop)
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
		"options wootc.host_uuid=1 loop=wootc/root.disk\n",
		"options wootc.host_uuid=1 loop=/wootc/../root.disk\n",
	} {
		if _, _, err := vmNativeDiskOptions(bad, "abcdef0123456789"); err == nil {
			t.Fatalf("accepted %q", bad)
		}
	}
	kept, _, err := vmNativeDiskOptions("options console=tty0 wootc.host_uuid=1 loop=/x\n", "2")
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

func TestCopyNonZeroRejectsShortSource(t *testing.T) {
	size := int64(2*vmNativeCopyBlock + 100)
	src := bytes.Repeat([]byte{1}, int(size)-50)
	for _, short := range [][]byte{src, src[:vmNativeCopyBlock]} {
		dst := &countingFile{data: make([]byte, size)}
		if _, err := copyNonZero(dst, bytes.NewReader(short), size); err == nil {
			t.Fatalf("accepted a source of %d bytes for %d", len(short), size)
		}
	}
}
