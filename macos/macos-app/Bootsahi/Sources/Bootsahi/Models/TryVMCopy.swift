import Foundation
import MacMoveCore

/// The words for each code of the Try VM pieces of `MacMoveCore`, in the
/// manner of MoveCopy.
enum TryVMCopy {
    static func reason(_ code: TryVMEligibility.Reason) -> String {
        switch code {
        case .macOSTooOld:
            return String(localized: "This Mac needs macOS 13 or later to run Linux in a window.")
        case .macOSUnknown:
            return String(localized: "The app can't tell which version of macOS this Mac runs.")
        case .virtualizationUnsupported:
            return String(localized: "This Mac can't run a virtual machine.")
        case .memoryTooSmall:
            return String(localized: "This Mac has too little memory to run Linux in a window. It needs 8 GB or more.")
        case .memoryUnknown:
            return String(localized: "The app can't tell how much memory this Mac has.")
        case .diskTooSmall:
            return String(localized: "This Mac has too little free space to run Linux in a window. It needs about 110 GB free.")
        case .diskUnknown:
            return String(localized: "The app can't tell how much free space this Mac has.")
        }
    }

    static func offer(_ code: TryVMEligibility.Offer) -> String {
        switch code {
        case .usbStick:
            return String(localized: "Make a USB installer and start another computer from it.")
        case .installBesideMacOS:
            return String(localized: "Install Linux beside macOS and keep everything on this Mac.")
        case .keepMacOS:
            return String(localized: "Keep macOS as it is. Nothing changes.")
        }
    }

    static func refusal(_ code: TryVMPlan.Refusal) -> String {
        switch code {
        case .noSafeOption:
            return String(localized: "There is no Linux image for this kind of Mac that is safe to run in a window.")
        case .bareMetalImage:
            return String(localized: "This Linux image only starts directly on a Mac. It can't run in a window.")
        }
    }

    static func folder(_ code: TryVMFolderCheck.Refusal) -> String {
        switch code {
        case .notAbsolute, .missing:
            return String(localized: "That folder can't be found.")
        case .notADirectory:
            return String(localized: "That is a file, not a folder.")
        case .homeUnknown:
            return String(localized: "The app can't tell where your home folder is, so it can't check this folder.")
        case .filesystemRoot, .volumeRoot:
            return String(localized: "A whole disk can't be shared. Choose a folder.")
        case .usersFolder, .homeFolder:
            return String(localized: "Your whole home folder can't be shared. Choose a folder inside it.")
        case .library:
            return String(localized: "The Library folder holds private app data and can't be shared.")
        case .containsProtected:
            return String(localized: "This folder holds a private folder, such as Library, and can't be shared.")
        case .overlapsShared:
            return String(localized: "This folder overlaps a folder that is already shared.")
        }
    }

    static func unavailable(_ code: TryVMAppProposals.Unavailable.Code) -> String {
        switch code {
        case .noGuestBuild:
            return String(localized: "There is a Linux app for this one, but not for the kind of Linux that runs on this Mac.")
        }
    }
}
