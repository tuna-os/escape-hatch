import Foundation

/// Cuts a byte stream into lines. The last line may lack its newline.
public struct LineSplitter {
    private var buffer = Data()
    public init() {}

    public mutating func add(_ data: Data) -> [Data] {
        buffer.append(data)
        var lines: [Data] = []
        while let end = buffer.firstIndex(of: 0x0A) {
            lines.append(Data(buffer[buffer.startIndex..<end]))
            buffer = Data(buffer[buffer.index(after: end)...])
        }
        return lines
    }

    public mutating func finish() -> Data? {
        defer { buffer = Data() }
        return buffer.isEmpty ? nil : buffer
    }
}
