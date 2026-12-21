package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"syscall"
)

// rwGames is where wootc-games-overlay keeps the adopted games of a home,
// one folder with a state.json for each game (#79).
const rwGames = ".local/share/wootc/games"

// noSuchPath reports that a path is not there: also when a parent of it is a
// plain file. Any other error means "could not look".
func noSuchPath(err error) bool {
	return errors.Is(err, fs.ErrNotExist) || errors.Is(err, syscall.ENOTDIR)
}

// gamesOnWindows names each adopted game without a native copy, and each
// home that could not be searched. The base files of such a game are only on
// the Windows drive. Its overlay has a device number of its own, so
// bridgedFrom does not see it. wootc-go-native:adopted_games_not_native
// applies the same rule for `check` and `migrate --reclaim`.
func (r *removeWindows) gamesOnWindows() []string {
	var out []string
	var seen []os.FileInfo
	for _, base := range []string{"/var/home", "/home"} {
		homes, err := os.ReadDir(r.p(base))
		if err != nil {
			if !noSuchPath(err) {
				out = append(out, fmt.Sprintf("the games in %s cannot be checked (%v)", base, err))
			}
			continue
		}
	next:
		for _, h := range homes {
			home := filepath.Join(r.p(base), h.Name())
			// /home is often a link to /var/home: look at each home once.
			if fi, err := os.Stat(home); err == nil {
				for _, s := range seen {
					if os.SameFile(s, fi) {
						continue next
					}
				}
				seen = append(seen, fi)
			}
			out = append(out, homeGamesOnWindows(home, h.Name())...)
		}
	}
	return out
}

func homeGamesOnWindows(home, user string) []string {
	games, err := os.ReadDir(filepath.Join(home, rwGames))
	if err != nil {
		if noSuchPath(err) {
			return nil
		}
		return []string{fmt.Sprintf("the games of %s cannot be checked (%v)", user, err)}
	}
	var out []string
	for _, g := range games {
		dir := filepath.Join(home, rwGames, g.Name())
		title, native, err := gameState(filepath.Join(dir, "state.json"))
		if err != nil {
			if !noSuchPath(err) { // without a state the game is not adopted
				out = append(out, fmt.Sprintf("the game %q of %s cannot be checked (%v)", g.Name(), user, err))
			}
			continue
		}
		if title == "" {
			title = g.Name()
		}
		// The person can delete native/, and a link there can point at the
		// Windows drive: only a real folder counts.
		if fi, err := os.Lstat(filepath.Join(dir, "native")); !native || err != nil || !fi.IsDir() {
			out = append(out, fmt.Sprintf("%q of %s has no copy in Linux", title, user))
		}
	}
	return out
}

func gameState(path string) (title string, native bool, err error) {
	// The file belongs to a user: a FIFO there must not hold up the boot.
	fi, err := os.Lstat(path)
	if err != nil {
		return "", false, err
	}
	if !fi.Mode().IsRegular() {
		return "", false, errors.New("state.json is not a file")
	}
	data, err := os.ReadFile(path)
	if err != nil {
		return "", false, err
	}
	var s struct {
		Title    string  `json:"title"`
		NativeAt float64 `json:"nativeAt"`
	}
	if err := json.Unmarshal(data, &s); err != nil {
		return "", false, err
	}
	return s.Title, s.NativeAt > 0, nil
}

// gamesReason is why the adopted games keep Windows, or "" when none does.
func (r *removeWindows) gamesReason() string {
	left := r.gamesOnWindows()
	if len(left) == 0 {
		return ""
	}
	return "games still need the Windows drive: " + strings.Join(left, ", ") +
		"; copy them with `sudo wootc-games-overlay native <user>`, or delete their folders in ~/" + rwGames + " to give them up"
}

// refuseForGames stops a removal that already started: a game can be adopted,
// or its copy deleted, after the confirmation.
func (r *removeWindows) refuseForGames() error {
	if why := r.gamesReason(); why != "" {
		return refuse("%s", why)
	}
	return nil
}
