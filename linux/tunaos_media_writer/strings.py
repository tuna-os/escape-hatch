"""Every user-visible string, in one place for later localization.

Keep jargon off the main path: no "OCI", "bootc", "EROFS", "layer". Tool
output goes under "Technical details" or "Show details", never on the page.

No text names TunaOS before the user has picked a TunaOS system: the app
offers other systems too, and other projects can ship it. After the choice,
texts take the name of that system (flow.Source.os_name, migrate.Offer.title).
"""

import gettext
from typing import NamedTuple

# The words that the Windows and macOS apps share, from brand/strings.json:
# the three switch modes, the start page, the two controls after a move, the
# two labels and the warnings.
from .switch_strings import (  # noqa: F401
    GO_BACK, MODE_MIGRATE, MODE_WRITE, NOT_TESTED, PREVIEW, REMOVE_OLD_SYSTEM, START_TITLE, SWITCH_MODE_TEXT,
    WARNING_ERASE_BODY, WARNING_ERASE_DRIVES, WARNING_KEEP_COMPUTER_ON, WARNING_KEEP_STICK_IN,
    WARNING_PATH_UNTESTED, WARNING_UNTESTED,
)

_translation = gettext.translation("tunaos-media-writer", fallback=True)
_ = _translation.gettext
ngettext = _translation.ngettext

APP_NAME = _("Escape Hatch")
# The system of the catalog on step 1. Not translated: it is a name.
TUNAOS = "TunaOS"
INSTALL_DOCS_URL = "https://tunaos.org/docs/intro"


class MediumText(NamedTuple):
    """The texts that say what the USB stick or file is for."""

    save: str
    save_dialog: str
    building: str
    packing: str  # the last build phase, "iso"
    done_drive: str
    done_file: str
    failed: str


INSTALLER_TEXT = MediumText(
    save=_("Save the Installer as a File…"),
    save_dialog=_("Save the installer file"),
    building=_("Making the installer"),
    packing=_("Making the installer file"),
    done_drive=_("To install {name}, start your computer from the USB stick"),
    done_file=_("The installer file is saved"),
    failed=_("Could not make the installer"),
)
# A Bootables listing or the user's own image, when the helper adds no installer.
TRY_TEXT = MediumText(
    save=_("Save the System as a File…"),
    save_dialog=_("Save the system file"),
    building=_("Making the system to try"),
    packing=_("Making the system file"),
    done_drive=_("To try {name}, start your computer from the USB stick"),
    done_file=_("The system file is saved"),
    failed=_("Could not make the system to try"),
)
TRY_ONLY = _("This starts the system so that you can try it. It may have no installer.")

# An organization's settings (policy.py)
TURNED_OFF = _("Turned off by your organization.")
APP_TURNED_OFF = _("Your organization turned off this app.")
IMAGE_NOT_ALLOWED = _("Your organization does not allow this image.")
NO_ALLOWED_IMAGES = _("Your organization allows none of these systems")
MIGRATE_DEFAULT_GROUP = _("Suggested by Your Organization")

# "Try first" in a window: why this computer cannot do it (kvm.Problem)
TRY_VM_PROBLEMS = {
    "missing": _("This computer cannot run the new system in a window. Virtualization is turned off "
                 "in its firmware settings, or the processor does not have it."),
    "denied": _("Your account is not allowed to run the new system in a window. "
                "An administrator can give it access to virtualization."),
    "broken": _("Virtualization on this computer does not work, so the new system cannot run in a window."),
}
# "Try first" in a window: the shared folders and the controls (try_vm_controller.py)
TRY_VM_TITLE = SWITCH_MODE_TEXT["try"][0]
TRY_VM_ROW = _("Try it in a window first")
TRY_VM_ROW_BODY = _("Run the new system in a window on this computer, with folders you choose.")
TRY_VM_OPEN = _("Try First…")
TRY_VM_UNAVAILABLE = _("The new system cannot run in a window here")
TRY_VM_KEEP = SWITCH_MODE_TEXT["keep"][0]
TRY_VM_REPLACE = SWITCH_MODE_TEXT["replace"][0]
TRY_VM_REPLACE_UNAVAILABLE = _("Not available yet. It needs a move that this app cannot do before the new system runs.")
TRY_VM_PRIVACY = _("The new system in the window can read, change and delete every folder you share here. "
                   "Share only folders that you want it to reach. It sees nothing else on this computer.")
TRY_VM_SHARED_TITLE = _("Shared Folders")
TRY_VM_NO_SHARES = _("No folders are shared.")
TRY_VM_ADD_FOLDER = _("Add Folder…")
TRY_VM_ADD_FOLDER_TITLE = _("Choose a folder to share")
TRY_VM_READ_ONLY = _("Read only")
TRY_VM_READ_ONLY_BODY = _("The new system can read this folder but not change it.")
TRY_VM_STOP_SHARING = _("Stop Sharing")
TRY_VM_STOP_SHARING_BODY = _("The folder and its files are not touched.")
TRY_VM_SHARES_LOCKED = _("Stop the window to change the shared folders.")
TRY_VM_START = _("Start")
TRY_VM_STOP = _("Stop")
TRY_VM_STARTING = _("Starting the new system…")
TRY_VM_RUNNING = _("The new system runs in its own window.")
TRY_VM_STOPPED = _("The new system is not running.")
TRY_VM_NOT_SET_UP = _("This version of the app does not have what it needs to run the new system in a window yet.")
TRY_VM_EXITED = _("The new system in the window stopped unexpectedly.")
TRY_VM_START_FAILED = _("The new system could not start in a window.")
# Why a folder cannot be shared (try_vm.Refusal)
TRY_VM_SHARE_ERRORS = {
    "not-a-folder": _("This is not a folder that the app can share."),
    "too-wide": _("This folder is too wide. It is your home folder, or it holds it. Choose a folder inside it."),
    "vm-data": _("This folder holds the files of the window itself, or is inside them."),
    "overlap": _("This folder overlaps a folder that is already shared."),
    "portal": _("The app could not find where this folder is on the computer."),
}
TRY_VM_SHARE_FAILED = _("The folder could not be shared.")

