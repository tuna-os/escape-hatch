<!-- Generated from data-contract.json by scripts/data-contract.mjs. Do not edit. -->
# What is carried across

This page is the contract for what a move keeps. Other pages and apps must not claim more than it does.

- **Carried**: a recorded fixture run checked it. The run proves only the cell that the note describes.
- **Not carried**: the move does not bring it. Keep your own copy.
- **Unproven**: no recorded run checked it. Do not count on it.

If a fixture fails, change its cell to unproven until it passes again. All runs are in VMs. No cell is proven on real hardware.

To change a cell, edit [`data-contract.json`](data-contract.json) and run `node scripts/data-contract.mjs`.

| Data | Windows, keep | Windows, replace | Linux, keep | Linux, replace | macOS, USB stick | macOS, beside |
| --- | --- | --- | --- | --- | --- | --- |
| Files | Carried | Carried | Carried | Unproven | Unproven | Unproven |
| User account | Carried | Unproven | Carried | Unproven | Unproven | Unproven |
| Your old password | Not carried | Not carried | Carried | Unproven | Not carried | Not carried |
| Wi-Fi networks | Carried | Unproven | Carried | Unproven | Unproven | Unproven |
| Wallpaper | Carried | Unproven | Unproven | Unproven | Unproven | Unproven |
| Browser data | Unproven | Unproven | Unproven | Unproven | Unproven | Unproven |
| Apps | Carried | Not carried | Unproven | Unproven | Unproven | Unproven |
| Dotfiles | Carried | Unproven | Carried | Unproven | Unproven | Unproven |
| SSH keys | Carried | Unproven | Unproven | Unproven | Unproven | Unproven |

## Login after the first boot

