package main

import "strings"

// The rules for the installed MSIX package (docs/msix.md). Windows and the
// Store add files to a package after native-package.json is written, and they
// may put conditional access rules on its folders. These functions only look
// at names. shell/Wootc.Shell.Native/ProtectedPackage.cs has the same rules:
// change both together.
const (
	storePackagesFolder = `\Program Files\WindowsApps`
	storePackagePrefix  = "EscapeHatch.EscapeHatch_"
	storePackageSuffix  = "__fjygz19jrdjsa"
)

// storeOwnedFiles are the only files that a Store package may hold without a
// record. A listed file skips the digest lookup and no other check.
var storeOwnedFiles = []string{
	"AppxManifest.xml",
	"AppxBlockMap.xml",
	"AppxSignature.p7x",
	"[Content_Types].xml",
	"AppxMetadata/CodeIntegrity.cat",
}

// asciiEqualFold does not use strings.EqualFold, which also folds letters
// outside ASCII that name another file on disk.
func asciiEqualFold(a, b string) bool {
	if len(a) != len(b) {
		return false
	}
	lower := func(c byte) byte {
		if 'A' <= c && c <= 'Z' {
			return c + 'a' - 'A'
		}
		return c
	}
	for i := 0; i < len(a); i++ {
		if lower(a[i]) != lower(b[i]) {
			return false
		}
	}
	return true
}

// isStorePackageDirectory reports whether a clean absolute path is the folder
// Windows installs this app's MSIX into. systemDrive is "C:", from Windows and
// never from the environment.
func isStorePackageDirectory(directory, systemDrive string) bool {
	parent := systemDrive + storePackagesFolder + `\`
	if len(systemDrive) != 2 || len(directory) <= len(parent) || !asciiEqualFold(directory[:len(parent)], parent) {
		return false
	}
	name := directory[len(parent):]
	return !strings.ContainsAny(name, `\/:`) &&
		len(name) > len(storePackagePrefix)+len(storePackageSuffix) &&
		asciiEqualFold(name[:len(storePackagePrefix)], storePackagePrefix) &&
		asciiEqualFold(name[len(name)-len(storePackageSuffix):], storePackageSuffix)
}

// mayBeUnrecorded reports whether the package in directory may hold the file
// relative (with forward slashes) without a record in native-package.json.
func mayBeUnrecorded(directory, systemDrive, relative string) bool {
	if !isStorePackageDirectory(directory, systemDrive) {
		return false
	}
	for _, name := range storeOwnedFiles {
		if relative == name {
			return true
		}
	}
	return false
}

// judgesConditionalRules reports whether a conditional allow rule on path
// counts as if its condition were always true. That holds for WindowsApps, the
// Store package in it and everything below the package. Everywhere else a
// conditional rule is refused.
func judgesConditionalRules(directory, path, systemDrive string) bool {
	if !isStorePackageDirectory(directory, systemDrive) {
		return false
	}
	return asciiEqualFold(path, systemDrive+storePackagesFolder) || asciiEqualFold(path, directory) ||
		len(path) > len(directory) && path[len(directory)] == '\\' && asciiEqualFold(path[:len(directory)], directory)
}