# Step 1: choose
CATALOG_LOADING = _("Loading the list of systems…")
CHOOSE_TITLE = _("Choose your desktop")
CHOOSE_DESCRIPTION = _("Pick how your computer should look and feel")
BASE_GROUP = _("System")
BASE_ROW = _("Based on")
# NOT_TESTED shows next to a system that no test has installed, PREVIEW next
# to a system that its own project calls a preview.
TESTED_ON = _("Test results from {date}")
CONTINUE = _("Continue")
# A menu item: a file that iso.tunaos.org saves with the choices made there.
OPEN_REQUEST = _("Open a File From iso.tunaos.org…")
OPEN_REQUEST_TITLE = _("Open a file from iso.tunaos.org")
# The write-mode system: "TunaOS GNOME · based on Fedora 44".
SOURCE_LABEL = _("TunaOS {desktop} · based on {base}")
SOURCE_VARIANT = _("{source} · {variant}")
REQUEST_FILTER = _("Files from iso.tunaos.org")
REQUEST_UNREADABLE = _("The app cannot read that file. Use a file that iso.tunaos.org saved.")
NO_TARGETS_FOR_HOST = _("No systems are available for this computer")

# Links from iso.tunaos.org (--target / tunaos-media-writer://build?target=)
LINK_INVALID = _("That link could not be read.")
LINK_UNKNOWN_TARGET = _("The system in that link is not available.")
# The helper's sentence with the reason follows.
LINK_WITHHELD = _("The system in that link is not offered.")
LINK_BUSY = _("Finish or cancel the current job, then open the link again.")
# Links from the Bootables site (tunaos-media-writer://build?bootables=OWNER/ID)
LINK_BOOTABLES_CHECKING = _("Checking the system from Bootables…")
LINK_BOOTABLES_FAILED = _("The app could not check the system in that link.")
LISTING_NOT_OFFERED = _("This system is not offered.")
# Step 2 for a Bootables listing or a typed image: "ublue-os/bazzite" is the repository.
BOOTABLES_IMAGE = _("{signer} built and signed this system. The signature shows who built it, not that it is safe or that it starts.")

# Step 1: an image that the user names, with the repository that signed it
IMAGE_OPEN = _("Use Your Own Image…")
IMAGE_TITLE = _("Use Your Own Image")
IMAGE_INTRO = _("Write the image as ghcr.io/owner/name:tag or quay.io/owner/name:tag. Then write the GitHub repository that must have signed it, as owner/name or owner/name@branch.")
IMAGE_WARNING = _("The signature shows only who built the image, not that it is safe or that it starts.")
IMAGE_ROW = _("Image")
IMAGE_SIGNER_ROW = _("Signed by GitHub repository")
IMAGE_CHECK = _("Check the Image")
IMAGE_FORM = _("Write the image as ghcr.io/owner/name:tag or quay.io/owner/name:tag, in lowercase and without a digest.")
IMAGE_SIGNER_FORM = _("Write the GitHub repository that must have signed the image as owner/name or owner/name@branch.")
IMAGE_CHECKING = _("Checking who signed the image…")
IMAGE_CHECK_FAILED = _("The app could not confirm that {signer} signed this image.")
IMAGE_BUSY = _("Finish or cancel the current job, then check the image again.")

# Step 1: image-based systems that are not bootc images (Vanilla OS, ...)
SYSTEMS_ROW = _("Other Image-Based Systems")
SYSTEMS_ROW_SUBTITLE = _("Put another project's own installer on a USB stick")
SYSTEMS_INTRO = _("Each of these systems comes from its own project. The app downloads the installer from the project and compares it with the checksum that the project publishes.")
SYSTEMS_EMPTY = _("No systems are available now")
SYSTEMS_FAILED = _("Could not load the list")
SYSTEM_SIZE = _("{size} download")

# Step 1: the systems of Bootables, in the words of the macOS app.
PICK_TITLE = _("Try a new desktop")
PICK_SUBTITLE = _("These are complete Linux desktops. Pick one you like. Each one is signed by the people who build it.")
NEW_HERE = _("New Here?")
NEW_HERE_BODY = _("A good first desktop. Start with the standard version.")
PICK_SEARCH = _("Search desktops and bases")
PICK_DESKTOP = _("Desktop")
PICK_ANY_DESKTOP = _("Any Desktop")
PICK_NO_MATCH = _("No desktop matches.")
PICK_SOURCE = _("From the Bootables catalog")
BOOTABLES_URL = "https://bootables.org"
GOOD_FIRST_DESKTOP = _("Good First Desktop")
# The page of one system.
VERSION_LABEL = _("Version")
VERSION_STANDARD = _("Standard")
COMPUTER_TYPE_LABEL = _("Computer type")
PLATFORM_LABELS = {"linux/amd64": _("Intel or AMD PC"), "linux/arm64": _("ARM PC")}
SEE_SCREENSHOTS = _("See Screenshots on Bootables")
CHECKING_SIGNATURE = _("Checking who signed it…")

# Step 2: destination
DESTINATION_TITLE = _("Choose a USB Stick")
CELL_IMAGE = _("Installer image: {digest}")
DRIVES_GROUP = _("USB Sticks")
DRIVES_GROUP_DESCRIPTION = WARNING_ERASE_DRIVES
NO_DRIVES_TITLE = _("Plug In a USB Stick")
NO_DRIVES_SUBTITLE = _("It will show up here. 8 GB or larger works best.")
NO_DRIVES_SUBTITLE_SIZE = _("It will show up here. It must hold at least {size}.")
DRIVE_TOO_SMALL = _("Too small: {name} needs {size}")
# "github.com/canonical/ubuntu-core-desktop" is the place.
SYSTEM_IMAGE = _("The {name} installer comes from {place}. The app compares it with the checksum that the project publishes.")
SAVE_GROUP = _("Or")
SAVE_ISO_SUBTITLE = _("An ISO file. Write it to a USB stick later with a different app.")
ERASE_HEADING = _("Erase {name} ({size})?")
ERASE_BODY = WARNING_ERASE_BODY
ERASE_BODY_CONTENTS = _("{summary}. Everything on it will be deleted.")
ERASE_UNTESTED = WARNING_UNTESTED
ERASE_CELL = _("The installer image is {digest}.")
ERASE_BOOTABLES = _("{signer} built and signed the system.")
ERASE_SYSTEM = _("The {name} installer comes from {place}.")
ERASE = _("Erase")
CANCEL = _("Cancel")
DRIVE_FALLBACK_NAME = _("USB drive")
DRIVE_BUS = {
    "usb": _("USB"),
    "sd": _("SD card"),
    "other": _("Drive"),
}
# What is on a stick: its volume names, then the top-level files and folders
# of the mounted ones ("KINGSTON — contains Photos 2019 and 1 other item").
DRIVE_SUMMARY = _("{labels} — {contents}")
DRIVE_CONTAINS_NOTHING = _("contains no files")
DRIVE_CONTAINS_ONE = _("contains {first}")


