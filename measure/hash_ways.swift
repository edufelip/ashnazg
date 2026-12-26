// Measurement only: the helper's hash call on a mapped file, and the same hash over 1 MiB reads.
import CryptoKit
import Foundation
let way = CommandLine.arguments[1], path = CommandLine.arguments[2]
let began = DispatchTime.now().uptimeNanoseconds
var text = ""
if way == "mapped" {
    text = SHA256.hash(data: try Data(contentsOf: URL(fileURLWithPath: path), options: .mappedIfSafe)).map { String(format: "%02x", $0) }.joined()
} else {
    let fd = open(path, O_RDONLY | O_NOFOLLOW); precondition(fd >= 0)
    var hasher = SHA256(); var buffer = [UInt8](repeating: 0, count: 1 << 20)
    while true {
        let count = read(fd, &buffer, buffer.count); precondition(count >= 0)
        if count == 0 { break }
        buffer.withUnsafeBytes { hasher.update(bufferPointer: UnsafeRawBufferPointer(rebasing: $0[0..<count])) }
    }
    text = hasher.finalize().map { String(format: "%02x", $0) }.joined()
}
print(Double(DispatchTime.now().uptimeNanoseconds - began) / 1e9, text)
