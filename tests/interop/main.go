package main

import (
	"archive/zip"
	"bytes"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"

	"github.com/theupdateframework/go-tuf/v2/metadata/trustedmetadata"
)

func must[T any](value T, err error) T {
	if err != nil {
		panic(err)
	}
	return value
}

func check(ok bool) {
	if !ok {
		panic("invalid vector")
	}
}

func main() {
	read := func(path string) []byte { return must(os.ReadFile(filepath.Join(os.Args[2], path))) }
	t := must(trustedmetadata.New(must(os.ReadFile(os.Args[1]))))
	must(t.UpdateTimestamp(read("metadata/timestamp.json")))
	must(t.UpdateSnapshot(read("metadata/snapshot.json"), false))
	targets := must(t.UpdateTargets(read("metadata/targets.json")))
	data := read("targets/index.json")
	check(targets.Signed.Targets["index.json"].VerifyLengthHashes(data) == nil)
	var index struct {
		Revision int
		Catalog struct{ Path, SHA256 string }
	}
	check(json.Unmarshal(data, &index) == nil && index.Revision == 1 && index.Catalog.Path == "snapshots/1/catalog.json")
	data = read(index.Catalog.Path)
	check(fmt.Sprintf("%x", sha256.Sum256(data)) == index.Catalog.SHA256)
	var catalog struct {
		Mods []struct {
			Loader, PluginID string
			Latest struct{ SHA256, Version string }
		}
	}
	check(json.Unmarshal(data, &catalog) == nil && len(catalog.Mods) == 2)
	for _, m := range catalog.Mods {
		h := m.Latest.SHA256
		b := read("blobs/sha256/" + h[:2] + "/" + h + ".zip")
		check(fmt.Sprintf("%x", sha256.Sum256(b)) == h)
		z := must(zip.NewReader(bytes.NewReader(b), int64(len(b))))
		name := "mods/" + m.PluginID + "/mod.json"
		if m.Loader == "dfl" {
			name = "dfl/plugins/" + m.PluginID + "/plugin.json"
		}
		file := must(z.Open(name))
		var native struct{ ID, Version string }
		check(json.NewDecoder(file).Decode(&native) == nil)
		file.Close()
		check(native.ID == m.PluginID && "v"+strings.TrimPrefix(native.Version, "v") == m.Latest.Version)
	}
}
