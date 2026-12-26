# Simulator HID contract: RuntimeRoot static-analysis findings

Paths below use `$R` for the absolute path of your private `ios-sim-linux` research directory. Expand it on the host before passing a path to the guest.

## Scope and evidence

This analysis used the iOS 26.5 RuntimeRoot read-only at:

`$R/iOS-26.5-universal.simruntime/Contents/Resources/RuntimeRoot`

The inspected binaries were `usr/libexec/backboardd`, `System/Library/PrivateFrameworks/SimulatorClient.framework/SimulatorClient`, `BackBoardHIDEventFoundation.framework/BackBoardHIDEventFoundation`, `BackBoardServices.framework/BackBoardServices`, and `System/Library/Frameworks/IOKit.framework/Versions/A/IOKit`. Commands included `/usr/bin/llvm-objdump-21 --macho --syms`, `--dylibs-used`, `--disassemble`, `--exports-trie`, plus `strings -a` and `rg -a`. The scan found no `SimulatorHID.framework` file in RuntimeRoot. The only RuntimeRoot binary containing the exact string `SIMULATOR_HID_SYSTEM_MANAGER` is `SimulatorClient`.

## Confirmed plugin loading contract

`backboardd` links `/System/Library/PrivateFrameworks/SimulatorClient.framework/SimulatorClient`; it does not import `SimulatorHID` symbols directly. The `SimulatorClient` function `_IndigoHIDSystemSpawnLoopback(IOHIDEventSystemRef)` (local symbol at text offset `0x2e19`) implements the plugin lookup:

1. It reads `getenv("SIMULATOR_HID_SYSTEM_MANAGER")`.
2. It turns that value into an `NSString` and passes it to `+[NSBundle bundleWithPath:]`. **The environment value is therefore a bundle path**, not a class name and not a symbol name. This path call is the observed loading mechanism; there is no direct `dlopen()` of a hard-coded `SimulatorHID.framework` path in this function.
3. It gets `[bundle principalClass]` and checks `+[class conformsToProtocol:@protocol(SimulatorClientHIDSystemManager)]`.
4. It allocates that principal class and invokes `-initUsingHIDService:error:` with the supplied `IOHIDEventSystemRef` and an `NSError **` out parameter. A non-null returned object is retained as the process-wide HID manager; null is treated as failure.

Relevant strings in `SimulatorClient` include `SIMULATOR_HID_SYSTEM_MANAGER`, `Failed to initialize HID services: SIMULATOR_HID_SYSTEM_MANAGER unset.`, `Failed to initialize HID services: Failed to bundle, %@`, `Failed to initialize HID services: Bundle %@ does not conform to the current protocol.`, `Initialized Simulator HID System Manager: %@`, and `SimulatorClientHIDSystemManager`.

## Complete provider-facing Objective-C contract found

There is one explicit provider protocol and one required instance method in the compiled protocol method list:

```objc
@protocol SimulatorClientHIDSystemManager <NSObject>
- (id)initUsingHIDService:(IOHIDEventSystemRef)hidEventSystem
                    error:(NSError * _Nullable __autoreleasing *)error;
@end
```

The recovered Objective-C method encoding is:

```text
@32@0:8^{__IOHIDEventSystem=}16^@24
```

That means object return; `self` at byte 0; `_cmd` at byte 8; opaque `IOHIDEventSystemRef` at byte 16; and `NSError **` at byte 24 on x86-64. In the call site, the HID event-system reference is passed in the first explicit argument register and the address of the error variable in the next. The framework's principal class name is not hard-coded in `SimulatorClient`; it comes from the bundle's `Info.plist` principal-class entry.

The selector inventory in the provider protocol contains only `initUsingHIDService:error:`. `bundleWithPath:`, `principalClass`, `conformsToProtocol:`, `alloc`, and memory-management calls are loader-side Objective-C operations, not extra provider protocol methods. The strings `interfaceCapabilities`, `details`, and `hidEventSystem` occur in `SimulatorClient`, but they are not entries in the provider protocol's one-method instance-method list and should not be implemented as required callbacks based on this evidence.

**Direct provider requirements recovered:**