def base_not_tested(base: str) -> str:
    """A choice in the base picker that no test has installed, with the shared
    label in lower case."""
    return _("{base} ({label})").format(base=base, label=NOT_TESTED.lower())


def drive_contains_more(first: str, others: int) -> str:
    return ngettext("contains {first} and {count} other item", "contains {first} and {count} other items",
                    others).format(first=first, count=others)


# Step 3: progress
STAGE_PREPARING = _("Getting ready")
STAGE_DOWNLOADING = _("Downloading the system")
STAGE_DOWNLOADING_NAMED = _("Downloading {name}")
STAGE_WAITING_PERMISSION = _("Waiting for permission")
STAGE_WRITING = _("Writing to the USB stick")
STAGE_VERIFYING = _("Checking the USB stick")
STAGE_CANCELLING = _("Canceling")
# The stage list on the progress page.
PART_DOWNLOAD = _("Download")
PART_BUILD = _("Build")
PART_WRITE = _("Write")
PART_CHECK = _("Check")
PART_DONE = _("Done")
PART_NOW = _("Now")
# The last phase, "iso", is MediumText.packing.
BUILD_PHASES = {
    "unpack": _("Unpacking the system"),
    "overlay": _("Adding the live session"),
    "erofs": _("Packing the system"),
    "esp": _("Making the start-up files"),
}
BUILD_HINT = _("This step can take 10 minutes or more")
PROGRESS_KEEP_PLUGGED = WARNING_KEEP_STICK_IN
PROGRESS_SAVE = _("Saving to {path}")
PROGRESS_PERCENT = _("{percent}%")
PROGRESS_BYTES = _("{current} of {total}")
PROGRESS_STEP = _("Step {current} of {total}: {name}")
TIME_LEFT_SOON = _("Less than a minute left")


def time_left(minutes: int) -> str:
    return ngettext("About {count} minute left", "About {count} minutes left", minutes).format(count=minutes)


CANCELLED = _("Canceled")

# Step 4: done
DONE_DRIVE_TITLE = _("Your USB stick is ready")
DONE_FILE_BODY = _("Saved to {path}")
SHOW_IN_FILES = _("Show in Files")
# Only after a TunaOS stick: the link goes to its guide.
INSTALL_DOCS = _("How to Install TunaOS")
START_OVER = _("Make Another")

# Errors
# The title of "engine" is MediumText.failed.
ERROR_TITLE = {
    # Before a system is picked, only the list of systems downloads.
    "network": _("Could not load the list of systems"),
    "storage": _("Not enough space"),
    "permission": _("Permission was not granted"),
    "device-changed": _("The USB stick changed"),
    "verify-mismatch": _("The USB stick did not verify"),
    "image-mismatch": _("This system is being updated"),
    "image-changed": _("The image changed"),
    "usage": _("Something went wrong"),
}
ERROR_TITLE_FALLBACK = _("Something went wrong")
ERROR_DOWNLOAD_NAMED = _("Could not download {name}")
ERROR_DOWNLOAD_DIFFERS = _("The download is not what it should be")
SYSTEM_NOT_CHECKED = _("The app could not check the installer of {name}. Nothing was written.")
ERROR_STORAGE_AMOUNTS = _("This needs about {required} GB free; you have {available} GB.")
ERROR_STORAGE_NEXT = _("Free up some space, then try again.")
ERROR_IMAGE_MISMATCH_NEXT = _("Try again later, or choose a different system.")
ERROR_HELPER_MISSING = _("The Escape Hatch installation is incomplete. Reinstall it and try again.")
ERROR_HELPER_CRASHED = _("The writer stopped unexpectedly.")
ERROR_UNMOUNT = _("The USB stick is in use. Close any files open on it and try again.")
ERROR_DRIVE_GONE = _("The USB stick was removed. Plug it back in and try again.")
ERROR_OPEN_DEVICE = _("Could not open the USB stick for writing.")
CELL_DIGEST_CHANGED = _("The installer image changed since the link was made. Ask for a fresh link and try again.")
BOOTABLES_SIGNER_CHANGED = _("The system changed after the app checked it. {signer} no longer signs it. Nothing was written. Open the link again.")
IMAGE_CHANGED = _("The image changed after the app checked it. Nothing was written. Check the image again.")
CELL_FETCHED = _("Fetched installer image {manifest}.")
TRY_AGAIN = _("Try Again")
CHOOSE_ANOTHER = _("Choose a Different System")
SHOW_DETAILS = _("Show Details")
TECHNICAL_DETAILS = _("Technical Details")
ERROR_PERMISSION = _("Writing to the USB stick needs your permission. Try again and confirm when asked.")
DETAILS_TITLE = _("Details")
COPY = _("Copy")
COPIED = _("Copied")
REPORT_BUTTON = _("Make a Report")
REPORT_TITLE = _("Diagnostic Report")
REPORT_NOTE = _("Nothing is sent. Private data is removed, but some can be missed. "
                "Read the report before you share it.")
REPORT_SAVE = _("Save…")
REPORT_FILE_NAME = "escape-hatch-report.txt"
REPORT_SAVED = _("Report saved")
REPORT_SAVE_FAILED = _("Could not save the report.")
ABOUT = _("About Escape Hatch")
MAIN_MENU = _("Main Menu")
QUIT_HEADING = _("Quit while working?")
QUIT_BODY = _("If you quit now, you will have to start again, and a USB stick that was being written will not start your computer.")
QUIT_KEEP = _("Keep Working")
QUIT = _("Quit")

