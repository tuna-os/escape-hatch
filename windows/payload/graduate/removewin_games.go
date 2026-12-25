package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"syscall"
)

// rwGames is where wootc-games-overlay keeps the adopted games of a home,
// one folder with a state.json for each game (#79).
const rwGames = ".local/share/wootc/games"

// gameID is IDENTIFIER of wootc_games_overlay.py. A user names the folders: no
// other name may go into a command that the person pastes.
var gameID = regexp.MustCompile(`^[a-z0-9][a-z0-9-]*$`)

// noSuchPath reports that a path is not there: also when a parent of it is a
// plain file. Any other error means "could not look".
func noSuchPath(err error) bool {
	return errors.Is(err, fs.ErrNotExist) || errors.Is(err, syscall.ENOTDIR)
}

// deadLink reports that path is missing below home because a link on the way
// to it leads nowhere, for example to a disk that is not mounted. Then the
// games were moved, not given up.
func deadLink(home, path string) bool {
	rel, err := filepath.Rel(home, path)
	if err != nil {
		return false
	}
	part := home
	for _, name := range strings.Split(rel, string(filepath.Separator)) {
		part = filepath.Join(part, name)
		if fi, err := os.Lstat(part); err != nil {
			return false
		} else if fi.Mode()&fs.ModeSymlink != 0 {
			if _, err := os.Stat(part); err != nil {
				return true
			}
		}
	}
	return false
}

// gamesOnWindows names each adopted game without a native copy, and each
// home that could not be searched. The base files of such a game are only on
// the Windows drive. Its overlay has a device number of its own, so
// bridgedFrom does not see it. wootc-go-native:adopted_games_not_native
// applies the same rule for `check` and `migrate --reclaim`. steps: add to each
// game what must be done before Copy to Linux can copy it.
func (r *removeWindows) gamesOnWindows(steps bool) []string {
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
			out = append(out, homeGamesOnWindows(home, h.Name(), steps)...)
		}
	}
	return out
}

func homeGamesOnWindows(home, user string, steps bool) []string {
	games, err := os.ReadDir(filepath.Join(home, rwGames))
	if err != nil {
		if noSuchPath(err) && !deadLink(home, filepath.Join(home, rwGames)) {
			return nil
		}
		return []string{fmt.Sprintf("the games of %s cannot be checked (%v)", user, err)}
	}
	var out []string
	for _, g := range games {
		dir := filepath.Join(home, rwGames, g.Name())
		title, status, native, err := gameState(filepath.Join(dir, "state.json"))
		if err != nil {
			if !noSuchPath(err) || deadLink(home, dir) { // without a state the game is not adopted
				cause := err.Error()
				if !gameID.MatchString(g.Name()) {
					cause = strconv.Quote(cause) // it holds the folder name
				}
				why := fmt.Sprintf("the game %q of %s cannot be checked (%s)", g.Name(), user, cause)
				// A damaged record can be reset. A reset does not repair access or a link.
				if steps && !noSuchPath(err) && !errors.Is(err, fs.ErrPermission) {
					why += resetSteps("", user, g.Name())
				}
				out = append(out, why)
			}
			continue
		}
		if title == "" {
			title = g.Name()
		}
		// The person can delete native/, and a link there can point at the
		// Windows drive: only a real folder counts.
		if fi, err := os.Lstat(filepath.Join(dir, "native")); !native || err != nil || !fi.IsDir() {
			id := g.Name()
			if !gameID.MatchString(id) {
				id = strconv.Quote(id)
			}
			why := fmt.Sprintf("%q (%s) of %s has no copy in Linux", title, id, user)
			// Copy to Linux copies only a "ready" game with a game-id.
			if steps && (status != "ready" || !gameID.MatchString(g.Name())) {
				why += resetSteps(status, user, g.Name())
			}
			out = append(out, why)
		}
	}
	return out
}

// resetSteps is what makes a game with this status ready for the copy again.
// Your Games cannot do it (#79): a reset game has no button there at all. The
// commands work only while the game is still in the list of Windows games.
func resetSteps(status, user, id string) string {
	if !gameID.MatchString(id) {
		return " (its folder name is not a game-id, so it cannot be copied: move the folder out of ~/" + rwGames +
			", or delete it to give the game up)"
	}
	reset := ""
	if status != "fresh" { // "fresh": already reset
		reset = fmt.Sprintf("`sudo wootc-games-overlay umount %s`, then `sudo wootc-games-overlay fresh %s %s`, then ", user, user, id)
	}
	return fmt.Sprintf(" (if Windows still has this game and it can run on Linux, run %s`sudo wootc-games-overlay prepare %s %s`, "+
		"then press Copy to Linux in Your Games; if not, install it again in Windows or delete its folder)", reset, user, id)
}

func gameState(path string) (title, status string, native bool, err error) {
	// The file belongs to a user: a FIFO there must not hold up the boot.
	fi, err := os.Lstat(path)
	if err != nil {
		return "", "", false, err
	}
	if !fi.Mode().IsRegular() {
		return "", "", false, errors.New("state.json is not a file")
	}
	data, err := os.ReadFile(path)
	if err != nil {
		return "", "", false, err
	}
	var s struct {
		Title    string  `json:"title"`
		Status   string  `json:"status"`
		NativeAt float64 `json:"nativeAt"`
	}
	if err := json.Unmarshal(data, &s); err != nil {
		return "", "", false, err
	}
	return s.Title, s.Status, s.NativeAt > 0, nil
}

// gamesReason is why the adopted games keep Windows, or "" when none does.
// The copy reads the Windows drive: it is advised only while that is open.
func (r *removeWindows) gamesReason(driveOpen bool) string {
	left := r.gamesOnWindows(driveOpen)
	if len(left) == 0 {
		return ""
	}
	why := "games still need the Windows drive: " + strings.Join(left, ", ")
	giveUp := "delete their folders in ~/" + rwGames + " to give them up"
	if !driveOpen {
		return why + "; the Windows drive is not open in Linux on this start, so they cannot be copied now. " +
			"Windows stays on the disk. To continue, " + giveUp
	}
	return why + "; close the games and launchers, sign in as each user named here, open Your Games and press Copy to Linux, or " + giveUp +
		". If Your Games says that it cannot reset or repair a game, and Windows still has that game, run " +
		"`sudo wootc-games-overlay umount <user>`, `sudo wootc-games-overlay fresh <user> <game-id>` and " +
		"`sudo wootc-games-overlay prepare <user> <game-id>`, " +
		"then press Copy to Linux again; the game-id is in brackets after the title"
}

// refuseForGames stops a removal that already started: a game can be adopted,
// or its copy deleted, after the confirmation.
func (r *removeWindows) refuseForGames(driveOpen bool) error {
	if why := r.gamesReason(driveOpen); why != "" {
		return refuse("%s", why)
	}
	return nil
}
