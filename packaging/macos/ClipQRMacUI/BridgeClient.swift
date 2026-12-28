import AppKit
import Foundation

struct NetworkChoice: Identifiable, Equatable {
    let label: String
    let ip: String
    var id: String { ip }
}

struct QRResult: Equatable {
    let kind: String
    let payload: String
    let caption: String
    let matrix: [[Bool]]
    let activeShare: Bool
    let selectedIP: String?
    let interfaces: [NetworkChoice]
}

struct WifiInfo: Equatable {
    let ssid: String
    let security: String
    let needsPassword: Bool
    let password: String
}

enum QRRenderer {
    static func image(from matrix: [[Bool]], minSize: Int = 512) -> NSImage? {
        let n = matrix.count
        guard n > 0 else { return nil }
        let quiet = 4
        let modules = n + quiet * 2
        let scale = max(1, minSize / modules)
        let side = modules * scale

        let colorSpace = CGColorSpaceCreateDeviceRGB()
        guard let ctx = CGContext(
            data: nil,
            width: side,
            height: side,
            bitsPerComponent: 8,
            bytesPerRow: 0,
            space: colorSpace,
            bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
        ) else { return nil }

        ctx.setFillColor(CGColor(red: 1, green: 1, blue: 1, alpha: 1))
        ctx.fill(CGRect(x: 0, y: 0, width: side, height: side))

        ctx.setFillColor(CGColor(red: 0.082, green: 0.106, blue: 0.157, alpha: 1))
        for (rowIdx, row) in matrix.enumerated() {
            for (colIdx, dark) in row.enumerated() where dark {
                let x = (colIdx + quiet) * scale
                let y = side - (rowIdx + quiet + 1) * scale
                ctx.fill(CGRect(x: x, y: y, width: scale, height: scale))
            }
        }

        guard let cgImage = ctx.makeImage() else { return nil }
        return NSImage(cgImage: cgImage, size: NSSize(width: side, height: side))
    }

    static func pngData(from image: NSImage) -> Data? {
        guard let tiff = image.tiffRepresentation,
              let rep = NSBitmapImageRep(data: tiff) else { return nil }
        return rep.representation(using: .png, properties: [:])
    }
}

final class BridgeClient {
    private let executablePath: String
    private let bridgeArgs: [String]
    private var process: Process?
    private var stdinHandle: FileHandle?
    private let queue = DispatchQueue(label: "dev.clipqr.bridge")
    private var nextID = 1
    private var pending: [String: (Result<[String: Any], Error>) -> Void] = [:]
    private var buffer = Data()

    var onUploadEvent: ((String, [String: Any]) -> Void)?

    init(executablePath: String, bridgeArgs: [String]) {
        self.executablePath = executablePath
        self.bridgeArgs = bridgeArgs
    }

    func start() throws {
        if process?.isRunning == true { return }
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: executablePath)
        proc.arguments = bridgeArgs
        let inPipe = Pipe()
        let outPipe = Pipe()
        proc.standardInput = inPipe
        proc.standardOutput = outPipe
        proc.standardError = FileHandle.nullDevice

        outPipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let chunk = handle.availableData
            if chunk.isEmpty {
                outPipe.fileHandleForReading.readabilityHandler = nil
                return
            }
            self?.queue.async {
                self?.consume(chunk)
            }
        }

        try proc.run()
        self.process = proc
        self.stdinHandle = inPipe.fileHandleForWriting
    }

    func shutdown() {
        if process?.isRunning == true {
            send(op: "quit", params: [:]) { _ in }
            process?.terminate()
        }
        process = nil
        stdinHandle = nil
    }

    func send(
        op: String,
        params: [String: Any] = [:],
        completion: @escaping (Result<[String: Any], Error>) -> Void
    ) {
        queue.async {
            do {
                try self.start()
            } catch {
                DispatchQueue.main.async { completion(.failure(error)) }
                return
            }
            let id = String(self.nextID)
            self.nextID += 1
            var payload = params
            payload["id"] = id
            payload["op"] = op
            guard let data = try? JSONSerialization.data(withJSONObject: payload),
                  var line = String(data: data, encoding: .utf8) else {
                DispatchQueue.main.async {
                    completion(.failure(NSError(domain: "ClipQR", code: 1, userInfo: [
                        NSLocalizedDescriptionKey: "Failed to encode bridge request."
                    ])))
                }
                return
            }
            line.append("\n")
            self.pending[id] = completion
            if let bytes = line.data(using: .utf8) {
                self.stdinHandle?.write(bytes)
            }
        }
    }

    private func consume(_ chunk: Data) {
        buffer.append(chunk)
        while let newline = buffer.firstIndex(of: 0x0A) {
            let lineData = buffer.subdata(in: 0..<newline)
            buffer.removeSubrange(0...newline)
            guard !lineData.isEmpty,
                  let json = try? JSONSerialization.jsonObject(with: lineData) as? [String: Any] else {
                continue
            }
            if let event = json["event"] as? String {
                DispatchQueue.main.async {
                    self.onUploadEvent?(event, json)
                }
                continue
            }
            guard let id = json["id"] as? String,
                  let handler = pending.removeValue(forKey: id) else { continue }
            let ok = (json["ok"] as? Bool) ?? false
            if ok {
                let result = (json["result"] as? [String: Any]) ?? [:]
                DispatchQueue.main.async { handler(.success(result)) }
            } else {
                let message = (json["error"] as? String) ?? "Unknown error"
                let err = NSError(domain: "ClipQR", code: 2, userInfo: [
                    NSLocalizedDescriptionKey: message
                ])
                DispatchQueue.main.async { handler(.failure(err)) }
            }
        }
    }

    static func parseQRResult(_ dict: [String: Any]) -> QRResult? {
        guard let payload = dict["payload"] as? String,
              let rawMatrix = dict["matrix"] as? [[Bool]] else { return nil }
        let kind = (dict["kind"] as? String) ?? "text"
        let caption = (dict["caption"] as? String) ?? payload
        let activeShare = (dict["active_share"] as? Bool) ?? false
        let selectedIP = dict["selected_ip"] as? String
        let rawInterfaces = (dict["interfaces"] as? [[String: Any]]) ?? []
        let interfaces = rawInterfaces.compactMap { item -> NetworkChoice? in
            guard let label = item["label"] as? String,
                  let ip = item["ip"] as? String else { return nil }
            return NetworkChoice(label: label, ip: ip)
        }
        return QRResult(
            kind: kind,
            payload: payload,
            caption: caption,
            matrix: rawMatrix,
            activeShare: activeShare,
            selectedIP: selectedIP,
            interfaces: interfaces
        )
    }
}
