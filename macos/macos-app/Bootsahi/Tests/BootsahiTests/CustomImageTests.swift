@testable import MediaWriterCore
import XCTest

/// The form of a typed image and its signer, as in
/// linux/tests/test_custom_image.py and windows/.../CustomImageTests.cs.
final class CustomImageTests: XCTestCase {
    func testTheFormOfAnImage() {
        for image in ["ghcr.io/me/my-os", "quay.io/a/b/c:v1.2", "ghcr.io/me/my__os:Latest"] {
            XCTAssertTrue(CustomImage.isValidImage(image), image)
        }
        for image in ["", "my-os", "docker.io/me/my-os", "ghcr.io/my-os", "ghcr.io/Me/my-os", "ghcr.io/me/my-os\n",
                      "ghcr.io/me/my-os@sha256:ab", "ghcr.io/me/my-os:", " ghcr.io/me/my-os", "https://ghcr.io/me/my-os"] {
            XCTAssertFalse(CustomImage.isValidImage(image), image)
        }
    }

    func testTheFormOfASigner() {
        for signer in ["me/my-os", "Me/My.OS", "me/my-os@testing"] {
            XCTAssertTrue(CustomImage.isValidSigner(signer), signer)
        }
        for signer in ["", "me", "me/", "/os", "me--x/os", "me/..", "me/os/x", "me/os@", "me/os@a/b", "me/os@a..b",
                       "me/os@x.lock", "me/os@main:cosign.pub", "me/os\n"] {
            XCTAssertFalse(CustomImage.isValidSigner(signer), signer)
        }
    }

    func testOnlyAGhcrImageNamesItsDefaultSigner() {
        XCTAssertEqual(CustomImage.defaultSigner("ghcr.io/me/my-os:v1"), "me/my-os")
        XCTAssertEqual(CustomImage.defaultSigner("quay.io/me/my-os"), "")
        XCTAssertEqual(CustomImage.defaultSigner("ghcr.io/me/a/b"), "")
        XCTAssertEqual(CustomImage.defaultSigner("ghcr.io/me"), "")
    }

    func testASignatureMustAnswerTheQuestion() {
        func passes(_ image: String = "ghcr.io/me/my-os:latest", _ signedBy: String = "me/my-os",
                    _ method: String? = "keyless", _ digest: String? = "sha256:ab") -> Bool {
            CustomImage.accepts(SignatureEvent(image: image, signedBy: signedBy, method: method, platformDigest: digest),
                                image: "ghcr.io/me/my-os", signer: "me/my-os@testing")
        }
        XCTAssertTrue(passes())
        XCTAssertTrue(passes("ghcr.io/me/my-os:latest", "Me/My-OS"))
        XCTAssertFalse(passes("ghcr.io/me/my-os:v1"))
        XCTAssertFalse(passes("ghcr.io/me/my-os:latest", "someone/else"))
        XCTAssertFalse(passes("ghcr.io/me/my-os:latest", "me/my-os", "key"))
        XCTAssertFalse(passes("ghcr.io/me/my-os:latest", "me/my-os", "keyless", nil))
    }
}
