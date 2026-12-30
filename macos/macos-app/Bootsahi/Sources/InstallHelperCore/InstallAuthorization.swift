import Foundation
import Security

/// The administrator check. The signature check proves which program calls;
/// this proves that an administrator agreed to this install.
public enum InstallAuthorization {
    /// `reference` must live until the helper has answered.
    public struct Proof: @unchecked Sendable {
        let reference: AuthorizationRef
        public let form: Data
    }

    static let right = "system.privilege.admin"

    /// Asks for an administrator, and returns the proof for the helper. The
    /// caller keeps the reference until the helper has answered. Blocks.
    public static func request() -> Proof? {
        var reference: AuthorizationRef?
        guard AuthorizationCreate(nil, nil, [], &reference) == errAuthorizationSuccess, let reference else { return nil }
        var form = AuthorizationExternalForm()
        guard copyRight(reference), AuthorizationMakeExternalForm(reference, &form) == errAuthorizationSuccess else {
            AuthorizationFree(reference, [.destroyRights])
            return nil
        }
        return Proof(reference: reference, form: withUnsafeBytes(of: &form) { Data($0) })
    }

    public static func release(_ proof: Proof) { AuthorizationFree(proof.reference, [.destroyRights]) }

    /// The helper's side.
    public static func check(_ data: Data) -> Bool {
        var form = AuthorizationExternalForm()
        guard data.count == MemoryLayout<AuthorizationExternalForm>.size else { return false }
        withUnsafeMutableBytes(of: &form) { _ = data.copyBytes(to: $0) }
        var reference: AuthorizationRef?
        guard AuthorizationCreateFromExternalForm(&form, &reference) == errAuthorizationSuccess, let reference else { return false }
        defer { AuthorizationFree(reference, []) }
        return copyRight(reference)
    }

    private static func copyRight(_ reference: AuthorizationRef) -> Bool {
        right.withCString { name in
            var item = AuthorizationItem(name: name, valueLength: 0, value: nil, flags: 0)
            return withUnsafeMutablePointer(to: &item) { pointer in
                var rights = AuthorizationRights(count: 1, items: pointer)
                return AuthorizationCopyRights(reference, &rights, nil, [.extendRights, .interactionAllowed], nil)
                    == errAuthorizationSuccess
            }
        }
    }
}