# Start page: pick a mode
MODE_MIGRATE_SUBTITLE = _("Switch the system this computer runs. The review step shows what is kept.")
# The header bar title of the move pages: short, so it fits at 360 px.
MIGRATE_PAGE_TITLE = _("Move Computer")
MODE_WRITE_SUBTITLE = _("Make a USB stick that installs a new system on any computer")
BACK_TO_START = _("Back to the Start")

# This computer and a different one: each list of systems says which computer
# it is for, and leads to the other list.
FOR_THIS_COMPUTER = _("For This Computer")
FOR_OTHER_COMPUTER = _("For a Different Computer")
THIS_COMPUTER_ROW_SUBTITLE = _("Switch to a new system without a USB stick")
OTHER_COMPUTER_ROW_SUBTITLE = _("Put a system on a USB stick for a different computer")
OTHER_COMPUTER_PC = _("Put one on a USB stick for an Intel or AMD PC. The stick also starts this computer, for a fresh install.")
OTHER_COMPUTER_LISTED = _("Put one on a USB stick. The page of each system says which kinds of computer it runs on.")
OTHER_COMPUTER_ARM = _("Put one on a USB stick for an ARM computer of the same kind as this one.")

# Move this computer to a new system
MIGRATE_PROBING = _("Checking this computer…")
MIGRATE_UNAVAILABLE_TITLE = _("This computer cannot move to a new system from here")
MIGRATE_NOT_BOOTC = _("This computer runs a system that cannot switch to a new one directly. Make a USB installer instead.")
MIGRATE_PROBE_PERMISSION = _("Checking this computer needs your permission. Try again and confirm when asked.")
MIGRATE_CHOOSE_TITLE = _("Choose a system")
MIGRATE_CHOOSE_DESCRIPTION = _("This computer switches to the system you pick the next time it restarts.")
MIGRATE_LINKED = _("From a link")
MIGRATE_LINKED_GROUP = _("The System You Picked")
MIGRATE_OTHERS_GROUP = _("Other Systems")
# A link to a system that is not in the list on this computer.
MIGRATE_LINK_RUNNING = _("This computer already runs {name}.")
MIGRATE_LINK_KEEPS_OLD = _("This app always keeps your current system, so that you can go back to it.")
MIGRATE_LINK_USB_ONLY = _("This computer cannot move to {name} directly. Make a USB installer instead.")
MIGRATE_USB_ONLY_TITLE = _("This computer cannot move to {name} directly")
MIGRATE_PACKAGE_OSTREE_ONLY = _("This computer runs a package-based system. It can move only to a system that is an ostree image, and {name} is not one.")
MIGRATE_MAKE_USB = _("Make a USB Installer")
MIGRATE_LINK_AFTER_MOVE = _("Restart to finish the move first. Then open the link again.")
# One system in the list (catalog/README.md "Display names"). A TunaOS
# image: "TunaOS GNOME (Fedora base)" over "Based on Fedora 44", with the
# code name in small print. Any other product: "Bluefin" over "GNOME,
# based on Universal Blue (Fedora)".
OFFER_TITLE_TUNAOS = _("TunaOS {desktop}")
# Two TunaOS images with one desktop: the short base tells them apart.
OFFER_TITLE_TUNAOS_DISTINCT = _("TunaOS {desktop} ({base} base)")
OFFER_CODE_NAME = _("Code name: {name}")
OFFER_BASED_ON = _("Based on {base}")
OFFER_PRODUCT_SUBTITLE = _("{desktop}, based on {base}")
MIGRATE_NO_OFFERS = _("No Other Systems Available")
MIGRATE_UNTESTED = NOT_TESTED
MIGRATE_UNTESTED_DESCRIPTION = _("No move from this app to these systems is proven for this kind of computer yet")
# On a computer with an NVIDIA card (MigrateFlow.gpu_warning).
MIGRATE_NO_NVIDIA_DRIVER = _("This computer has an NVIDIA graphics card, but this system has no NVIDIA driver. The desktop can be slow or fail to start.")
MIGRATE_NVIDIA_CHOOSE = _("Choose {name} instead.")
MIGRATE_NVIDIA_TOO_OLD = _("This computer has an NVIDIA graphics card older than the RTX 20 and GTX 16 series. The driver in this system does not support it.")
MIGRATE_GPU_TITLE = _("Does Not Match Your Graphics Card")
MIGRATE_CHECKING = _("Checking {name}…")
MIGRATE_CHECKING_HINT = _("The app reads the whole system to compare it with this computer. This can take some minutes. Nothing changes yet.")
MIGRATE_CHECKING_PERCENT = _("{percent} % read")
MIGRATE_COMPATIBLE = _("Compatible With This Computer")
MIGRATE_INCOMPATIBLE = _("Not Compatible With This Computer")
MIGRATE_INCOMPATIBLE_BODY = _("{name} cannot replace the system on this computer. Choose a different system.")
MIGRATE_UNCHECKED = _("Could Not Check This System")
MIGRATE_UNCHECKED_BODY = _("Check your internet connection, then go back and try again.")
MIGRATE_CHECK_FAILED = _("The check stopped unexpectedly.")
# The computer check (`bootc-rebase preflight`) on the review page.
MIGRATE_COMPUTER_TITLE = _("This Computer")
MIGRATE_COMPUTER_DISTRO = _("Distribution")
MIGRATE_COMPUTER_HOST = _("System type")
MIGRATE_COMPUTER_HOSTS = {
    "ostree": _("bootc system (OSTree)"),
    "composefs": _("bootc system (composefs)"),
    "package": _("Package-managed system, not bootc"),
}
MIGRATE_COMPUTER_ROOT_FS = _("Root filesystem")
MIGRATE_COMPUTER_LUKS = _("Disk encryption (LUKS)")
MIGRATE_COMPUTER_LVM = _("Logical volumes (LVM)")
MIGRATE_COMPUTER_ESP = _("EFI system partition")
MIGRATE_COMPUTER_ESP_AT = _("Mounted at {path}")
MIGRATE_YES = _("Yes")
MIGRATE_NO = _("No")
MIGRATE_UNKNOWN = _("Unknown")
MIGRATE_COMPUTER_WARNINGS = _("Warnings")
MIGRATE_COMPUTER_REFUSALS = _("Why this computer cannot move now")
MIGRATE_COMPUTER_UNREAD = _("Could not read the computer check")
MIGRATE_COMPUTER_UNREAD_BODY = _("The move still checks this computer before it changes anything.")
MIGRATE_REFUSED = _("This Computer Cannot Move Yet")
MIGRATE_REFUSED_BODY = _("See the reasons under “This Computer”.")
MIGRATE_PLAN_TITLE = _("What Will Happen")
MIGRATE_SUMMARY = (
    _("“What Is Kept” below lists your files, settings and accounts"),
    _("Check “What Is Kept” before you count on an app"),
    _("{name} downloads now. Then you restart the computer to finish."),
    _("Your current system stays in the boot menu, so you can go back to it"),
)
# From ostree to composefs: the old system is not in the new boot menu.
MIGRATE_SUMMARY_COMPOSEFS = (*MIGRATE_SUMMARY[:3], _("Your current system stays on this computer, so you can go back to it"))
# The same four lines for a package host (Fedora, Ubuntu, Arch), which
# switches directly and keeps its old system as "Previous system".
MIGRATE_SUMMARY_PACKAGE = (
    MIGRATE_SUMMARY[0],
    _("Programs from the package manager of this system do not move over."),
    _("{name} downloads now. Then you restart the computer to finish."),
    _("Your current system stays in the boot menu as “Previous system”, so you can go back to it"),
)
# What the move keeps, by the classes of docs/data-contract.json.
MIGRATE_KEEP_TITLE = _("What Is Kept")
MIGRATE_KEEP_TESTED = _("A recorded test in a virtual machine checked what is listed as kept. No result comes from real hardware.")
MIGRATE_KEEP_UNTESTED = _("This app has no recorded result for what is kept in this case. Back up your files first. No result comes from real hardware.")
MIGRATE_KEEP_CARRIED = _("Kept (checked in a virtual machine)")
MIGRATE_KEEP_NOT_CARRIED = _("Not Kept")
MIGRATE_KEEP_UNPROVEN = _("Not Proven (keep your own copy)")
MIGRATE_KEEP_LAYERED = _("Packages that you added with rpm-ostree")
MIGRATE_KEEP_PACKAGES = _("Programs from the package manager of this system")
MIGRATE_KEEP_CLASSES = {
    "files": _("Files in your home folder"),
    "account": _("Your user account"),
    "password": _("Your old password"),
    "wifi": _("Saved Wi-Fi networks"),
    "wallpaper": _("Wallpaper"),
    "browser": _("Browser data"),
    "apps": _("Apps"),
    "dotfiles": _("Settings files in your home folder"),
    "ssh": _("SSH keys"),
}
# How far the test of a kept class went.
MIGRATE_KEEP_LIMITS = {
    "files": _("one file was checked"),
    "account": _("a second administrator account was checked"),
    "password": _("no login with it was tried"),
    "wifi": _("no connection was tried"),
    "dotfiles": _("only .config and .local were checked"),
}
# The review rows that depend on this computer and the picked system.
MIGRATE_DIFFERENCES_TITLE = _("What Is Different")
MIGRATE_BASE_CHANGE = _("This system has a different base")
MIGRATE_BASE_CHANGE_BODY = _("Settings that you changed for the whole computer may not all move over.")
MIGRATE_DESKTOP_CHANGE = _("The desktop changes from {old} to {new}")
MIGRATE_DESKTOP_CHANGE_BODY = _("Menus, windows and settings look different.")
MIGRATE_RESET_DESKTOP = _("Put your {old} settings aside")
MIGRATE_RESET_DESKTOP_BODY = _("The app keeps them for a later move to a system with {old}. They are also missing if you go back to the current system.")
MIGRATE_HARDWARE = _("Some hardware may stop working")
MIGRATE_HARDWARE_BODY = _("These parts work on this computer now. The new system has no driver for them. Another system may support them.")
MIGRATE_HARDWARE_ACCEPT = _("Move Anyway")
MIGRATE_HARDWARE_ACCEPT_BODY = _("Turn this on to continue without these parts.")
MIGRATE_ROUTE_NOT_READY = _("Moving this computer to that system is not supported yet.")
MIGRATE_CONFIRM_TITLE = _("Confirm the Move")
MIGRATE_CONFIRM_BODY = _("This computer will switch to {name}. Type “{word}” or “migrate” to continue. You will be asked for your password.")
MIGRATE_CONFIRM_ENTRY = _("Type here")
MIGRATE_START = _("Move to {name}")
BACKUP_TITLE = _("Back Up Your Files")
BACKUP_WARNING = _("If the move goes wrong, this computer may not start, and you could lose the files on it. A backup is highly recommended, but not required.")
# The checklist, as (title, detail).
BACKUP_STEPS = (
    (_("Copy what you cannot replace"), _("Documents, pictures, music, videos and other work, also in Downloads and on the desktop.")),
    (_("Put the copy somewhere else"), _("Use another drive or another device, not this computer’s own disk.")),
    (_("Check the copy"), _("Open one file from the copy, not the original.")),
)
BACKUP_HAVE = _("I have a copy")
BACKUP_WHERE = _("Where is the copy?")
BACKUP_OPENED = _("I opened a file from the copy")
BACKUP_WAIVE = _("Continue without a backup")
BACKUP_CONSEQUENCE = _("If the move goes wrong, files that exist only on this computer may be lost for good.")
# What the preflight result records for a confirmed copy.
BACKUP_WHAT = (_("Documents, pictures and other personal files"),)
BACKUP_VERIFICATION = _("The person says they opened a file from the copy.")
# The preflight result (docs/adr/0003): reasons and safe alternatives.
PREFLIGHT_UNREAD = _("This app does not read this yet.")
PREFLIGHT_NO_REPORT = _("The check of this computer did not run.")
PREFLIGHT_ESP_NOT_MEASURED = _("The free space for the startup files is not measured before the move.")
PREFLIGHT_ENCRYPTED = _("The disk is encrypted. The move keeps it unlocked only in some cases.")
PREFLIGHT_SCAN_MISSING = _("The hardware of this computer was not compared with the new system.")
PREFLIGHT_STOP = _("Stop here. Nothing on this computer has changed.")
PREFLIGHT_USB_TRY = _("Try the system from a USB stick instead. Nothing on this computer changes.")
POWER_LOSS_TITLE = _("If the power fails during the move")
POWER_LOSS_BODY = _("We have not proven that this computer still starts after that, with the old system or the new one. Keep it on and plugged in.")
MIGRATE_RUNNING = _("Moving to {name}")
MIGRATE_RUNNING_HINT = WARNING_KEEP_COMPUTER_ON
# The stages of a running move, in order.
MIGRATE_STAGES = (
    _("Checking this computer"),
    _("Downloading {name}"),
    _("Installing {name}"),
    _("Setting up the boot menu"),
)
MIGRATE_DONE_TITLE = _("Restart to finish")
MIGRATE_DONE_BODY = _("{name} starts the next time this computer restarts.")
MIGRATE_WAY_BACK = _("Your current system stays in the boot menu as the previous entry. Pick it there to go back.")
# From ostree to ostree, the app goes back with `bootc rollback`.
MIGRATE_WAY_BACK_BOOTC = _("Your current system stays on this computer. To go back, open this app in the new system and choose “Go Back”. It also stays in the boot menu as the previous entry.")
# From ostree to composefs, the old system starts through the firmware.
MIGRATE_WAY_BACK_COMPOSEFS = _("Your current system stays on this computer. To go back, open this app in the new system and choose “Go Back”.")
# From composefs to ostree, the new system starts once (BootNext) until the move is
# committed. With /boot on an encrypted root it is instead the default in the menu
# of "Linux Boot Manager", so the user must pick the old system there.
MENU_STEP = _("If a menu lists several systems, pick the one that you had before the move.")
MIGRATE_WAY_BACK_OSTREE = _("Your current system stays on this computer. To go back after the new system has started, "
                            "restart the computer and watch the screen. If your current system does not start, "
                            "restart again and pick “Linux Boot Manager” in the firmware boot menu. "
                            "{menu} This applies after both restarts.").format(menu=MENU_STEP)
