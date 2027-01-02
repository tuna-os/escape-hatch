// SPDX-License-Identifier: Apache-2.0
// Copyright TunaOS contributors.
//
// Copied from tuna-os/iso-builder desktop/macos/Sources/MediaWriterCore/Strings.swift
// (b7774cf) under the Apache License, Version 2.0 (see LICENSE-APACHE-2.0 at
// the root of this Swift package). Modified in Bootsahi: cell strings.
// Distributed as part of Bootsahi (Escape Hatch for macOS, GPL-3.0).

import Foundation

/// Every user-visible string, in one place. Each goes through
/// `String(localized:)`, so a `Localizable.strings` table in the app bundle
/// translates it with no code change. The app name is a brand and stays as
/// is. Keep the main path free of jargon (no "OCI", "bootc", "EROFS", "ISO"
/// only where the user explicitly asked for a file).
public enum Strings {
    public static let appName = "Escape Hatch"

    // The words are the Linux app's (linux/tunaos_media_writer/strings.py)
    // wherever they are true on a Mac, so that a person sees one app on every
    // computer. Change both together.
    //
    // One rule on top: no text names TunaOS before the person has picked a
    // TunaOS system. The app offers other systems too, and other projects can
    // ship it. After the choice, texts take the system's own name.

    // The opt-in step counts (docs/funnel.md).
    public static let funnelHeading = String(localized: "Share Which Steps You Reach?")
    public static let funnelBody = String(localized: "This helps to find where people get stuck. Only the names of steps are counted, such as “download started”, by the counting service GoatCounter. No files and no names are sent, but the service sees the IP address of the request, as any website does. You can turn this off at any time on the start page.")
    public static let funnelNo = String(localized: "Don’t Share")
    public static let funnelYes = String(localized: "Share")
    public static let funnelSwitch = String(localized: "Share step counts")
    public static let funnelSwitchSubtitle = String(localized: "Only the names of the steps you reach. No files or names. The counting service sees your IP address.")

    // Start page
    public static let startTitle = SwitchStrings.startTitle
    public static let modeMove = SwitchStrings.modeMove
    public static let modeMoveSubtitle = String(localized: "It goes beside macOS. Your files stay.")
    public static let modeWrite = SwitchStrings.modeWrite
    public static let modeWriteSubtitle = String(localized: "Make a USB stick that installs a new system on a PC")

    // Move this computer
    /// Stands in for the system's name before one is picked.
    public static let newSystem = String(localized: "the new system")
    public static let movePageTitle = String(localized: "Move to a New System")
    public static let moveUnavailableTitle = String(localized: "This computer cannot move to a new system from here")
    public static let movePlanTitle = String(localized: "What Will Happen")
    /// The way back, the same text before the move and after it.
    public static let goBackToMacOS = String(localized: "Go back to macOS: shut down the Mac, press and hold the power button until the startup options appear, then choose your macOS disk (usually \u{201C}Macintosh HD\u{201D}). You need no network and no Terminal. macOS and its files stay. Files and apps in the new system stay there, and you can go back to them the same way.")
    public static let movePlan = [
        String(localized: "macOS and your files stay. The Mac starts its default system by itself. You pick the other one from the startup options."),
        String(localized: "The new system shares this disk with macOS. You choose how much space it gets."),
        String(localized: "A small starter system goes on the disk now. The system you pick downloads the first time it starts. That needs a network, and Wi-Fi may not work on the first start, so keep a network cable or a USB network adapter near."),
        String(localized: "The last step happens in macOS Recovery. This app shows you each step."),
        goBackToMacOS,
    ]
    public static let moveChooseTitle = String(localized: "Choose a system")
    public static let moveChooseDescription = String(localized: "It goes beside macOS. The Mac starts its default system by itself. You pick the other one from the startup options.")
    public static let moveLinkedGroup = String(localized: "The System You Picked")
    public static let moveOthersGroup = String(localized: "Other Systems")
    public static let moveNoOffers = String(localized: "No Systems Available")
    public static let moveConfirmTitle = String(localized: "Confirm the Move")
    public static func moveConfirmBody(name: String) -> String {
        String(localized: "This puts \(name) beside macOS on this Mac. Nothing has changed yet. The installer asks how much space the new system gets before it changes the disk.")
    }
    public static func moveStart(name: String) -> String { String(localized: "Move to \(name)") }
    public static func moveRunning(name: String) -> String { String(localized: "Moving to \(name)") }
    public static let moveRunningHint = SwitchStrings.keepComputerOnWarning
    public static let moveDoneTitle = String(localized: "Shut down to finish")
    public static func moveDoneBody(name: String) -> String {
        String(localized: "Choose Apple menu > Shut Down and wait 25 seconds. Then press and hold the power button until you see \u{201C}Loading startup options\u{2026}\u{201D}, and choose TunaOS in the list. The first start downloads \(name).")
            + "\n\n" + goBackToMacOS
    }
    public static func moveFailedTitle(name: String) -> String { String(localized: "Moving to \(name) failed") }
    public static let moveFailedBody = String(localized: "The move stopped before it finished. If you ask for help, copy the text in the details.")
    /// The guide the recovery steps continue in, on a phone.
    public static let macRecoveryURL = URL(string: "https://tunaos.org/docs/bootc-installer-asahi/gui-walkthrough#6-finish-in-recoveryos")!

