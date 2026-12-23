package main

import (
	"fmt"
	"os"
)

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

// writeVaultFile writes the vault to path. It restricts the file (restrict:
// SYSTEM and Administrators only) while it is still empty, so no other local
// user can read a secret in between.
func writeVaultFile(path string, vault map[string]any, restrict func(string) error) error {
	data, err := marshalJSON(vault)
	if err != nil {
		return err
	}
	if err := os.WriteFile(path, nil, 0o600); err != nil {
		return fmt.Errorf("write vault.json: %w", err)
	}
	if err := restrict(path); err != nil {
		// A plaintext disk passphrase never goes into a file that others may read.
		if _, secret := vault["luks_passphrase"]; secret {
			_ = os.Remove(path) // empty: a leftover holds no secret
			return fmt.Errorf("restrict vault.json; the disk passphrase was not saved: %w", err)
		}
		// Non-fatal for a password hash: the restriction is best-effort there.
		fmt.Fprintf(os.Stderr, "[wootc] warning: ACL restriction failed for vault.json: %v\n", err)
	}
	if err := os.WriteFile(path, data, 0o600); err != nil {
		return fmt.Errorf("write vault.json: %w", err)
	}
	return nil
}
