import Foundation

/// Which folder of the Mac the Try VM may share
/// (macos/docs/adr/0004-try-first-vm.md, "Shared folders"). Like the rest of
/// the core it returns codes only.
///
/// It judges the folder that is picked, not what is inside it. Whether a
/// symbolic link in a shared folder gives access outside it is unproven.
/// A folder can change after the check, so check it again before a VM start.
public enum TryVMFolderCheck {
    public enum Refusal: String, Equatable {
        case notAbsolute = "not-absolute"
        case missing = "missing"
        case notADirectory = "not-a-directory"
        case homeUnknown = "home-unknown"
        case filesystemRoot = "filesystem-root"
        case usersFolder = "users-folder"
        case homeFolder = "home-folder"
        case volumeRoot = "volume-root"
        case library = "library"
        case containsProtected = "contains-protected"
    }

    /// nil when the folder can be shared.
    /// - Parameters:
    ///   - home: the home folder of the person.
    ///   - volumeRoots: the mount points of the Mac's volumes.
    public static func refusal(for path: String, home: String, volumeRoots: [String]) -> Refusal? {
        guard path.hasPrefix("/") else { return .notAbsolute }
        guard home.hasPrefix("/") else { return .homeUnknown }

        let candidate = key(canonical(path))
        let users = key(canonical("/Users"))
        let homeKey = key(canonical(home))
        let volumes = volumeRoots.filter { $0.hasPrefix("/") }.map { key(canonical($0)) }
        let library = key(canonical(home + "/Library"))

        if candidate.isEmpty { return .filesystemRoot }
        if candidate == users { return .usersFolder }
        if candidate == homeKey { return .homeFolder }
        if volumes.contains(candidate) { return .volumeRoot }
        if candidate.starts(with: library) { return .library }
        if ([users, homeKey, library] + volumes).contains(where: { $0.starts(with: candidate) }) {
            return .containsProtected
        }

        var isDirectory: ObjCBool = false
        guard FileManager.default.fileExists(atPath: canonical(path), isDirectory: &isDirectory) else {
            return .missing
        }
        return isDirectory.boolValue ? nil : .notADirectory
    }

    /// The path with symbolic links and `..` resolved, and without the
    /// Data volume prefix.
    static func canonical(_ path: String) -> String {
        let resolved = resolve(path)
        let parts = components(resolved)
        let data = ["system", "volumes", "data"]
        guard key(resolved).starts(with: data) else { return resolved }
        return resolve("/" + parts.dropFirst(data.count).joined(separator: "/"))
    }

    /// The path as whole components, for a comparison without regard to case.
    static func key(_ path: String) -> [String] {
        components(path).map { $0.folding(options: .caseInsensitive, locale: nil) }
    }

    private static func components(_ path: String) -> [String] {
        path.split(separator: "/").map(String.init)
    }

    /// `realpath` of the longest part that exists, plus the rest as it is.
    /// `URL` and `NSString` are not used: they can drop `..` before they
    /// follow the link in front of it.
    private static func resolve(_ path: String) -> String {
        var head = components(path)
        var tail: [String] = []
        while !head.isEmpty {
            if let real = realpath("/" + head.joined(separator: "/"), nil) {
                defer { free(real) }
                return ([String(cString: real)] + tail).joined(separator: "/")
            }
            tail.insert(head.removeLast(), at: 0)
        }
        return "/" + tail.joined(separator: "/")
    }
}

/// The folders that the person picked for the Try VM.
public struct TryVMShareList: Equatable {
    public struct Folder: Equatable {
        /// The resolved path.
        public let path: String
        public var writable: Bool
    }

    public enum Removal: String, Equatable {
        case removed = "removed"
        /// The folder is still shared and stays in the list.
        case vmMustStop = "vm-must-stop"
        case notShared = "not-shared"
    }

    public private(set) var folders: [Folder] = []

    public init() {}

    /// Adds a folder that passes `TryVMFolderCheck`. A folder that is in the
    /// list already takes the new `writable` value.
    /// - Returns: why the folder was refused, or nil when it is in the list.
    public mutating func add(_ path: String, home: String, volumeRoots: [String],
                             writable: Bool = false) -> TryVMFolderCheck.Refusal? {
        if let refusal = TryVMFolderCheck.refusal(for: path, home: home, volumeRoots: volumeRoots) {
            return refusal
        }
        let folder = Folder(path: TryVMFolderCheck.canonical(path), writable: writable)
        if let index = index(of: folder.path) {
            folders[index] = folder
        } else {
            folders.append(folder)
        }
        return nil
    }

    /// False when the folder is not in the list.
    public mutating func setWritable(_ writable: Bool, for path: String) -> Bool {
        guard let index = index(of: path) else { return false }
        folders[index].writable = writable
        return true
    }

    /// - Parameter canDetach: whether the share can be taken from a running VM.
    public mutating func remove(_ path: String, vmRunning: Bool, canDetach: Bool) -> Removal {
        guard let index = index(of: path) else { return .notShared }
        if vmRunning && !canDetach { return .vmMustStop }
        folders.remove(at: index)
        return .removed
    }

    /// The stored path is tried as given first, so that a folder that was
    /// moved or replaced by a link can still be removed.
    private func index(of path: String) -> Int? {
        let given = TryVMFolderCheck.key(path)
        if let index = folders.firstIndex(where: { TryVMFolderCheck.key($0.path) == given }) {
            return index
        }
        let resolved = TryVMFolderCheck.key(TryVMFolderCheck.canonical(path))
        return folders.firstIndex { TryVMFolderCheck.key($0.path) == resolved }
    }
}
