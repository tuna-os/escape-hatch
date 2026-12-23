//go:build windows

package main

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"time"
	"unsafe"

	"golang.org/x/sys/windows"
)

var (
	procCreateProcessWithTokenW = windows.NewLazySystemDLL("advapi32.dll").NewProc("CreateProcessWithTokenW")
	procGetTickCount64          = windows.NewLazySystemDLL("kernel32.dll").NewProc("GetTickCount64")
)

// windowsStartTime is when this Windows start began.
func windowsStartTime() time.Time {
	ms, _, _ := procGetTickCount64.Call()
	return time.Now().Add(-time.Duration(ms) * time.Millisecond)
}

// nativeShellRecord returns the installed app beside a native package
// engine, and its hash. A headless engine has no app: it returns "", "".
func nativeShellRecord(enginePath string) (string, string) {
	if _, err := readNativePackage(enginePath); err != nil {
		return "", ""
	}
	shell := filepath.Join(filepath.Dir(enginePath), logonShellName)
	h, err := hashFile(shell)
	if err != nil {
		return "", ""
	}
	return shell, h
}

// openAppAtLogon is the Windows logon task's part of #276.
func openAppAtLogon() (string, error) {
	// The task runs at the highest level of the account that signs in. An
	// administrator's is elevated and reads armed.json. A standard account's
	// is not: it reads the logon status the startup task wrote for it.
	if !windows.GetCurrentProcessToken().IsElevated() {
		return openAppForFirstBoot(personLogonEnv())
	}
	return openAppForFirstBoot(logonEnv{
		readArmed: func() (ArmedState, error) {
			armed, err := readArmedJSON()
			if err == nil && armed.StorageDrive != "" {
				setStorageDrive(armed.StorageDrive)
			}
			return armed, err
		},
		readArmedNow: readArmedJSON,
		readVerdict: func() (RecoveryVerdict, time.Time, error) {
			info, err := os.Stat(verdictPath())
			if err != nil {
				return RecoveryVerdict{}, time.Time{}, err
			}
			v, err := readRecoveryVerdict()
			return v, info.ModTime(), err
		},
		bootTime: windowsStartTime(),
		now:      time.Now,
		sleep:    time.Sleep,
		hash:     hashFile,
		running:  shellRunningInThisSession,
		open:     startUnelevated,
		record: func(r LogonOpenRecord) error {
			return marshalJSONToFile(logonOpenRecordPath(), r)
		},
	})
}

// shellRunningInThisSession is true when the app at path is already open in
// this Windows session.
func shellRunningInThisSession(path string) bool {
	var session uint32
	if windows.ProcessIdToSessionId(windows.GetCurrentProcessId(), &session) != nil {
		return false
	}
	snap, err := windows.CreateToolhelp32Snapshot(windows.TH32CS_SNAPPROCESS, 0)
	if err != nil {
		return false
	}
	defer windows.CloseHandle(snap)
	var entry windows.ProcessEntry32
	entry.Size = uint32(unsafe.Sizeof(entry))
	for err = windows.Process32First(snap, &entry); err == nil; err = windows.Process32Next(snap, &entry) {
		if !strings.EqualFold(windows.UTF16ToString(entry.ExeFile[:]), logonShellName) {
			continue
		}
		var other uint32
		if windows.ProcessIdToSessionId(entry.ProcessID, &other) != nil || other != session {
			continue
		}
		h, err := windows.OpenProcess(windows.PROCESS_QUERY_LIMITED_INFORMATION, false, entry.ProcessID)
		if err != nil {
			continue
		}
		buf := make([]uint16, windows.MAX_LONG_PATH)
		n := uint32(len(buf))
		err = windows.QueryFullProcessImageName(h, 0, &buf[0], &n)
		windows.CloseHandle(h)
		if err == nil && strings.EqualFold(filepath.Clean(windows.UTF16ToString(buf[:n])), filepath.Clean(path)) {
			return true
		}
	}
	return false
}

// startUnelevated opens path as the logged-on user without elevation. The
// logon task runs at the highest level, so an administrator's task is
// elevated; the app must not be. The app takes the token of the Windows
// desktop (Explorer) in this session, which is the same user's unelevated
// token. The desktop can start after the task, so this waits for it.
func startUnelevated(path string) (uint32, error) {
	self := windows.GetCurrentProcessToken()
	if !self.IsElevated() {
		return startWithToken(0, path)
	}
	selfUser, err := self.GetTokenUser()
	if err != nil {
		return 0, err
	}
	deadline := time.Now().Add(2 * time.Minute)
	for {
		token, err := desktopToken(selfUser.User.Sid)
		if err == nil {
			defer token.Close()
			return startWithToken(token, path)
		}
		if time.Now().After(deadline) {
			return 0, err
		}
		time.Sleep(2 * time.Second)
	}
}