MIGRATE_WAY_BACK_PACKAGE = _("Your current system stays in the boot menu as “Previous system”. Pick it there to go back.")
# The go-back sheet (go_back_sheet.py): read without this app, often on paper.
SUPPORT_URL = "https://github.com/tuna-os/escape-hatch/blob/main/docs/support.md"
SUPPORT_LINK = _("How to Get Help")
SHEET_HINT = _("Save the instructions for going back. Then print them, or copy them to a phone or another drive. "
               "A file that is only on this computer cannot help if it does not start.")
SHEET_SAVE = _("Save Go-Back Instructions…")
SHEET_SAVE_DIALOG = _("Save the go-back instructions")
SHEET_FILE_NAME = "go-back-instructions.txt"
SHEET_SAVED = _("Saved. Now print it, or copy it to a phone or another drive.")
SHEET_SAVE_FAILED = _("Could not save the file. Try another folder or drive.")
SHEET_CURRENT_UNKNOWN = _("your current system")
SHEET_TITLE = _("How to go back to your old system")
SHEET_FACTS = _("Made on: {date}\nOld system: {current}\nNew system: {target}")
SHEET_UNPROVEN = _("Keep this away from this computer: print it, or copy it to a phone or another drive. "
                   "These steps are not proven on a real computer or with a real user.")