    // This computer and a different one: each list of systems says which
    // computer it is for, and leads to the other list.
    public static let forThisMac = String(localized: "For This Mac")
    public static let forThisMacBody = String(localized: "These go beside macOS on this Mac.")
    public static let forOtherComputer = String(localized: "For a Different Computer")
    public static let otherComputerBody = String(localized: "These systems are for an Intel or AMD PC, or an ARM PC. None starts on a Mac with Apple silicon. You put one on a USB stick here.")
    /// On an Intel Mac, where nobody has tried these systems.
    public static let otherComputerBodyIntel = String(localized: "These systems are for an Intel or AMD PC, or an ARM PC. They are not tested on Macs. You put one on a USB stick here.")
    public static let thisMacCannot = String(localized: "This app cannot install a new system on this Mac.")
    public static let otherComputerRow = String(localized: "Make a USB Stick")
    public static let otherComputerRowSubtitle = String(localized: "More systems, for a different computer. They do not start on this Mac.")

    // 1. Choose: the words of bootables.org, where the systems come from
    public static let pickTitle = String(localized: "Try a new desktop")
    public static let pickSubtitle = String(localized: "These are complete Linux desktops. Pick one you like. Each one is signed by the people who build it.")
    public static let newHere = String(localized: "New Here?")
    public static let newHereBody = String(localized: "A good first desktop. Start with the standard version.")
    public static let pickSearch = String(localized: "Search desktops and bases")
    public static let pickDesktop = String(localized: "Desktop")
    public static let pickAnyDesktop = String(localized: "Any Desktop")
    public static let pickNoMatch = String(localized: "No desktop matches.")
    public static let pickMore = String(localized: "More")
    public static let pickSource = String(localized: "From the Bootables catalog")
    public static let bootablesURL = URL(string: "https://bootables.org")!
    public static let goodFirstDesktop = String(localized: "Good First Desktop")
    public static let experimental = SwitchStrings.preview
    public static let versionLabel = String(localized: "Version")
    public static let desktopLabel = String(localized: "Desktop")
    public static let seeScreenshots = String(localized: "See Screenshots on Bootables")
    public static let checkingSignature = String(localized: "Checking who signed it…")
    public static func systemFacts(_ system: Listing) -> String {
        [system.desktopName, system.base].filter { !$0.isEmpty }.joined(separator: " · ")
    }
    public static func versionName(_ system: Listing) -> String {
        system.variant.isEmpty ? String(localized: "Standard") : system.variant
    }

    // The builder: one project's desktops and bases
    public static let chooseTitle = String(localized: "Choose your desktop")
    public static let chooseSubtitle = String(localized: "Pick how your computer should look and feel")
    public static let baseGroup = String(localized: "System")
    public static let baseLabel = String(localized: "Based on")
    // A system that no test has installed.
    public static let notTested = SwitchStrings.notTested
    // The shared label, in lower case: it shows inside the brackets.
    public static func baseNotTested(_ base: String, label: String = Strings.notTested) -> String {
        String(localized: "\(base) (\(label.lowercased()))")
    }
    public static func testedOn(_ date: String) -> String {
        String(localized: "Test results from \(date)")
    }
    public static let computerTypeLabel = String(localized: "Computer type")
    public static let continueButton = String(localized: "Continue")
    public static let openRequestButton = String(localized: "Open a File From iso.tunaos.org…")
    public static let openRequestMessage = String(localized: "Choose a file that iso.tunaos.org saved.")
    public static let loadingCatalog = String(localized: "Loading the list of systems…")
    public static let catalogFailedTitle = String(localized: "Could not load the list")
    public static let retryButton = String(localized: "Try Again")
    public static let requestUnreadable = String(localized: "The app cannot read that file. Use a file that iso.tunaos.org saved.")
    public static let fromRequestLabel = String(localized: "From iso.tunaos.org")