// desktopToken returns a primary token copied from the process that owns
// the desktop window, after it checks that the process belongs to user.
func desktopToken(user *windows.SID) (windows.Token, error) {
	hwnd := windows.GetShellWindow()
	if hwnd == 0 {
		return 0, fmt.Errorf("the Windows desktop has not started")
	}
	var pid uint32
	if _, err := windows.GetWindowThreadProcessId(hwnd, &pid); err != nil {
		return 0, err
	}
	proc, err := windows.OpenProcess(windows.PROCESS_QUERY_LIMITED_INFORMATION, false, pid)
	if err != nil {
		return 0, err
	}
	defer windows.CloseHandle(proc)
	var shellToken windows.Token
	if err := windows.OpenProcessToken(proc, windows.TOKEN_DUPLICATE|windows.TOKEN_QUERY, &shellToken); err != nil {
		return 0, err
	}
	defer shellToken.Close()
	owner, err := shellToken.GetTokenUser()
	if err != nil {
		return 0, err
	}
	if !windows.EqualSid(owner.User.Sid, user) {
		return 0, fmt.Errorf("the Windows desktop belongs to a different user")
	}
	if shellToken.IsElevated() {
		return 0, fmt.Errorf("the Windows desktop runs elevated")
	}
	var primary windows.Token
	access := uint32(windows.TOKEN_QUERY | windows.TOKEN_DUPLICATE | windows.TOKEN_ASSIGN_PRIMARY | windows.TOKEN_ADJUST_DEFAULT | windows.TOKEN_ADJUST_SESSIONID)
	if err := windows.DuplicateTokenEx(shellToken, access, nil, windows.SecurityImpersonation, windows.TokenPrimary, &primary); err != nil {
		return 0, err
	}
	return primary, nil
}

// startWithToken starts path in its own folder. A zero token starts it
// with this process's token.
func startWithToken(token windows.Token, path string) (uint32, error) {
	app, err := windows.UTF16PtrFromString(path)
	if err != nil {
		return 0, err
	}
	line, err := windows.UTF16PtrFromString(windows.EscapeArg(path))
	if err != nil {
		return 0, err
	}
	dir, err := windows.UTF16PtrFromString(filepath.Dir(path))
	if err != nil {
		return 0, err
	}
	desktop, err := windows.UTF16PtrFromString(`winsta0\default`)
	if err != nil {
		return 0, err
	}
	var startup windows.StartupInfo
	startup.Cb = uint32(unsafe.Sizeof(startup))
	startup.Desktop = desktop // the signed-in user's desktop
	var info windows.ProcessInformation
	if token == 0 {
		err = windows.CreateProcess(app, line, nil, nil, false, 0, nil, dir, &startup, &info)
	} else {
		var env *uint16
		if err := windows.CreateEnvironmentBlock(&env, token, false); err != nil {
			return 0, err
		}
		defer windows.DestroyEnvironmentBlock(env)
		r, _, callErr := procCreateProcessWithTokenW.Call(uintptr(token), 0,
			uintptr(unsafe.Pointer(app)), uintptr(unsafe.Pointer(line)),
			uintptr(windows.CREATE_UNICODE_ENVIRONMENT), uintptr(unsafe.Pointer(env)),
			uintptr(unsafe.Pointer(dir)), uintptr(unsafe.Pointer(&startup)), uintptr(unsafe.Pointer(&info)))
		if r == 0 {
			err = callErr
		}
	}
	if err != nil {
		return 0, err
	}
	windows.CloseHandle(info.Thread)
	windows.CloseHandle(info.Process)
	return info.ProcessId, nil
}

// personLogonEnv is the logon decision for a standard account. The
// status file stands in for armed.json and the verdict; the decision
// (openAppForFirstBoot) is the same one an administrator's task takes. A
// status the account may not read is the same as none.
func personLogonEnv() logonEnv {
	bootTime := windowsStartTime()
	read := func() (ArmedState, RecoveryVerdict, time.Time, error) {
		status, err := readLogonStatusAsPerson()
		if err != nil {
			return ArmedState{}, RecoveryVerdict{}, time.Time{}, err
		}
		return logonInputsFromStatus(status)
	}
	return logonEnv{
		readArmed: func() (ArmedState, error) {
			// The startup task may not have written this start's status
			// yet: wait for it as for the verdict.
			deadline := time.Now().Add(logonVerdictWait)
			for {
				armed, _, _, err := read()
				if err == nil || !os.IsNotExist(err) || !time.Now().Before(deadline) {
					return armed, err
				}
				time.Sleep(5 * time.Second)
			}
		},
		readArmedNow: func() (ArmedState, error) {
			armed, _, _, err := read()
			return armed, err
		},
		readVerdict: func() (RecoveryVerdict, time.Time, error) {
			_, verdict, written, err := read()
			return verdict, written, err
		},
		bootTime: bootTime,
		now:      time.Now,
		sleep:    time.Sleep,
		hash:     hashFile,
		running:  shellRunningInThisSession,
		open:     startUnelevated,
		record: func(r LogonOpenRecord) error {
			path, err := personLogonOpenRecordPath()
			if err != nil {
				return err
			}
			if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
				return err
			}
			return marshalJSONToFile(path, r)
		},
	}
}
