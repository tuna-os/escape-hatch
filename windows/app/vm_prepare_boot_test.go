package main

import (
	"bytes"
	"fmt"
	"image"
	"image/png"
	"os"
	"path/filepath"
	"testing"
)

// vmBootOutcome classifies a boot of the prepared disk. "captured" says only
// that QEMU ran for the whole window and wrote pictures: a person has to open
// them to say what they show.
func vmBootOutcome(startErr error, exited bool, pictures int, serialPath string) string {
	if startErr != nil {
		return "harness error"
	}
	if exited {
		info, err := os.Stat(serialPath)
		if pictures > 0 || err == nil && info.Size() > 0 {
			return "exited"
		}
		return "harness error"
	}
	if pictures == 0 {
		return "harness error"
	}
	return "captured"
}

// vmScreenPNG converts a QEMU screendump (binary PPM) to PNG. PPM is the format
// every QEMU build writes.
func vmScreenPNG(ppm []byte) ([]byte, error) {
	var width, height, depth int
	r := bytes.NewReader(ppm)
	if _, err := fmt.Fscanf(r, "P6\n%d %d\n%d\n", &width, &height, &depth); err != nil {
		return nil, fmt.Errorf("invalid PPM header: %w", err)
	}
	if depth != 255 || width < 1 || height < 1 || width > 4096 || height > 4096 || r.Len() != width*height*3 {
		return nil, fmt.Errorf("invalid PPM of %dx%d with %d bytes of pixels", width, height, r.Len())
	}
	pixels := ppm[len(ppm)-r.Len():]
	img := image.NewNRGBA(image.Rect(0, 0, width, height))
	for i := 0; i < width*height; i++ {
		copy(img.Pix[4*i:], pixels[3*i:3*i+3])
		img.Pix[4*i+3] = 0xff
	}
	var out bytes.Buffer
	err := png.Encode(&out, img)
	return out.Bytes(), err
}

func TestVMBootOutcome(t *testing.T) {
	dir := t.TempDir()
	silent, loud := filepath.Join(dir, "silent.log"), filepath.Join(dir, "loud.log")
	for path, content := range map[string]string{silent: "", loud: "BdsDxe\n"} {
		if err := os.WriteFile(path, []byte(content), 0600); err != nil {
			t.Fatal(err)
		}
	}
	for _, c := range []struct {
		name     string
		startErr error
		exited   bool
		pictures int
		serial   string
		want     string
	}{
		{"ran for the whole window", nil, false, 10, silent, "captured"},
		{"QEMU did not start", fmt.Errorf("start"), false, 0, silent, "harness error"},
		{"no picture from a running QEMU", nil, false, 0, loud, "harness error"},
		{"exit without any output", nil, true, 0, silent, "harness error"},
		{"exit after serial output", nil, true, 0, loud, "exited"},
		{"exit after a picture", nil, true, 2, silent, "exited"},
	} {
		t.Run(c.name, func(t *testing.T) {
			if got := vmBootOutcome(c.startErr, c.exited, c.pictures, c.serial); got != c.want {
				t.Fatalf("outcome = %q, want %q", got, c.want)
			}
		})
	}
}

func TestVMScreenPNG(t *testing.T) {
	// Whitespace bytes as the first pixel must stay pixels, not header.
	data, err := vmScreenPNG(append([]byte("P6\n2 1\n255\n"), '\n', ' ', 3, 4, 5, 6))
	if err != nil {
		t.Fatal(err)
	}
	img, err := png.Decode(bytes.NewReader(data))
	if err != nil {
		t.Fatal(err)
	}
	r, g, b, _ := img.At(0, 0).RGBA()
	if img.Bounds().Dx() != 2 || img.Bounds().Dy() != 1 || r>>8 != '\n' || g>>8 != ' ' || b>>8 != 3 {
		t.Fatalf("picture %v, first pixel %d %d %d", img.Bounds(), r>>8, g>>8, b>>8)
	}
	for _, bad := range []string{"", "P3\n1 1\n255\n000", "P6\n2 2\n255\nabc", "P6\n9999 9999\n255\n"} {
		if _, err := vmScreenPNG([]byte(bad)); err == nil {
			t.Fatalf("accepted %q", bad)
		}
	}
}
