// Package movecatalog is catalog.json, built into tunaos-media-helper.
package movecatalog

import _ "embed"

// JSON is catalog/catalog.json.
//
//go:embed catalog.json
var JSON []byte
