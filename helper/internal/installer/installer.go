// Package installer downloads a project's own USB installer: one file, or
// its parts in order, compared as a whole with the project's checksum. The
// signed Bootables catalog names the addresses (internal/bootables). The
// checksum proves that the file is the one the project published over https;
// unlike an image signature it does not prove who built it.
package installer

import (
	"bufio"
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"hash"
	"io"
	"net/http"
	"os"
	"path"
	"path/filepath"
	"regexp"
	"strings"
	"time"

	"github.com/tuna-os/media-writer/helper/internal/engine"
	"github.com/tuna-os/media-writer/helper/internal/protocol"
)

const (
	maxSums = 1 << 20
	// maxBytes stops a download that never ends.
	maxBytes = int64(32) << 30
	// maxTries is how many times in a row a download may stop without one
	// new byte before it fails.
	maxTries      = 5
	progressEvery = 250 * time.Millisecond
)

// Waits; tests shorten them.
var (
	stallAfter = time.Minute // no byte for this long: connect again
	retryWait  = 2 * time.Second
)

// Options describe one download.
type Options struct {
	Name string // the system, for messages
	File string // the file name that the checksum file uses
	URLs []string
	// SHA256 is the expected checksum; "" = read it from SHA256URL.
	SHA256, SHA256URL string
	Out               string
	UserAgent         string
	HTTP              *http.Client
	Emitter           *protocol.Emitter
}

// Result is the `done` event.
type Result struct {
	Path     string `json:"path"`
	Bytes    int64  `json:"bytes"`
	SHA256   string `json:"sha256"`
	Verified bool   `json:"verified"`
}

// NewClient follows redirects to https addresses only. It has no time limit
// for a whole file; Fetch notices a connection that stalls.
func NewClient() *http.Client {
	return &http.Client{CheckRedirect: func(req *http.Request, via []*http.Request) error {
		if len(via) >= 5 {
			return errors.New("too many redirects")
		}
		if req.URL.Scheme != "https" {
			return fmt.Errorf("redirect to %s is not https", req.URL.Redacted())
		}
		return nil
	}}
}

// Fetch downloads the installer to o.Out. When it fails there is no file.
func Fetch(ctx context.Context, o Options) (Result, error) {
	out, err := filepath.Abs(o.Out)
	if err != nil {
		return Result{}, protocol.Wrap(protocol.KindUsage, err, "The image file location is not valid.")
	}
	d := &download{Options: o, hash: sha256.New()}
	d.Emitter.Progress(protocol.PhaseDownload, protocol.UnitBytes, 0, 0, "Downloading the installer")
	want := o.SHA256
	if want == "" {
		if want, err = d.projectSum(ctx); err != nil {
			return Result{}, d.failed(ctx, err)
		}
	}
	d.total = d.size(ctx)
	if err := engine.CheckFree(filepath.Dir(out), d.total); err != nil {
		return Result{}, err
	}
	f, err := os.Create(out)
	if err != nil {
		return Result{}, protocol.Wrap(protocol.KindStorage, err, "Could not save the installer. Check that the folder exists and can be written.")
	}
	d.out = f
	for _, link := range o.URLs {
		if err = d.part(ctx, link); err != nil {
			err = d.failed(ctx, err)
			break
		}
	}
	if err == nil {
		err = d.check(f, want)
	}
	if cerr := f.Close(); err == nil && cerr != nil {
		err = protocol.Wrap(protocol.KindStorage, cerr, "Could not save the installer. The disk may be full.")
	}
	if err != nil {
		_ = os.Remove(out)
		return Result{}, err
	}
	return Result{Path: out, Bytes: d.done, SHA256: want, Verified: true}, nil
}

type download struct {
	Options
	out         io.Writer
	hash        hash.Hash
	done, total int64
	reported    time.Time
}

// storageError is a local write that failed, not a download.
type storageError struct{ error }

func (d *download) failed(ctx context.Context, err error) error {
	var pe *protocol.Error
	var se storageError
	switch {
	case ctx.Err() != nil:
		return protocol.Cancelled
	case errors.As(err, &pe):
		return err
	case errors.As(err, &se):
		return protocol.Wrap(protocol.KindStorage, err, "Could not save the installer. The disk may be full.")
	}
	return protocol.Wrap(protocol.KindNetwork, err, fmt.Sprintf("Could not download the installer of %s. Check your internet connection and try again.", d.Name))
}

func (d *download) get(ctx context.Context, method, link string, from int64) (*http.Response, error) {
	req, err := http.NewRequestWithContext(ctx, method, link, nil)
	if err != nil {
		return nil, err
	}
	if d.UserAgent != "" {
		req.Header.Set("User-Agent", d.UserAgent)
	}
	if from > 0 {
		req.Header.Set("Range", fmt.Sprintf("bytes=%d-", from))
	}
	resp, err := d.HTTP.Do(req)
	if err != nil {
		return nil, err
	}
	if resp.StatusCode != http.StatusOK && (from == 0 || resp.StatusCode != http.StatusPartialContent) {
		resp.Body.Close()
		return nil, fmt.Errorf("%s: HTTP %d", link, resp.StatusCode)
	}
	return resp, nil
}

