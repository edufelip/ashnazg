// Measurement only: the file work the native helper does before it starts the virtual machine.
// Same calls as Assets.swift and Runtime.swift. usage: helper_steps ROOTFS KERNEL COPY_PATH
import CryptoKit
import Foundation
func timed(_ name: String, _ work: () throws -> Void) rethrows {
    let began = DispatchTime.now().uptimeNanoseconds
    try work()
    print("PHASE \(name) \(Double(DispatchTime.now().uptimeNanoseconds - began) / 1e9)")
}
func digest(_ path: String) throws -> String {
    SHA256.hash(data: try Data(contentsOf: URL(fileURLWithPath: path), options: .mappedIfSafe)).map { String(format: "%02x", $0) }.joined()
}
let args = CommandLine.arguments
try timed("hash_kernel") { _ = try digest(args[2]) }
try timed("hash_rootfs") { _ = try digest(args[1]) }
try? FileManager.default.removeItem(atPath: args[3])
try timed("copy_rootfs") { try FileManager.default.copyItem(atPath: args[1], toPath: args[3]) }
