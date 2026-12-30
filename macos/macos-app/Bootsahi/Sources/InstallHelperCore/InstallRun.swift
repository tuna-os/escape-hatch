import Foundation

/// One run of the backend. All state is on `queue`.
final class InstallRun {
    private let process = Process()
    private let input = Pipe()
    private let output = Pipe()
    private let queue: DispatchQueue
    private var splitter = LineSplitter()
    private var status: Int32?
    private var drained = false
    /// The EFI partition of a success result, and of no other line.
    private(set) var efiPartUUID: String?

    var onLine: ((Data) -> Void)?
    var onFinish: ((Int32) -> Void)?

    init(queue: DispatchQueue) { self.queue = queue }

    func start(_ staged: StagedApp, keepAwake: Bool) throws {
        staged.configure(process)
        process.standardInput = input
        process.standardOutput = output
        process.standardError = FileHandle.standardError
        output.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            if data.isEmpty { handle.readabilityHandler = nil }
            self?.queue.async { self?.read(data) }
        }
        process.terminationHandler = { [weak self] ended in
            let code = ended.terminationStatus
            self?.queue.async { self?.status = code; self?.finishIfDone() }
        }
        try process.run()
        if keepAwake {
            // As in asahi-installer's bootstrap; it ends with the backend.
            let awake = Process()
            awake.executableURL = URL(fileURLWithPath: "/usr/bin/caffeinate")
            awake.arguments = ["-dis", "-w", String(process.processIdentifier)]
            try? awake.run()
        }
    }

    func send(_ line: Data) {
        try? input.fileHandleForWriting.write(contentsOf: line + [0x0A])
    }

    /// The app went away. The backend gets end-of-file at its next question
    /// and stops there. It is never killed: it may be resizing a disk.
    func closeInput() { try? input.fileHandleForWriting.close() }

    private func read(_ data: Data) {
        for line in splitter.add(data) { deliver(line) }
        if data.isEmpty {
            if let rest = splitter.finish() { deliver(rest) }
            drained = true
            finishIfDone()
        }
    }

    private struct Result: Decodable {
        let event: String
        let status: String?
        let efiPartUuid: String?
    }

    private func deliver(_ line: Data) {
        guard !line.isEmpty else { return }
        if let result = try? JSONDecoder().decode(Result.self, from: line), result.event == "result" {
            efiPartUUID = result.status == "success" ? result.efiPartUuid : nil
        }
        onLine?(line)
    }

    private func finishIfDone() {
        guard drained, let status, let onFinish else { return }
        self.onFinish = nil
        onFinish(status)
    }
}
