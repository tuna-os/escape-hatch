import Foundation
import MacMoveCore

/// The words for each code of `MacCompatibility`, in the manner of MoveCopy.
extension MoveCopy {
    static func verdict(_ code: MacCompatibility.Verdict) -> String {
        switch code {
        case .go:
            return String(localized: "Nothing in this check stops it. No real Mac has proven it yet.")
        case .noGo:
            return String(localized: "Not possible on this Mac")
        case .notTested:
            return String(localized: "Not tested")
        }
    }

    static func reason(_ code: MacCompatibility.Reason) -> String {
        switch code {
        case .noUSBBoot:
            return String(localized: "A Mac with Apple silicon can't start a USB installer made for a PC.")
        case .noIntelInstaller:
            return String(localized: "This app can't install beside macOS on an Intel Mac yet.")
        case .modelNotListed:
            return String(localized: "This Mac model is not on the app's list of supported Macs.")
        case .modelUnknown:
            return String(localized: "The app can't tell which model this Mac is.")
        case .appCannotInstall:
            return String(localized: "This version of the app can't install a system on a Mac yet.")
        case .installTurnedOff, .writeTurnedOff:
            return ManagedPolicy.turnedOffText
        case .move(let refused):
            return refusal(refused)
        }
    }

    static func compatibilityStep(_ code: MacCompatibility.Step) -> String {
        switch code {
        case .fileVaultOn:
            return String(localized: "FileVault is on. Have your password and your FileVault recovery key before you change anything.")
        case .fileVaultUnknown:
            return String(localized: "The app can't tell if FileVault is on. Check in System Settings, Privacy & Security, before you change anything.")
        case .startupSecurityNone:
            return String(localized: "Hold Command and R while the Mac starts, to open macOS Recovery. In Startup Security Utility, choose No Security.")
        case .allowExternalBoot:
            return String(localized: "In Startup Security Utility, also allow the Mac to start from external media.")
        case .optionKeyBoot:
            return String(localized: "Hold the Option key while the Mac starts, and choose the USB stick.")
        case .recoveryApproval:
            return String(localized: "After the install, start the Mac in macOS Recovery and approve Linux with your password.")
        }
    }

    static func part(_ code: MacCompatibility.Part) -> String {
        switch code {
        case .wifi: return String(localized: "Wi-Fi")
        case .trackpad: return String(localized: "Trackpad")
        case .audio: return String(localized: "Audio")
        case .gpu: return String(localized: "Graphics")
        }
    }

    static func support(_ code: MacCompatibility.HardwareSupport) -> String {
        switch code {
        case .notTested: return String(localized: "Not tested")
        case .needsDriver: return String(localized: "Needs an extra driver")
        case .mayNeedDriver: return String(localized: "Can need an extra driver")
        case .needsFirmware: return String(localized: "Needs firmware from the macOS of this Mac")
        case .unfinished: return String(localized: "The Linux driver is not finished")
        }
    }

    static func alternative(_ code: MacCompatibility.Alternative) -> String {
        switch code {
        case .updateMacOS:
            return String(localized: "Update macOS to version 13.5 or later, then check again.")
        case .usbStickOnThisMac:
            return String(localized: "Start this Mac from a USB stick. This is not tested.")
        case .writeForAnotherComputer:
            return String(localized: "Write a USB installer for another computer.")
        case .keepMacOS:
            return String(localized: "Keep macOS as it is.")
        }
    }
}
