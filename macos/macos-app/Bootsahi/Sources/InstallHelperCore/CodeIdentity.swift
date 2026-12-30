import Foundation
import Security

/// Who signed a program, and the rule that says "ours".
public enum CodeIdentity {
    public struct Failure: Error, LocalizedError {
        public let errorDescription: String?
        init(_ text: String) { errorDescription = text }
    }

    /// The Team ID in this process's own signature. nil for an ad-hoc or
    /// self-signed build, which then has no install helper.
    public static func ownTeamID() -> String? {
        var code: SecCode?
        var staticCode: SecStaticCode?
        var info: CFDictionary?
        guard SecCodeCopySelf([], &code) == errSecSuccess, let code,
              SecCodeCopyStaticCode(code, [], &staticCode) == errSecSuccess, let staticCode,
              SecCodeCopySigningInformation(staticCode, SecCSFlags(rawValue: kSecCSSigningInformation), &info) == errSecSuccess,
              let team = (info as? [String: Any])?[kSecCodeInfoTeamIdentifier as String] as? String,
              isTeamID(team) else { return nil }
        return team
    }

    static func isTeamID(_ text: String) -> Bool {
        text.range(of: "\\A[A-Z0-9]{10}\\z", options: .regularExpression) != nil
    }

    /// Code with this identifier, signed with our team's Developer ID
    /// certificate from Apple. nil for a malformed team.
    public static func requirement(identifier: String, teamID: String) -> String? {
        guard isTeamID(teamID) else { return nil }
        return "anchor apple generic and identifier \"\(identifier)\""
            + " and certificate 1[field.1.2.840.113635.100.6.2.6] exists"
            + " and certificate leaf[field.1.2.840.113635.100.6.1.13] exists"
            + " and certificate leaf[subject.OU] = \"\(teamID)\""
    }

    /// Checks a bundle on disk: its signature, each nested program, each
    /// sealed resource, and the requirement.
    public static func verify(bundle: URL, requirement text: String) throws {
        var code: SecStaticCode?
        var requirement: SecRequirement?
        guard SecStaticCodeCreateWithPath(bundle as CFURL, [], &code) == errSecSuccess, let code,
              SecRequirementCreateWithString(text as CFString, [], &requirement) == errSecSuccess, let requirement
        else { throw Failure("The app's signature could not be read.") }
        let flags = SecCSFlags(rawValue: kSecCSCheckAllArchitectures | kSecCSCheckNestedCode
            | kSecCSStrictValidate | kSecCSRestrictSymlinks | kSecCSRestrictToAppLike)
        var error: Unmanaged<CFError>?
        guard SecStaticCodeCheckValidityWithErrors(code, flags, requirement, &error) == errSecSuccess else {
            let detail = error.map { String(describing: $0.takeRetainedValue()) } ?? "unknown error"
            throw Failure("The app's signature is not valid: \(detail)")
        }
    }
}
