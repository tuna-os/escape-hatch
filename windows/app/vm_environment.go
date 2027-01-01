package main

// vmEnvironment is the whole environment of a QEMU that the app starts. The
// first three arguments come from the Windows API, never from the caller's
// environment.
func vmEnvironment(systemDrive, windowsDir, systemDir, runtimeDir, tempDir string) []string {
	return []string{"SystemDrive=" + systemDrive, "SystemRoot=" + windowsDir, "WINDIR=" + windowsDir, "PATH=" + runtimeDir + ";" + systemDir, "TEMP=" + tempDir, "TMP=" + tempDir, "HOME=" + tempDir, "USERPROFILE=" + tempDir, "APPDATA=" + tempDir, "LOCALAPPDATA=" + tempDir}
}