| Path | Outcome | Password | Evidence |
| --- | --- | --- | --- |
| Windows, keep | Proven | The password that you set in the app. A wrong one is refused. | [44911373316](https://github.com/tuna-os/wootc/actions/runs/44911373316) (2026-11-21), `def check_account` in [`windows/tests/e2e/migration-check.py`](../windows/tests/e2e/migration-check.py) |
| Windows, replace | Unproven | The password that you set in the app. No login was checked after the removal. |  |
| Linux, keep | Unproven | Your old password. The hash is unchanged, but no login was typed. |  |
| Linux, replace | Unproven | Your old password. |  |
| macOS, USB stick | Unproven | The password that you set in the app. |  |
| macOS, beside | Unproven | The password that you set in the app. |  |

## Windows, keep

Evidence is for bluefin:stable with Windows still installed. Other images are unproven.

| Data | Status | Note | Evidence |
| --- | --- | --- | --- |
| Files | Carried | Documents, Desktop, Pictures, Downloads, Music and Videos. They are shared with Windows, not copied. With BitLocker, only a copy of Documents, and this run did not check it. | [44911373316](https://github.com/tuna-os/wootc/actions/runs/44911373316) (2026-11-21), `"folders"` in [`windows/tests/e2e/migration-check.py`](../windows/tests/e2e/migration-check.py) |
| User account | Carried | A new administrator account with your name and full name. | [44911373316](https://github.com/tuna-os/wootc/actions/runs/44911373316) (2026-11-21), `"account-fullname"` in [`windows/tests/e2e/migration-check.py`](../windows/tests/e2e/migration-check.py) |
| Your old password | Not carried | You set a new password in the app. |  |
| Wi-Fi networks | Carried | Personal networks. Enterprise networks are not carried. The VM has no radio: the fixture planted the Windows exports, and no connection was tried. | [44911373316](https://github.com/tuna-os/wootc/actions/runs/44911373316) (2026-11-21), `"wifi"` in [`windows/tests/e2e/migration-check.py`](../windows/tests/e2e/migration-check.py) |
| Wallpaper | Carried | The current wallpaper, only with Windows-Style Mode on. Other wallpapers that you added are unproven. | [44911373316](https://github.com/tuna-os/wootc/actions/runs/44911373316) (2026-11-21), `"look-applied"` in [`windows/tests/e2e/migration-check.py`](../windows/tests/e2e/migration-check.py) |
| Browser data | Unproven | The fixture checked bookmarks and history after it ran the importer itself. No run checked the import at first start. |  |
| Apps | Carried | Linux apps that you confirm, from Flathub. Windows programs and most of their settings are not carried. | [44911373316](https://github.com/tuna-os/wootc/actions/runs/44911373316) (2026-11-21), `"apps-flatpak-install"` in [`windows/tests/e2e/migration-check.py`](../windows/tests/e2e/migration-check.py) |
| Dotfiles | Carried | Only your Git name, email, signature key and default branch from .gitconfig. | [44911373316](https://github.com/tuna-os/wootc/actions/runs/44911373316) (2026-11-21), `"dev-git"` in [`windows/tests/e2e/migration-check.py`](../windows/tests/e2e/migration-check.py) |
| SSH keys | Carried | Public keys, config and known hosts. Private keys are not carried: they stay on Windows. | [44911373316](https://github.com/tuna-os/wootc/actions/runs/44911373316) (2026-11-21), `"dev-ssh"` in [`windows/tests/e2e/migration-check.py`](../windows/tests/e2e/migration-check.py) |

## Windows, replace

Linux moves to its own partitions, and you later remove Windows from Linux.

| Data | Status | Note | Evidence |
| --- | --- | --- | --- |
| Files | Carried | One file in Documents, on yellowfin:gnome with C: not encrypted. Other folders are unproven. | [49196929194](https://github.com/tuna-os/escape-hatch/actions/runs/49196929194) (2026-12-14), `windows-removed-files` in [`windows/tests/e2e/lib/remove-windows.sh`](../windows/tests/e2e/lib/remove-windows.sh) |
| User account | Unproven |  |  |
| Your old password | Not carried | You set a new password in the app. |  |
| Wi-Fi networks | Unproven |  |  |
| Wallpaper | Unproven |  |  |
| Browser data | Unproven |  |  |
| Apps | Not carried | Windows programs are removed with Windows. |  |
| Dotfiles | Unproven |  |  |
| SSH keys | Unproven | Private keys are not copied to Linux. Removing Windows deletes them: copy them first. |  |

## Linux, keep

Evidence is for Bluefin to Dakota (btrfs on LUKS), where the old system stays for rollback. Other routes are unproven.

| Data | Status | Note | Evidence |
| --- | --- | --- | --- |
| Files | Carried | Files in /home stay in place. | [51034481926](https://github.com/tuna-os/escape-hatch/actions/runs/51034481926) (2026-12-22), `HOME_DATA` in [`bootc-migrate/tests/run-e2e.sh`](../bootc-migrate/tests/run-e2e.sh) |
| User account | Carried | The same accounts, user ids and administrator groups. | [51034481926](https://github.com/tuna-os/escape-hatch/actions/runs/51034481926) (2026-12-22), `admin_uid` in [`bootc-migrate/tests/lived-in.sh`](../bootc-migrate/tests/lived-in.sh) |
| Your old password | Carried | The stored password hash does not change. | [51034481926](https://github.com/tuna-os/escape-hatch/actions/runs/51034481926) (2026-12-22), `admin_hash` in [`bootc-migrate/tests/lived-in.sh`](../bootc-migrate/tests/lived-in.sh) |
| Wi-Fi networks | Carried | Saved Wi-Fi and VPN profiles stay. No connection was tried. | [51034481926](https://github.com/tuna-os/escape-hatch/actions/runs/51034481926) (2026-12-22), `nm_profiles` in [`bootc-migrate/tests/lived-in.sh`](../bootc-migrate/tests/lived-in.sh) |
| Wallpaper | Unproven | The fixture checked a picture file and a stand-in settings file, not the wallpaper on the screen. |  |
| Browser data | Unproven |  |  |
| Apps | Unproven | A run kept Homebrew and podman containers. Layered rpm-ostree packages are not carried. Flatpak apps were not checked there. |  |
| Dotfiles | Carried | Files under .config and .local in your home stay. | [51034481926](https://github.com/tuna-os/escape-hatch/actions/runs/51034481926) (2026-12-22), `LEGACY_HOME_LINK` in [`bootc-migrate/tests/run-e2e.sh`](../bootc-migrate/tests/run-e2e.sh) |
| SSH keys | Unproven | The run checked the SSH host keys of the computer, not the keys in your home. |  |

## Linux, replace

You remove the old system after the move (`bootc-rebase commit`).

| Data | Status | Note | Evidence |
| --- | --- | --- | --- |
| Files | Unproven | Removing the old system can delete data outside /home, such as /srv. Back it up first. |  |
| User account | Unproven |  |  |
| Your old password | Unproven |  |  |
| Wi-Fi networks | Unproven |  |  |
| Wallpaper | Unproven |  |  |
| Browser data | Unproven |  |  |
| Apps | Unproven |  |  |
| Dotfiles | Unproven |  |  |
| SSH keys | Unproven |  |  |

## macOS, USB stick

You write a USB stick and install from it. No run on a Mac yet.

| Data | Status | Note | Evidence |
| --- | --- | --- | --- |
| Files | Unproven |  |  |
| User account | Unproven |  |  |
| Your old password | Not carried | You set a new password. The design never reads the macOS password. |  |
| Wi-Fi networks | Unproven |  |  |
| Wallpaper | Unproven |  |  |
| Browser data | Unproven |  |  |
| Apps | Unproven |  |  |
| Dotfiles | Unproven |  |  |
| SSH keys | Unproven |  |  |

## macOS, beside

Linux is installed beside macOS. No run on a Mac yet.

| Data | Status | Note | Evidence |
| --- | --- | --- | --- |
| Files | Unproven |  |  |
| User account | Unproven |  |  |
| Your old password | Not carried | You set a new password. The design never reads the macOS password. |  |
| Wi-Fi networks | Unproven |  |  |
| Wallpaper | Unproven |  |  |
| Browser data | Unproven |  |  |
| Apps | Unproven |  |  |
| Dotfiles | Unproven |  |  |
| SSH keys | Unproven |  |  |