SHEET_HEADINGS = (
    _("If the new system starts"),
    _("If the new system does not start"),
    _("What you may not see after going back"),
    _("To keep the way back, never do this"),
    _("Your files"),
    _("Help"),
)
SHEET_ASK = _("Ask for help, and keep the drive of this computer unchanged.")
SHEET_FIRMWARE_KEY = _("Turn the computer on and press the key for the firmware boot menu again and again. "
                       "The key differs between computers. It is often F12, F8 or Esc. "
                       "The manual of the computer names it.")
# The two first sections of each route (migrate.Route).
SHEET_STARTS_PACKAGE = (
    _("Open Escape Hatch in the new system. Install it again if it is not there."),
    _("Choose “Go Back” above the list of systems, and confirm. The computer restarts."),
    _("If there is no “Go Back”, restart and pick “Previous system” in the boot menu."),
)
SHEET_FAILS_PACKAGE = (
    _("Restart the computer. In the boot menu, pick “Previous system”."),
    _("If you see no boot menu, or no “Previous system” in it, stop. {ask}"),
)
SHEET_STARTS_COMPOSEFS = (
    _("Open Escape Hatch in the new system. Install it again if it is not there."),
    _("Choose “Go Back” above the list of systems, and confirm. The computer restarts."),
    _("The old system is not in the new boot menu. If there is no “Go Back”, follow the next section."),
)
SHEET_FAILS_COMPOSEFS = (
    SHEET_FIRMWARE_KEY,
    _("Pick the entry of your old system. It is often named “Fedora”."),
    _("A second menu can show your old system. Start it."),
    _("If you find no such entry, or it does not start, stop. {ask}"),
)
SHEET_STARTS_OSTREE = (
    _("The app has no “Go Back” button for this kind of move."),
    _("To go back, follow the next section."),
)
SHEET_FAILS_OSTREE = (
    _("Turn the computer off and on again, and watch the screen. {menu} "
      "If there is no menu, your old system should start, as long as the move is not committed."),
    _("If the new system starts again, or nothing starts, turn the computer off again."),
    SHEET_FIRMWARE_KEY,
    _("Pick “Linux Boot Manager”. {menu}"),
    _("If you find no such entry, or your old system does not start, stop. {ask}"),
)
SHEET_STARTS_OTHER = (
    _("The app has no “Go Back” button for this kind of move."),
    _("Restart the computer. In the boot menu, pick the previous entry, which is your old system."),
    _("If you see no boot menu, or no previous entry, follow the next section."),
)
# From ostree to ostree, the app goes back with `bootc rollback`.
SHEET_STARTS_BOOTC = (
    _("Open Escape Hatch in the new system. Install it again if it is not there."),
    _("Choose “Go Back” above the list of systems, and confirm. The computer restarts."),
    _("If there is no “Go Back”, follow the next section."),
)
SHEET_FAILS_OTHER = (
    _("Restart the computer. In the boot menu, pick the previous entry, which is your old system."),
    _("If you see no boot menu, try the firmware boot menu. The key differs between computers; "
      "the manual of the computer names it."),
    _("If you find no previous entry, or it does not start, stop. {ask}"),
)
SHEET_CHANGES = _("Files and settings that you make or change in the new system may not be there after you go back.")
SHEET_CHANGES_BOOTC = _("Going back starts the old system with its own settings in /etc. Settings that you change in /etc in the new system do not come along. "
                        "Files and data in /var are shared by both systems, so the old system sees what the new one did there. "
                        "The new system may have changed them in a way that the old one cannot read.")