// projectSum reads the checksum of the file from the project's own list.
func (d *download) projectSum(ctx context.Context) (string, error) {
	ctx, cancel := context.WithTimeout(ctx, stallAfter)
	defer cancel()
	resp, err := d.get(ctx, http.MethodGet, d.SHA256URL, 0)
	if err != nil {
		return "", err
	}
	defer resp.Body.Close()
	b, err := io.ReadAll(io.LimitReader(resp.Body, maxSums))
	if err != nil {
		return "", err
	}
	sum := sumOf(b, d.File)
	if sum == "" {
		return "", &protocol.Error{Kind: protocol.KindVerifyMismatch, Err: fmt.Errorf("%s does not name %s", d.SHA256URL, d.File),
			Message: fmt.Sprintf("%s publishes no checksum for its installer, so the app cannot check it. Nothing was downloaded.", d.Name)}
	}
	return sum, nil
}

var sumRE = regexp.MustCompile(`^(?i)([0-9a-f]{64})(?:[ \t]+\*?(\S+))?[ \t\r]*$`)

// sumOf finds file in the output of sha256sum. A list that is one bare
// checksum is for the one file beside it.
func sumOf(list []byte, file string) string {
	var bare []string
	rows := 0
	sc := bufio.NewScanner(bytes.NewReader(list))
	for sc.Scan() {
		m := sumRE.FindStringSubmatch(sc.Text())
		if m == nil {
			continue
		}
		rows++
		if m[2] == "" {
			bare = append(bare, m[1])
		} else if path.Base(m[2]) == file {
			return strings.ToLower(m[1])
		}
	}
	if rows == 1 && len(bare) == 1 {
		return strings.ToLower(bare[0])
	}
	return ""
}

// size asks for the size of all parts; 0 when a server does not say.
func (d *download) size(ctx context.Context) int64 {
	ctx, cancel := context.WithTimeout(ctx, stallAfter)
	defer cancel()
	var total int64
	for _, link := range d.URLs {
		resp, err := d.get(ctx, http.MethodHead, link, 0)
		if err != nil {
			return 0
		}
		resp.Body.Close()
		if resp.ContentLength <= 0 {
			return 0
		}
		total += resp.ContentLength
	}
	return total
}

// part appends one file. After a break it asks for the rest only.
func (d *download) part(ctx context.Context, link string) error {
	var have int64
	for tries := 0; ; {
		n, err := d.stream(ctx, link, have)
		have += n
		if err == nil {
			return nil
		}
		var se storageError
		var pe *protocol.Error
		if ctx.Err() != nil || errors.As(err, &se) || errors.As(err, &pe) {
			return err
		}
		if tries++; n > 0 {
			tries = 1
		}
		if tries >= maxTries {
			return err
		}
		d.Emitter.Info("The download stopped (%v). Trying again.", err)
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(retryWait):
		}
	}
}

// stream copies link from byte `have` on and returns how many new bytes it
// kept.
func (d *download) stream(ctx context.Context, link string, have int64) (int64, error) {
	ctx, cancel := context.WithCancelCause(ctx)
	defer cancel(nil)
	stalled := time.AfterFunc(stallAfter, func() { cancel(errors.New("no data arrived")) })
	defer stalled.Stop()
	resp, err := d.get(ctx, http.MethodGet, link, have)
	if err != nil {
		return 0, err
	}
	defer resp.Body.Close()
	skip := int64(0)
	if resp.StatusCode == http.StatusOK {
		skip = have // the server sends the file from its start again
	} else if start := fmt.Sprintf("bytes %d-", have); !strings.HasPrefix(resp.Header.Get("Content-Range"), start) {
		return 0, fmt.Errorf("%s: the server sent another part of the file", link)
	}
	var kept int64
	buf := make([]byte, 1<<20)
	for {
		n, rerr := resp.Body.Read(buf)
		stalled.Reset(stallAfter)
		b := buf[:n]
		if drop := min(skip, int64(n)); drop > 0 {
			skip -= drop
			b = b[drop:]
		}
		if len(b) > 0 {
			if d.done+int64(len(b)) > maxBytes {
				return kept, protocol.Errorf(protocol.KindVerifyMismatch, "The installer of %s is much larger than an installer should be. Nothing was written.", d.Name)
			}
			if _, err := d.out.Write(b); err != nil {
				return kept, storageError{err}
			}
			d.hash.Write(b)
			kept += int64(len(b))
			d.done += int64(len(b))
			if time.Since(d.reported) >= progressEvery || d.done == d.total {
				d.Emitter.Progress(protocol.PhaseDownload, protocol.UnitBytes, d.done, max(d.total, 0), "Downloading the installer")
				d.reported = time.Now()
			}
		}
		if rerr == io.EOF {
			if skip > 0 {
				return kept, fmt.Errorf("%s: the file is shorter than before", link)
			}
			return kept, nil
		}
		if rerr != nil {
			if cause := context.Cause(ctx); cause != nil {
				rerr = cause
			}
			return kept, rerr
		}
	}
}

// check compares the whole file with the checksum, and looks for the boot
// record that a computer needs to start from a USB stick.
func (d *download) check(f io.ReaderAt, want string) error {
	if got := hex.EncodeToString(d.hash.Sum(nil)); got != want {
		return &protocol.Error{Kind: protocol.KindVerifyMismatch, Err: fmt.Errorf("sha256 %s, expected %s", got, want),
			Message: fmt.Sprintf("The download does not match the checksum that %s publishes, so the app deleted it. The project may have just replaced its installer. Try again in a few minutes.", d.Name)}
	}
	sig := make([]byte, 2)
	if _, err := f.ReadAt(sig, 510); err != nil || sig[0] != 0x55 || sig[1] != 0xaa {
		return &protocol.Error{Kind: protocol.KindVerifyMismatch, Err: errors.New("no boot record in the first sector"),
			Message: fmt.Sprintf("The file that %s publishes does not start a computer from a USB stick, so the app deleted it.", d.Name)}
	}
	return nil
}