    // Links from iso.tunaos.org (--target / tunaos-media-writer://build?target=)
    public static let linkErrorTitle = String(localized: "Couldn't open that link")
    public static let linkInvalid = String(localized: "That link could not be read.")
    public static let linkUnknownTarget = String(localized: "The system in that link is not available.")
    /// `reason` is the helper's sentence.
    public static func linkWithheld(reason: String) -> String {
        [String(localized: "The system in that link is not offered."), reason]
            .filter { !$0.isEmpty }.joined(separator: " ")
    }
    public static let linkBusy = String(localized: "Finish or cancel the current job, then open the link again.")
    public static let linkBusyInstall = String(localized: "Finish the move on this Mac first, then open the link again.")

    // Prepared installer cells (…&cell=REF&digest=sha256:… links)
    public static func cellImage(_ reference: String) -> String {
        String(localized: "Installer image: \(reference)")
    }
    public static let cellDigestChanged = String(localized: "The installer image changed since the link was made. Ask for a fresh link and try again.")

    // Bootables links (…build?bootables=OWNER%2FID)
    public static let linkBootablesFailed = String(localized: "The app could not check the system in that link.")
    public static func bootablesImage(signer: String) -> String {
        String(localized: "\(signer) built and signed this system. The signature shows who built it, not that it is safe or that it starts on your computer.")
    }
    public static func bootablesSignerChanged(signer: String) -> String {
        String(localized: "The system changed after the app checked it. \(signer) no longer signs it. Nothing was written. Open the link again.")
    }

    // An image of the person's own, in the Linux app's words
    // (linux/tunaos_media_writer/strings.py).
    public static let imageTitle = String(localized: "Use Your Own Image")
    public static let imageSubtitle = String(localized: "Put an image that you name on a USB stick")
    public static let imageIntro = String(localized: "Write the image as ghcr.io/owner/name:tag or quay.io/owner/name:tag. Then write the GitHub repository that must have signed it, as owner/name or owner/name@branch.")
    public static let imageWarning = String(localized: "The signature shows only who built the image, not that it is safe or that it starts.")
    public static let imageField = String(localized: "Image")
    public static let imageSignerField = String(localized: "Signed by GitHub repository")
    public static let imageCheck = String(localized: "Check the Image")
    public static let imageChecking = String(localized: "Checking who signed the image…")
    public static let imageForm = String(localized: "Write the image as ghcr.io/owner/name:tag or quay.io/owner/name:tag, in lowercase and without a digest.")
    public static let imageSignerForm = String(localized: "Write the GitHub repository that must have signed the image as owner/name or owner/name@branch.")
    public static func imageCheckFailed(signer: String) -> String {
        String(localized: "The app could not confirm that \(signer) signed this image.")
    }
    public static let imageChanged = String(localized: "The image changed after the app checked it. Nothing was written. Check the image again.")

    // Systems that are not bootc images (Vanilla OS, …build?system=ID)
    public static let otherSystemsLabel = String(localized: "Other Image-Based Systems")
    public static let otherSystemsSubtitle = String(localized: "Put another project's own installer on a USB stick")
    public static let otherSystemsNote = String(localized: "Each of these systems comes from its own project. The app downloads the installer from the project and compares it with the checksum that the project publishes.")
    public static func systemSize(_ size: String) -> String { String(localized: "\(size) download") }
    public static func systemSource(name: String, from: String) -> String {
        String(localized: "The \(name) installer comes from \(from).")
    }
    public static let systemChecksum = String(localized: "The app compares it with the checksum that the project publishes.")
    public static func systemNotChecked(name: String) -> String {
        String(localized: "The app could not check the installer of \(name). Nothing was written.")
    }
    public static func driveTooSmall(name: String, size: String) -> String {
        String(localized: "Too small: \(name) needs \(size)")
    }

    public static func platformLabel(_ platform: String) -> String {
        switch platform {
        case "linux/amd64": return String(localized: "Intel or AMD PC")
        // The build for processors without x86-64-v3. Its own name: with one
        // label for both, the picker showed the same choice twice.
        case "linux/amd64/v2": return String(localized: "Older Intel or AMD PC")
        case "linux/arm64": return String(localized: "ARM PC")
        default: return platform
        }
    }

    /// For a build from the TunaOS catalog only.
    public static let tunaOS = "TunaOS"

    /// The system on its way to a stick: "TunaOS GNOME · based on Fedora 44".
    public static func sourceLabel(desktop: String, base: String) -> String {
        String(localized: "TunaOS \(desktop) · based on \(base)")
    }

