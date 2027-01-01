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
        /// From `TryVMShareList`: inside or around a folder in the list.
        case overlapsShared = "overlaps-shared"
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
        // Protected whatever the caller lists: the Data volume holds every
        // home folder, and volumes are mounted in `/Volumes`. The first is
        // not passed through `canonical`, which would turn it into `/`.
        let mounts = [dataVolume, key("/Volumes")]
        if ([users, homeKey, library] + volumes + mounts).contains(where: { $0.starts(with: candidate) }) {
            return .containsProtected
        }

        var isDirectory: ObjCBool = false
        guard FileManager.default.fileExists(atPath: canonical(path), isDirectory: &isDirectory) else {
            return .missing
        }
        return isDirectory.boolValue ? nil : .notADirectory
    }

    private static let dataVolume = ["system", "volumes", "data"]

    /// The path with symbolic links and `..` resolved, and without the
    /// Data volume prefix.
    static func canonical(_ path: String) -> String {
        let resolved = resolve(path)
        let parts = components(resolved)
        guard key(resolved).starts(with: dataVolume) else { return resolved }
        return resolve("/" + parts.dropFirst(dataVolume.count).joined(separator: "/"))
    }

    /// The path as whole components, for a comparison without regard to case.
    static func key(_ path: String) -> [String] {
        components(path).map { $0.folding(options: .caseInsensitive, locale: nil) }
    }

    /// Whether two resolved paths name one folder. Case and Unicode form are
    /// not ignored here: some volumes tell such names apart. Other spellings
    /// are one folder only when the volume says it is the same file.
    static func isSameFolder(_ first: String, _ second: String) -> Bool {
        if components(first).map({ Array($0.utf8) }) == components(second).map({ Array($0.utf8) }) {
            return true
        }
        guard let id = fileID(first) else { return false }
        return id == fileID(second)
    }

    /// Whether the resolved path `inner` is below the resolved path `outer`.
    static func isInside(_ inner: String, _ outer: String) -> Bool {
        let parts = components(inner)
        let depth = components(outer).count
        guard parts.count > depth else { return false }
        return isSameFolder("/" + parts.prefix(depth).joined(separator: "/"), outer)
    }

    /// Device and file number. A link at the end is not followed.
    private static func fileID(_ path: String) -> [UInt64]? {
        guard let attributes = try? FileManager.default.attributesOfItem(atPath: path),
              let device = attributes[.systemNumber] as? NSNumber,
              let file = attributes[.systemFileNumber] as? NSNumber else { return nil }
        return [device.uint64Value, file.uint64Value]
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

/// The folders that the person picked for the Try VM. No folder in it is
/// inside another one, so each one's `writable` is the whole truth about it.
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
    /// list already takes the new `writable` value. A folder inside or around
    /// a listed one is refused with `overlapsShared`.
    /// - Returns: why the folder was refused, or nil when it is in the list.
    public mutating func add(_ path: String, home: String, volumeRoots: [String],
                             writable: Bool = false) -> TryVMFolderCheck.Refusal? {
        if let refusal = TryVMFolderCheck.refusal(for: path, home: home, volumeRoots: volumeRoots) {
            return refusal
        }
        let folder = Folder(path: TryVMFolderCheck.canonical(path), writable: writable)
        let same = index(of: folder.path)
        let overlaps = folders.indices.contains { index in
            index != same
                && (TryVMFolderCheck.isInside(folder.path, folders[index].path)
                    || TryVMFolderCheck.isInside(folders[index].path, folder.path))
        }
        if overlaps { return .overlapsShared }
        if let index = same {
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

    /// The path is tried as given first, so that a folder that was moved or
    /// replaced by a link can still be removed.
    private func index(of path: String) -> Int? {
        if let index = folders.firstIndex(where: { TryVMFolderCheck.isSameFolder($0.path, path) }) {
            return index
        }
        let resolved = TryVMFolderCheck.canonical(path)
        return folders.firstIndex { TryVMFolderCheck.isSameFolder($0.path, resolved) }
    }
}
