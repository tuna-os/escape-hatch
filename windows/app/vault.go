package main

// vaultAccount is the part of vault.json that comes from the plan: the account,
// the image and, for passphrase encryption, the disk passphrase.
func vaultAccount(cfg InstallConfig, passwordHash, fullName string) map[string]any {
	vault := map[string]any{
		"username":      cfg.Username,
		"hostname":      cfg.Hostname,
		"image":         cfg.ImageRef,
		"password_hash": passwordHash,
		// The deployer names the Phase-2 boot menu entry after this, so a
		// Bazzite install boots "Bazzite", not another product's name.
		"distro_name": effectiveBranding().Name,
		// The account's Windows full name, sanitised for GECOS, "" when
		// Windows has none. Collected here, on every install path, not in
		// the opt-in Windows-Style Mode slurp: the person's name is part of
		// the account, like the username. The deployer passes it to
		// fisherman as user.fullname (useradd --comment).
		"full_name": fullName,
	}
	// Plaintext, because the deployer needs it to format and open the disk.
	// The vault is its only way there: never the kernel command line (#604).
	if cfg.Encryption == "luks-passphrase" {
		vault["luks_passphrase"] = cfg.LuksPassphrase
	}
	return vault
}