    // 2. Destination
    public static let destinationTitle = String(localized: "Choose a USB Stick")
    public static let drivesGroup = String(localized: "USB Sticks")
    public static let drivesGroupDescription = SwitchStrings.eraseDrivesWarning
    public static let noDrivesTitle = String(localized: "Plug In a USB Stick")
    public static let noDrives = String(localized: "It will show up here. 8 GB or larger works best.")
    public static func noDrives(size: String) -> String {
        String(localized: "It will show up here. It must hold at least \(size).")
    }
    public static func driveBus(_ bus: String?) -> String {
        switch bus {
        case "usb": return String(localized: "USB")
        case "sd": return String(localized: "SD card")
        default: return String(localized: "Drive")
        }
    }
    public static let saveGroup = String(localized: "Or")
    public static let saveISOSubtitle = String(localized: "An ISO file. Write it to a USB stick later with a different app.")
    public static let backButton = String(localized: "Back")
    public static let eraseButton = String(localized: "Erase")
    public static let cancelButton = String(localized: "Cancel")

    public static func eraseTitle(name: String, size: String) -> String {
        String(localized: "Erase \(name) (\(size))?")
    }
    public static let eraseMessage = SwitchStrings.eraseBodyWarning
    public static let untestedWarning = SwitchStrings.untestedWarning
    public static func eraseMessage(volumes: String) -> String {
        String(localized: "Everything on it will be deleted, including \(volumes).")
    }

    // 3. Progress
    public static let phasePreparing = String(localized: "Getting ready")
    public static let phaseDownloading = String(localized: "Downloading the system")
    public static func phaseDownloading(name: String) -> String { String(localized: "Downloading \(name)") }
    public static let phaseWaitingForPermission = String(localized: "Waiting for permission")
    public static let phaseWriting = String(localized: "Writing to the USB stick")
    public static let phaseVerifying = String(localized: "Checking the USB stick")
    public static let partDownload = String(localized: "Download")
    public static let partBuild = String(localized: "Build")
    public static let partWrite = String(localized: "Write")
    public static let partCheck = String(localized: "Check")
    public static let partDone = String(localized: "Done")
    public static let partNow = String(localized: "Now")
    public static let buildHint = String(localized: "This step can take 10 minutes or more")
    public static let permissionHint = String(localized: "macOS asks for your password so the app can write to the USB stick.")
    public static let keepPluggedIn = SwitchStrings.keepStickInWarning
    public static func savingTo(path: String) -> String { String(localized: "Saving to \(path)") }
    public static let elevationPrompt = String(localized: "Escape Hatch needs your password to write to the USB stick.")

    public static func bytesProgress(current: String, total: String) -> String {
        String(localized: "\(current) of \(total)")
    }

    // Quitting while a job runs
    public static let quitHeading = String(localized: "Quit while working?")
    public static let quitWriteBody = String(localized: "If you quit now, you will have to start again, and a USB stick that was being written will not start your computer.")
    public static let quitMoveBody = String(localized: "Quitting now can stop the move part way through.")
    public static let quitKeep = String(localized: "Keep Working")

    // 4. Done
    // "The PC", where Linux says "your computer": the stick is made on this
    // Mac and used on another computer.
    public static let doneTitleUSB = String(localized: "Your USB stick is ready")
    public static let doneMessageUSB = String(localized: "To install the system, start the PC from the USB stick")
    public static func doneMessageISO(path: String) -> String { String(localized: "Saved to \(path)") }
    public static let showInFinder = String(localized: "Show in Finder")
    public static let installDocsLink = String(localized: "How to Install TunaOS")
    public static let installDocsURL = URL(string: "https://tunaos.org/docs/intro")!
    /// Which key opens the start-up menu, for each brand of PC.
    public static let startFromUSBLink = String(localized: "How to Start a PC From the Stick")
    public static let startFromUSBURL = URL(string: "https://tunaos.org/docs/install-guide/start-from-usb")!
    public static let startOver = String(localized: "Make Another")
    public static let quitButton = String(localized: "Quit")

    // Errors
    /// What went wrong, for the kinds of error the helper names.
    public static func failedTitle(kind: String?, name: String?, downloading: Bool,
                                   medium: MediumText = .installer) -> String {
        switch kind {
        case "network": return name.map { String(localized: "Could not download \($0)") }
            ?? String(localized: "Could not download the system")
        case "storage": return String(localized: "Not enough space")
        case "permission": return String(localized: "Permission was not granted")
        case "device-changed": return String(localized: "The USB stick changed")
        case "verify-mismatch": return downloading ? String(localized: "The download is not what it should be")
            : String(localized: "The USB stick did not verify")
        case "image-mismatch": return String(localized: "This system is being updated")
        case "engine": return medium.failed
        default: return String(localized: "Something went wrong")
        }
    }
    public static let tryAgain = String(localized: "Try Again")
    public static let chooseAnother = String(localized: "Choose a Different System")
    public static let showDetails = String(localized: "Show Details")
    public static let technicalDetails = String(localized: "Technical Details")
    public static let noDetails = String(localized: "No details were recorded.")
    public static let copyButton = String(localized: "Copy")
    public static let closeButton = String(localized: "Close")