SHEET_CHANGES_PACKAGE = _("Files and settings that you make or change in the new system may not be there after you go back. "
                          "Back up your files first.")
SHEET_NEVER = (
    _("Do not remove the old system, in this app or with another tool."),
    _("Do not erase, format or repartition the drive, and do not install another system on it."),
)
SHEET_NEVER_OSTREE = _("Do not run a “commit” or cleanup step in the new system before you decide to stay.")
# The boot menu keeps one previous system.
SHEET_NEVER_OTHER = _("Do not update the new system or move again before you decide to stay. "
                      "That can replace the previous entry.")
SHEET_COPY = _("Nothing replaces a copy of your important files on another drive.")
SHEET_HELP = _("Read this page, on a phone too:")

# "Get Help" on the failed page (help_request.py): a draft of a GitHub issue.
HELP_BUTTON = _("Get Help")
HELP_TITLE = _("Get Help")
HELP_INTRO = _("This is a draft of a GitHub issue. Read it first. “Open on GitHub” puts it into a form in "
               "your browser. It is public after you submit the form there.")
HELP_NO_ACCOUNT = _("No GitHub account? You can make one, also on a phone:\n"
                    "1. Open https://github.com/signup\n"
                    "2. Enter your email address, a password and a user name.\n"
                    "3. Enter the code that GitHub sends to your email address.")
HELP_SEND_LATER = _("To send from a phone or later, or if no browser opens, save both the draft and the report.")
HELP_ATTACH = _("Choose “Make a Report”, read all of it, because private data can be missed, and save it as {name}. "
                "Then open the issue and drag the file into the Diagnostics box, or use the attach control there. "
                "From a phone, copy the file to the phone first.").format(name=REPORT_FILE_NAME)
HELP_OPEN = _("Open on GitHub")
HELP_OPEN_FAILED = _("No browser opened. Save the draft and report.")
HELP_SAVE = _("Save Draft…")
HELP_SAVE_DIALOG = _("Save the draft")
HELP_FILE_NAME = "help-request.txt"
HELP_SAVED = _("Saved. You can send it later, or from another device.")
HELP_SAVE_FAILED = SHEET_SAVE_FAILED
# The headings of the saved draft, as the labels of the issue form.
HELP_HEADINGS = {
    "stopped": _("Where it stopped"),
    "app-said": _("What the app said"),
    "old-starts": _("Does the old system still start?"),
    "expected": _("What you expected"),
    "computer": _("Computer maker and model"),
    "old-system": _("Old system"),
    "new-system": _("New system"),
    "diagnostics": _("Diagnostics"),
}
HELP_CUSTOM_IMAGE = _("a custom image")
HELP_PACKAGE_SYSTEM = _("a system with its own package manager")
HELP_FILL_IN = _("(fill this in)")
HELP_DIAGNOSTICS = _("The app attaches nothing and adds no logs here. {attach} Before you paste other text or a "
                     "photo, remove passwords, recovery keys, names of people and of the computer, "
                     "and serial numbers.").format(attach=HELP_ATTACH)
HELP_LINK = _("To send it, from this computer or another device, open {url}, sign in and copy this text into "
              "the form.")

# The opt-in step counts (docs/funnel.md).
FUNNEL_HEADING = _("Share Which Steps You Reach?")
FUNNEL_BODY = _("This helps to find where people get stuck. Only the names of steps are counted, such as "
                "“download started”, by the counting service GoatCounter. No files and no names are "
                "sent, but the service sees the IP address of the request, as any website does. "
                "You can turn this off at any time on the start page.")
FUNNEL_NO = _("Don’t Share")
FUNNEL_YES = _("Share")
FUNNEL_SWITCH = _("Share step counts")
FUNNEL_SWITCH_SUBTITLE = _("Only the names of the steps you reach. No files or names. The counting service sees your IP address.")

MIGRATE_REBOOT = _("Restart Now")
MIGRATE_RESTART_LATER = _("Restart Later")
MIGRATE_REBOOT_FAILED = _("Could not restart. Restart from the system menu.")
MIGRATE_FAILED_TITLE = _("Moving to {name} failed")
MIGRATE_FAILED_FALLBACK = _("The move stopped before it finished.")
MIGRATE_FAILED_NEXT = _("Try again.")
MIGRATE_SEND_DETAILS = _("If it fails again, keep the text under Technical details "
                         "and send it when you ask for help.")
# Under every failure: does the old system still start? (MigrateFlow.unfinished)
MIGRATE_OLD_SYSTEM_STARTS = _("The move stopped before it changed how this computer starts. "
                              "Your current system still starts as before.")
MIGRATE_OLD_SYSTEM_UNSURE = _("This computer may have changes that affect which system starts next, so this app "
                              "cannot promise that your current system starts as before. Before you restart, "
                              "copy the files that you cannot lose to another drive.")
MIGRATE_PHOTO_DETAILS = _("Also take a photo of the Technical details.")
MIGRATE_NO_SPACE_TITLE = _("Not enough space")
MIGRATE_NO_SPACE = _("This computer does not have enough free space for {name}. Free up space and try again.")
MIGRATE_NETWORK = _("Could not download {name}. Check your internet connection and try again.")
MIGRATE_SIGNATURE = _("The app could not confirm who made {name}, so it did not install it. Try again later, or choose a different system.")
MIGRATE_PERMISSION = _("Moving this computer needs your permission. Try again and confirm when asked.")
# After a package host switched: the way back to the old system.
MIGRATE_GO_BACK = _("Go Back to {name}")
MIGRATE_GO_BACK_UNNAMED = _("Go Back to the Previous System")
MIGRATE_GO_BACK_SUBTITLE = _("Use the system that this computer had before the move")
MIGRATE_GO_BACK_SUBTITLE_NAMED = _("Use {name}, the system that this computer had before the move")
MIGRATE_GO_BACK_CONFIRM_BODY = _("This computer restarts now and starts the previous system from then on. Save your work first. You will be asked for your password.")
MIGRATE_GO_BACK_CONFIRM_BODY_BOOTC = _("This computer restarts now and starts the previous system from then on. Save your work first. You will be asked for your password. "
                                       "The previous system has its own settings in /etc, so changes to /etc in the new system do not come along. "
                                       "Files and data in /var are shared by both systems.")
