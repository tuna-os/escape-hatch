package main

import (
	"encoding/json"
	"os"
	"path/filepath"
	"reflect"
	"regexp"
	"sort"
	"strings"
	"testing"
)

// The shell's configuration decoder (NativeConfigurationProtocol.Validate)
// requires every field of the generated DTO to be on the wire, except the
// Image fields in its OptionalImageFields set. A field the engine marks
// `omitempty` is absent whenever it is zero, so every such field in the
// snapshot must be in that set, or the shell refuses the whole configuration
// ("rpc-configuration-decode; Failure:protocol"). minDiskGiB did that on
// #280 before the set named it (check run 49986621344).
func TestNativeConfigurationOmitemptyFieldsAreOptionalInTheShell(t *testing.T) {
	src, err := os.ReadFile(filepath.Join("..", "shell", "Wootc.Shell.Native", "NativeConfigurationProtocol.cs"))
	if err != nil {
		t.Fatal(err)
	}
	m := regexp.MustCompile(`OptionalImageFields = new\(StringComparer\.Ordinal\) \{([^}]*)\}`).FindSubmatch(src)
	if m == nil {
		t.Fatal("NativeConfigurationProtocol.cs no longer defines OptionalImageFields")
	}
	var optional []string
	for _, q := range regexp.MustCompile(`"([^"]+)"`).FindAllSubmatch(m[1], -1) {
		optional = append(optional, string(q[1]))
	}
	sort.Strings(optional)

	omitempty := map[string][]string{}
	seen := map[reflect.Type]bool{}
	var walk func(reflect.Type)
	walk = func(t reflect.Type) {
		for t.Kind() == reflect.Pointer || t.Kind() == reflect.Slice || t.Kind() == reflect.Array || t.Kind() == reflect.Map {
			t = t.Elem()
		}
		if t.Kind() != reflect.Struct || seen[t] {
			return
		}
		seen[t] = true
		for i := 0; i < t.NumField(); i++ {
			f := t.Field(i)
			tag := f.Tag.Get("json")
			if !f.IsExported() || tag == "-" {
				continue
			}
			name, opts, _ := strings.Cut(tag, ",")
			if strings.Contains(","+opts+",", ",omitempty,") {
				omitempty[t.Name()] = append(omitempty[t.Name()], name)
			}
			walk(f.Type)
		}
	}
	walk(reflect.TypeOf(NativeConfigurationSnapshot{}))

	for typ, fields := range omitempty {
		if typ != "Image" {
			t.Errorf("%s has omitempty fields %v that the shell's decoder requires on the wire", typ, fields)
		}
	}
	got := append([]string(nil), omitempty["Image"]...)
	sort.Strings(got)
	if !reflect.DeepEqual(got, optional) {
		t.Errorf("Image omitempty fields %v, shell OptionalImageFields %v: they must be the same set", got, optional)
	}
}

// Every embedded catalog image, as the engine serialises it, carries only
// fields the shell's Image DTO knows, and lacks only optional ones.
func TestEmbeddedCatalogImagesSerialiseToTheShellImageShape(t *testing.T) {
	want := map[string]bool{}
	for i := 0; i < reflect.TypeOf(Image{}).NumField(); i++ {
		name, _, _ := strings.Cut(reflect.TypeOf(Image{}).Field(i).Tag.Get("json"), ",")
		want[name] = true
	}
	optional := map[string]bool{"mokEnroll": true, "distinguisher": true, "minDiskGiB": true, "logo": true, "logoDark": true, "color": true, "listing": true}
	withMin := 0
	for _, img := range embeddedCatalog {
		raw, err := json.Marshal(img)
		if err != nil {
			t.Fatal(err)
		}
		var fields map[string]json.RawMessage
		if err := json.Unmarshal(raw, &fields); err != nil {
			t.Fatal(err)
		}
		for name := range fields {
			if !want[name] {
				t.Errorf("%s: serialised field %q is not in the Image DTO", img.ID, name)
			}
		}
		for name := range want {
			if _, ok := fields[name]; !ok && !optional[name] {
				t.Errorf("%s: required field %q is absent on the wire", img.ID, name)
			}
		}
		if _, ok := fields["minDiskGiB"]; ok {
			withMin++
		}
	}
	if withMin == 0 || withMin == len(embeddedCatalog) {
		t.Errorf("%d of %d catalog images carry minDiskGiB; the wire needs both cases covered", withMin, len(embeddedCatalog))
	}
}