    // The diagnostic report
    public static let reportButton = String(localized: "Make a Report")
    public static let reportNote = String(localized: "Nothing is sent. Read the report before you share it.")
    public static let saveReportButton = String(localized: "Save…")
    public static let openIssueButton = String(localized: "Open an Issue")
    public static let reportSaveFailed = String(localized: "Could not save the report.")

    // The offline go-back sheet
    public static let goBackSaveButton = String(localized: "Save Go-Back Instructions…")
    public static let goBackSaveHint = String(localized: "Optional. Print it, or copy it to a phone or another drive, before you start. It works with no network.")
    public static let goBackSaved = String(localized: "Saved. Keep it where you can read it without this Mac.")
    public static let goBackSaveFailed = String(localized: "Could not save the instructions. You can still start the move.")
    public static let goBackSheetTitle = String(localized: "Go back to macOS: instructions")
    public static let goBackSheetUnproven = String(localized: "These steps are not yet proven on a real Mac or with a newcomer.")
    public static let goBackSheetStarts = String(localized: "If the new system starts")
    public static let goBackSheetFails = String(localized: "If the new system does not start, or has no Wi-Fi")
    public static let goBackSheetFailSteps = [
        String(localized: "Shut down the Mac. Wait until the screen is dark."),
        String(localized: "Press and hold the power button until the startup options appear."),
        String(localized: "Choose your macOS disk (usually \u{201C}Macintosh HD\u{201D}). You need no network and no Terminal."),
        String(localized: "If the Mac shows recoveryOS steps instead, finish them as the guide says, then try again."),
        String(localized: "On the first start of the new system, Wi-Fi may not work. Keep a network cable or a USB network adapter near."),
    ]
    public static let goBackSheetNever = String(localized: "Do not erase, format, or repartition the disk to get back. That removes files.")
    public static let goBackSheetHelp = String(localized: "Help, when these steps do not work:")

    public static let cancelledNotice = String(localized: "Canceled. If writing had already started, write the USB stick again before using it.")

    // Errors synthesised by the app (the helper provides its own messages)
    public static let helperCouldNotStart = String(localized: "The app is damaged: its build engine could not be started. Download it again.")
    public static let helperStoppedUnexpectedly = String(localized: "The build engine stopped unexpectedly.")
    public static let helperTooOld = String(localized: "This copy of the app is incomplete or out of date. Download it again.")
    public static let permissionFailed = String(localized: "macOS did not give permission to write to the USB stick.")
}

/// The texts that say what the USB stick or file is for.
public struct MediumText: Equatable, Sendable {
    public let save: String
    public let savePanel: String
    /// The name of the job for macOS's own list of what keeps the Mac awake.
    public let jobName: String
    public let building: String
    public let doneFile: String
    public let failed: String
    /// Added where the person decides or finishes; empty for an installer.
    public let note: String

    /// The done page of a stick, with the picked system's name where known.
    public func doneDrive(_ name: String?) -> String {
        guard !note.isEmpty else {
            return name.map { String(localized: "To install \($0), start the PC from the USB stick") } ?? Strings.doneMessageUSB
        }
        return name.map { String(localized: "To try \($0), start the PC from the USB stick") }
            ?? String(localized: "To try the system, start the PC from the USB stick")
    }

    public static let installer = MediumText(
        save: String(localized: "Save the Installer as a File…"),
        savePanel: String(localized: "Save the installer file"),
        jobName: String(localized: "Making a USB installer"),
        building: String(localized: "Making the installer"),
        doneFile: String(localized: "The installer file is saved"),
        failed: String(localized: "Could not make the installer"),
        note: "")

    /// A Bootables listing for which the helper reports no installer.
    public static let tryOnly = MediumText(
        save: String(localized: "Save the System as a File…"),
        savePanel: String(localized: "Save the system file"),
        jobName: String(localized: "Making a USB stick to try a system"),
        building: String(localized: "Making the system to try"),
        doneFile: String(localized: "The system file is saved"),
        failed: String(localized: "Could not make the system to try"),
        note: String(localized: "This starts the system so that you can try it. It may have no installer."))
}
