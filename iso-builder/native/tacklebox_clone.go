package main

// tackleboxRef is the tacklebox commit that the macOS helper VM and WSL2 build.
// It is a commit SHA, not a branch: a moving branch would run whatever upstream
// pushed last (tuna-os/iso-builder#115).
const tackleboxRef = "abd698c1f643ae7890a9f4d8ce3cd6ea49fb7f71"

// tackleboxCloneScript fetches ref by SHA, because `git clone --branch` accepts
// only branch and tag names. The script ends inside the checkout.
func tackleboxCloneScript(ref, repository string) string {
	return `set -e
git init tacklebox
cd tacklebox
git remote add origin ` + shellQuote(repository) + `
git fetch --depth 1 origin ` + shellQuote(ref) + `
git checkout FETCH_HEAD
`
}
