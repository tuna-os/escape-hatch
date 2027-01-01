import Foundation

/// An image that a person typed, with the GitHub repository that must have
/// signed it: the form of both fields, and whether the helper's answer to
/// `check-image` passes. A port of linux/tunaos_media_writer/custom_image.py
/// and windows/.../MediaWriter/CustomImage.cs; keep the three in step. The
/// helper decides about the image and its signature, and these rules are
/// never wider than its own.
public enum CustomImage {
    // ghcr.io or quay.io, a lowercase path of two or more parts, maybe a tag.
    // No digest: the helper pins the one that it checked.
    private static let imageForm =
        #"(?:ghcr\.io|quay\.io)/[a-z0-9]+(?:[._-]+[a-z0-9]+)*(?:/[a-z0-9]+(?:[._-]+[a-z0-9]+)*)+(?::[A-Za-z0-9_][A-Za-z0-9._-]{0,127})?"#
    private static let ownerForm = "[A-Za-z0-9][A-Za-z0-9-]{0,38}"
    private static let repositoryForm = "[A-Za-z0-9._-]{1,100}"
    // A branch name of one part. ":" would name a key file, which this app
    // does not take.
    private static let branchForm = "[A-Za-z0-9_][A-Za-z0-9._-]{0,99}"

    /// The whole text has the form. `\z`, not `$`, which would let a final
    /// newline through.
    private static func matches(_ text: String, _ form: String) -> Bool {
        text.range(of: "\\A(?:\(form))\\z", options: .regularExpression) != nil
    }

    public static func isValidImage(_ image: String) -> Bool { matches(image, imageForm) }

    /// OWNER/NAME or OWNER/NAME@BRANCH.
    public static func isValidSigner(_ signer: String) -> Bool {
        let parts = signer.split(separator: "@", maxSplits: 1, omittingEmptySubsequences: false).map(String.init)
        let names = parts[0].split(separator: "/", maxSplits: 1, omittingEmptySubsequences: false).map(String.init)
        guard names.count == 2, matches(names[0], ownerForm), !names[0].contains("--"),
              matches(names[1], repositoryForm), names[1] != ".", names[1] != ".."
        else { return false }
        guard parts.count == 2 else { return true }
        return matches(parts[1], branchForm) && !parts[1].contains("..")
            && !parts[1].hasSuffix(".") && !parts[1].hasSuffix(".lock")
    }

    /// The repository with the image's own name, for ghcr.io/OWNER/NAME. ""
    /// for any other image: its name does not say who built it.
    public static func defaultSigner(_ image: String) -> String {
        let host = "ghcr.io/"
        guard isValidImage(image), image.hasPrefix(host) else { return "" }
        let path = String(image.dropFirst(host.count).prefix { $0 != ":" })
        return isValidSigner(path) ? path : ""
    }

    /// A valid image as the helper reports it: always with a tag.
    public static func fullReference(_ image: String) -> String {
        !isValidImage(image) || image.contains(":") ? image : image + ":latest"
    }

    /// OWNER/NAME of a signer, without its branch.
    public static func signerRepository(_ signer: String) -> String {
        String(signer.prefix { $0 != "@" })
    }

    /// Exit 0 alone is not a pass: the event must answer what was asked.
    public static func accepts(_ signature: SignatureEvent, image: String, signer: String) -> Bool {
        signature.method == "keyless" && signature.image == fullReference(image)
            && signature.signedBy.lowercased() == signerRepository(signer).lowercased()
            && !(signature.platformDigest ?? "").isEmpty
    }
}