- Objective-C protocol: `SimulatorClientHIDSystemManager`.
- Required selector: `initUsingHIDService:error:` with the encoding above.
- Required C functions exported by `SimulatorHID.framework`: **none observed**. `backboardd`/`SimulatorClient` obtain and call the bundle's principal Objective-C class rather than resolving provider C symbols.
- Required provider class name: **none hard-coded**; the bundle principal class is used.
- Required provider protocols beyond the named manager protocol: none observed. `NSObject` is the protocol parent.

## Display digitizer discovery and event route

The `backboardd` image contains `*** still waiting for a main screen digitizer -- %gs elapsed ***` and references `mainDisplayDigitizerService`, `mainDisplayPencilDigitizerService`, and `mainDisplayAOPDigitizerService`. The linked BackBoard HID code has a service discovery path with `registerIOHIDServicesCallback:matchingDictionary:target:refCon:` / `unregisterIOHIDServicesCallback:matchingDictionary:target:refCon:` and a `BKIOHIDServiceMatcher`. This is evidence that the missing digitizer is expected to appear as an IOHID service that BackBoard can match; a display entry from SimFramebuffer alone cannot satisfy that wait.

Static symbol/string evidence from this RuntimeRoot:

- IOKit exports `_IOHIDEventCreateDigitizerEvent`, `_IOHIDEventCreateDigitizerFingerEvent`, `_IOHIDEventCreateDigitizerFingerEventWithQuality`, `_IOHIDEventSystemRegisterServicesCallback`, `_IOHIDEventSystemConnectionDispatchEvent`, `_IOHIDEventSystemClientCreateSimpleClient`, and `_IOHIDEventSystemClientDispatchEvent`.
- BackBoard references `_IOHIDEventCreateDigitizerEvent` and `_BKSHIDEventSetDigitizerAttributes`. The string `BKSHIDEventSetDigitizerInfo` is not present in the inspected backboardd/framework binaries; the observed symbol is `BKSHIDEventSetDigitizerAttributes`.
- `BackBoardHIDEventFoundation` has a `BKIOHIDServiceMatcher` path and imports service matching/registration behavior. This aligns with service discovery rather than a direct exported `SimulatorHID` event callback contract.
- `IOHIDEventRef` and `IOHIDEventSystemRef` are opaque references in the available binaries. No public structure body or provider-side digitizer descriptor layout is embedded in the recovered manager protocol.

The provider protocol only hands the bundle an `IOHIDEventSystemRef`; it does **not** tell us from this RuntimeRoot whether Apple's provider registers a HID user device, inserts a service with an internal API, dispatches via an event-system connection, or uses a loopback Mach service. The shipped RuntimeRoot lacks the provider binary, so its internal service properties, sender ID/display UUID, digitizer descriptor, event phase/mask values, and touch injection implementation cannot be recovered from this evidence. No struct layout or undocumented function prototype should be guessed from symbol names alone.

## Implementer contract for the next step

1. Build a framework bundle whose `Info.plist` principal class conforms to `SimulatorClientHIDSystemManager` and implements the single initializer above. Set `SIMULATOR_HID_SYSTEM_MANAGER` to the full `.framework` bundle path visible to `backboardd`.
2. In that initializer, use the passed `IOHIDEventSystemRef` to create/register a service that BackBoard recognizes as the built-in main-screen touchscreen. This requirement follows from BackBoard's service matcher and the missing-main-digitizer wait, but the exact service properties still require provider-binary/API evidence.
3. Treat the accepted JSONL points in `hid.pipe` as logical points (0…402, 0…874). Convert to the digitizer coordinate space only after the provider's coordinate/property conventions are established; keep event dispatch on the HID system path, since UIKit/React Native must receive ordinary system digitizer events.
4. Before claiming actual taps/swipes, verify in a live simulator that the registered service clears the main digitizer wait, BackBoard matches it as the main screen service, and a began/moved/ended sequence reaches SpringBoard and a foreground app.

## Remaining concrete evidence request

To finish the event and descriptor portion, obtain the exact `SimulatorHID.framework` bundle selected by the simulator's `SIMULATOR_HID_SYSTEM_MANAGER` environment value from the matching Xcode/CoreSimulator host installation. Then inspect its principal class, method metadata, `__objc_methname`/`__objc_methtype`, bind table, and calls into IOKit. That is the missing binary needed to state the provider's exact digitizer service descriptor, event constructor prototype use, and delivery path rather than inferring them.
