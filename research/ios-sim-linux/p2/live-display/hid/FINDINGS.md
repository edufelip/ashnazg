# SimulatorHID reverse-engineering findings

## Source inspected

Read-only inspection of:

`/Library/Developer/PrivateFrameworks/CoreSimulator.framework/Resources/Platforms/iphoneos/Library/Frameworks/SimulatorHID.framework/SimulatorHID`

The Apple binary is arm64. I used `nm -m`, `strings -a`, `otool -Iv`, and `otool -arch arm64 -tvV` to inspect imports, Objective-C method names, constant strings, and call sites. No simulator was booted.

## Virtual-service ABI recovered

`-[SimHIDVirtualService initWithIdentifier:eventSystem:callbackDelegate:]` builds a callback table on its stack and calls `__IOHIDServiceCreateVirtual` as:

```c
IOHIDServiceCreateVirtual(kCFAllocatorDefault, identifier, callbacks, 0, serviceObject)
```

The callback table is nine function pointers (`0x48` bytes on arm64), in this order:

1. open
2. close
3. copy property
4. set property
5. set event callback
6. schedule with dispatch queue
7. unschedule from dispatch queue
8. copy event
9. set output event callback

The four-argument `__IOHIDEventSystemAddService(eventSystem, service)` call registers the service; `-[SimHIDVirtualService dispatchEvent:]` calls `__IOHIDServiceDispatchEvent(service, event)`. The implementation resolves those private APIs with `dlsym(RTLD_DEFAULT, ...)`, provides the observed nine-slot table, retains the property dictionary in process state, registers once, and dispatches through the virtual service.

## Digitizer properties

The `createDigitizerForTargetID:withDisplayUID:isBuiltIn:` disassembly builds a six-entry properties dictionary. The literal keys recoverable in the binary are:

- `PrimaryUsagePage` — digitizer page `0x0D`
- `PrimaryUsage` — touchscreen usage `0x04` for the built-in screen path (the API also supports the alternate `0x02` usage)
- `Product`
- `Built-In` — value comes from `isBuiltIn`
- `DisplayIntegrated` — `true`
- `displayUUID` — value comes from `withDisplayUID`

The service identifier is `com.apple.SimulatorHID.ScreenTouchService.%@`, formatted with the display UID. The binary does not contain literal references to `ReportDescriptor`, `LocationID`, `ProductID`, `VendorID`, or `Transport` in this path; those keys are not included as supposedly recovered properties. The exact runtime object used as the `Product` value is not recoverable from the string table alone. The stand-in currently uses `Simulator Screen Touch Digitizer` for that value and `SIMHID_DISPLAY_UUID` (default `PurpleMain`) for the display UID.

## Digitizer event evidence and implementation

The Apple `__IOHIDEventFromIndigoHIDData` import table contains `IOHIDEventCreateDigitizerFingerEvent`, but not `IOHIDEventCreateDigitizerEvent`. Its digitizer branch calls the finger-event constructor directly. Other branches in that function do use `IOHIDEventAppendEvent` to assemble multi-part events, but the inspected digitizer branch does not show the proposed collection-parent-plus-finger-child sequence. Therefore that parent/child layout is not an exact observation of this Apple binary.

The requested stand-in constructs a digitizer parent and finger child, appends the child, sets the display-integrated, range, and touch fields, and dispatches the parent through `_IOHIDServiceDispatchEvent`. Its event ABI declarations match the exported IOKit signatures used by the stand-in. Apple’s direct finger-event route and the requested collection route are recorded separately so a live runtime check can establish whether this iOS 26.5 BackBoard requires the wrapper.

The JSONL reader waits for a pipe path to appear, then keeps polling through EOF and clears the stream state so appended lines remain readable. It continues to accept multiple touch sequences in one process.

## Build and artifact status

Built with the installed iPhoneSimulator SDK, targeting `x86_64-apple-ios13.0-simulator`. `lipo -archs` reports `x86_64`. `otool -L` reports only `Foundation`, `IOKit`, `CoreFoundation`, `libobjc`, and `libSystem` platform dependencies plus the framework install name. The Mac has no installed iOS 26.5 simulator SDK/runtime root, so the link was produced with the installed SDK and targets only stable framework dependencies. No live simulator validation was performed.