MIGRATE_GO_BACK_CONFIRM = _("Restart and Go Back")
MIGRATE_GO_BACK_FAILED = _("Could not go back. When the computer starts, pick “Previous system” in the boot menu.")
MIGRATE_GO_BACK_ENTRY_MISSING = _("Go Back could not run, because the start entry for the old system is missing or incomplete. Nothing was changed and the computer did not restart. The app has not checked whether the files of the old system are complete. Do not remove the old system, and do not erase, format or repartition the drive. Ask for help: open “Get Help” on this page, or read docs/support.md.")
MIGRATE_GO_BACK_ALREADY_REMOVED = _("Go Back could not run, because the old system is no longer on this computer: it was already removed. Nothing was changed and the computer did not restart. Do not erase, format or repartition the drive. Ask for help: open “Get Help” on this page, or read docs/support.md.")
MIGRATE_GO_BACK_NEEDS_UEFI = _("Go Back could not run, because this computer did not start in UEFI mode, and Go Back needs that. Nothing was changed and the computer did not restart. Do not erase, format or repartition the drive. Ask for help: open “Get Help” on this page, or read docs/support.md.")
MIGRATE_GO_BACK_ALREADY_OLD = _("Go Back is not needed: this computer has already started the old system. Nothing was changed and the computer did not restart.")
# `bootc rollback` (after a move from ostree to ostree) sets the next start and
# changes nothing else; the restart is a second step. Each failure says which
# system starts next.
MIGRATE_PREVIOUS_SYSTEM_PLAIN = _("the previous system")
MIGRATE_BOOTC_ROLLBACK_FAILED = _("Could not go back. Nothing was changed: the system that runs now starts again when this computer restarts. You can try again.")
MIGRATE_BOOTC_ROLLBACK_NOT_RESTARTED = _("Going back is set, but this computer did not restart. It starts {name} the next time it restarts. Save your work, then restart it yourself.")
MIGRATE_ROLLBACK_FAILED = _("Could not go back. Open the boot menu of the computer when it starts, and pick the previous system there.")
MIGRATE_GO_BACK_PERMISSION = _("Going back needs your password. Try again and confirm when asked.")
# ... or remove the old system for good (`bootc-rebase commit`).
MIGRATE_REMOVE_PREVIOUS = _("Remove {name}")
MIGRATE_REMOVE_PREVIOUS_UNNAMED = _("Remove the Previous System")
MIGRATE_REMOVE_SUBTITLE = _("Get back the space that it uses. After this, you cannot go back.")
MIGRATE_REMOVE_SUBTITLE_NAMED = _("Remove {name} to get back the space that it uses. After this, you cannot go back.")
MIGRATE_REMOVE_CONFIRM_BODY = _("This permanently deletes the old system and the apps installed in it. Everything in the folders listed below as deleted is lost, also data outside /home. Going back ends: you cannot go back after this. You will be asked for your password.")
MIGRATE_REMOVE_OLD_SYSTEM = _("Old system")
MIGRATE_REMOVE_OLD_SYSTEM_UNNAMED = _("The previous system")
MIGRATE_REMOVE_FREES = _("Space to be freed: {size}")
MIGRATE_REMOVE_DELETES = _("Deleted")
MIGRATE_REMOVE_KEEPS = _("Stays")
MIGRATE_REMOVE_FIRMWARE = _("Startup entries")
MIGRATE_REMOVE_CLOSE = _("Close")
MIGRATE_REMOVE_BACKUP_NOTE = _("A backup is highly recommended, but not required.")
MIGRATE_REMOVE_ACCEPT = _("I understand what is deleted, and that I cannot go back")
MIGRATE_REMOVE_REFUSED = _("The old system cannot be removed, and nothing was deleted. The reason: {why}")
MIGRATE_REMOVE_PLAN_UNREADABLE = _("The app could not read what removing the old system would delete, so nothing was deleted. Update this app, then try again.")
MIGRATE_REMOVE_CONFIRM = _("Remove")
MIGRATE_REMOVE_DONE = _("The previous system is removed.")
MIGRATE_REMOVE_FAILED = _("Could not remove the previous system. Nothing changed that you can see.")
MIGRATE_REMOVE_PERMISSION = _("Removing the previous system needs your password. Try again and confirm when asked.")
# A failed move on a package host: remove what it left behind, then try again.
MIGRATE_DROP_STATE = _("Remove the failed attempt and try again")
MIGRATE_DROP_STATE_HEADING = _("Remove the Failed Attempt?")
MIGRATE_DROP_STATE_BODY = _("This permanently deletes what the failed move left on this computer, listed below. It cannot be undone. Your files in /home, the data in /var, the files of the system that runs now and the saved copy of the previous system are kept. You will be asked for your password.")
MIGRATE_DROP_STATE_PATHS = _("Deleted")
MIGRATE_DROP_STATE_ENTRY = _("Type “{word}” to confirm")
MIGRATE_DROP_STATE_CONFIRM = _("Remove and Try Again")
MIGRATE_DROP_STATE_CLOSE = _("Close")
MIGRATE_DROP_STATE_REFUSED = _("The failed attempt cannot be removed, and nothing was deleted. The reason: {why}")
MIGRATE_DROP_STATE_NOTHING = _("Nothing from the failed attempt was found, so nothing needs to be removed. Try again instead.")
MIGRATE_DROP_STATE_UNREADABLE = _("The app could not read what removing the failed attempt would delete, so nothing was deleted. Update this app, then try again.")
MIGRATE_OTHER_SYSTEM = _("Choose a Different System")
MIGRATE_QUIT_BODY = _("Quitting now can stop the move part way through.")
