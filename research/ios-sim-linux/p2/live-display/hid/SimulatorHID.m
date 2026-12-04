#import <Foundation/Foundation.h>
#import <IOKit/IOKitLib.h>
#import <dlfcn.h>
#import <pthread.h>
#import <mach/mach_time.h>
#import <errno.h>
#import <math.h>
#import <stdio.h>
#import <stdlib.h>
#import <string.h>
#import <unistd.h>

typedef struct __IOHIDEventSystem *IOHIDEventSystemRef;
typedef struct __IOHIDService *IOHIDServiceRef;
typedef struct __IOHIDEvent *IOHIDEventRef;

@protocol SimulatorClientHIDSystemManager <NSObject>
- (instancetype)initUsingHIDService:(IOHIDEventSystemRef)hidService error:(NSError **)error;
@end

typedef IOHIDServiceRef (*IOHIDServiceCreateVirtualFn)(CFAllocatorRef, CFStringRef,
    const void *callbacks, uint32_t options, void *context);
typedef void (*IOHIDEventSystemAddServiceFn)(IOHIDEventSystemRef, IOHIDServiceRef);
typedef void (*IOHIDServiceDispatchEventFn)(IOHIDServiceRef, IOHIDEventRef);
typedef IOHIDEventRef (*IOHIDEventCreateDigitizerFingerEventFn)(CFAllocatorRef, uint64_t,
    uint32_t index, uint32_t identity, uint32_t eventMask,
    double x, double y, double z, double tipPressure, double twist,
    Boolean range, Boolean touch, uint32_t options);
typedef IOHIDEventRef (*IOHIDEventCreateKeyboardEventFn)(CFAllocatorRef, uint64_t timestamp,
    uint32_t usagePage, uint32_t usage, Boolean down, uint32_t options);
typedef void (*IOHIDEventAppendEventFn)(IOHIDEventRef, IOHIDEventRef, Boolean);
typedef void (*IOHIDEventSetIntegerValueFn)(IOHIDEventRef, uint32_t, int64_t);

/* IOKit private service callback table, recovered from Apple's arm64 caller.
 * The ABI is nine pointer-sized slots (0x48 bytes), in this exact order. */
typedef Boolean (*ServiceOpenCallback)(IOHIDServiceRef, void *context);
typedef void (*ServiceCloseCallback)(IOHIDServiceRef, void *context);
typedef CFTypeRef (*ServiceCopyPropertyCallback)(IOHIDServiceRef, void *context, CFStringRef key);
typedef Boolean (*ServiceSetPropertyCallback)(IOHIDServiceRef, void *context, CFStringRef key, CFTypeRef value);
typedef void (*ServiceSetEventCallback)(IOHIDServiceRef, void *context, void *callback, void *target, void *refcon);
typedef void (*ServiceScheduleCallback)(IOHIDServiceRef, void *context, dispatch_queue_t queue);
typedef void (*ServiceUnscheduleCallback)(IOHIDServiceRef, void *context, dispatch_queue_t queue);
typedef IOHIDEventRef (*ServiceCopyEventCallback)(IOHIDServiceRef, void *context, uint32_t type, uint64_t options, void *params);
typedef void (*ServiceSetOutputEventCallback)(IOHIDServiceRef, void *context, void *callback, void *target, void *refcon);
typedef struct {
  ServiceOpenCallback open;
  ServiceCloseCallback close;
  ServiceCopyPropertyCallback copyProperty;
  ServiceSetPropertyCallback setProperty;
  ServiceSetEventCallback setEventCallback;
  ServiceScheduleCallback scheduleWithDispatchQueue;
  ServiceUnscheduleCallback unscheduleFromDispatchQueue;
  ServiceCopyEventCallback copyEvent;
  ServiceSetOutputEventCallback setOutputEventCallback;
} SimHIDVirtualServiceCallbacks;
_Static_assert(sizeof(SimHIDVirtualServiceCallbacks) == 0x48, "private service callback ABI size");

enum { kDigitizerRange = 1u << 0, kDigitizerTouch = 1u << 1, kDigitizerPosition = 1u << 2 };
/* IOHIDEventFieldDigitizer values, from IOKit event ABI. */
enum {
  kIOHIDEventFieldDigitizerRange = 0x000b0008,
  kIOHIDEventFieldDigitizerTouch = 0x000b0009,
  kIOHIDEventFieldDigitizerCollection = 0x000b000a,
  kIOHIDEventFieldDigitizerDisplayIntegrated = 0x000b0019
};

static IOHIDEventSystemRef gEventSystem;
static IOHIDServiceRef gVirtualService;
static IOHIDServiceRef gKeyboardService;
static IOHIDEventSystemAddServiceFn gAddService;
static IOHIDServiceDispatchEventFn gDispatchEvent;
static IOHIDEventCreateDigitizerFingerEventFn gCreateFingerEvent;
static IOHIDEventCreateKeyboardEventFn gCreateKeyboardEvent;
static IOHIDEventAppendEventFn gAppendEvent;
static IOHIDEventSetIntegerValueFn gSetIntegerValue;
static NSDictionary *gDigitizerProperties;
static NSString *gDisplayUUID;
static pthread_t gPipeThread;
static int gThreadStarted;
static id gManager;

static void SimHIDLog(NSString *message) {
  NSLog(@"%@", message);
  const char *path = getenv("SIMHID_LOG");
  if (!path || !*path) return;
  FILE *f = fopen(path, "a");
  if (!f) return;
  fprintf(f, "%s\n", message.UTF8String ?: "SIMHID log encoding error");
  fclose(f);
}

static Boolean SimHIDServiceOpen(IOHIDServiceRef service __attribute__((unused)), void *context __attribute__((unused))) { return true; }
static void SimHIDServiceClose(IOHIDServiceRef service __attribute__((unused)), void *context __attribute__((unused))) {}
static CFTypeRef SimHIDCopyProperty(IOHIDServiceRef service __attribute__((unused)), void *context __attribute__((unused)), CFStringRef key) {
  id value = gDigitizerProperties[(__bridge NSString *)key];
  return value ? CFRetain((__bridge CFTypeRef)value) : NULL;
}
/* Separate property map: the digitizer dictionary must stay untouched, and the
 * keyboard service must not advertise a digitizer usage page. */
static CFTypeRef SimHIDCopyKeyboardProperty(IOHIDServiceRef service __attribute__((unused)), void *context __attribute__((unused)), CFStringRef key) {
  NSDictionary *properties = @{
    @"PrimaryUsagePage": @(0x01),
    @"PrimaryUsage": @(0x06),
    @"Built-In": @YES,
    @"Transport": @"Simulator",
    @"Product": @"Simulator Keyboard"
  };
  id value = properties[(__bridge NSString *)key];
  return value ? CFRetain((__bridge CFTypeRef)value) : NULL;
}
static Boolean SimHIDSetProperty(IOHIDServiceRef service __attribute__((unused)), void *context __attribute__((unused)), CFStringRef key __attribute__((unused)), CFTypeRef value __attribute__((unused))) {
  return false;
}
static void SimHIDSetEventCallback(IOHIDServiceRef service __attribute__((unused)), void *context __attribute__((unused)), void *callback __attribute__((unused)), void *target __attribute__((unused)), void *refcon __attribute__((unused))) {}
static void SimHIDSchedule(IOHIDServiceRef service __attribute__((unused)), void *context __attribute__((unused)), dispatch_queue_t queue __attribute__((unused))) {}
static void SimHIDUnschedule(IOHIDServiceRef service __attribute__((unused)), void *context __attribute__((unused)), dispatch_queue_t queue __attribute__((unused))) {}
static IOHIDEventRef SimHIDCopyEvent(IOHIDServiceRef service __attribute__((unused)), void *context __attribute__((unused)), uint32_t type __attribute__((unused)), uint64_t options __attribute__((unused)), void *params __attribute__((unused))) { return NULL; }
static void SimHIDSetOutputEventCallback(IOHIDServiceRef service __attribute__((unused)), void *context __attribute__((unused)), void *callback __attribute__((unused)), void *target __attribute__((unused)), void *refcon __attribute__((unused))) {}

static const SimHIDVirtualServiceCallbacks kServiceCallbacks = {
  SimHIDServiceOpen, SimHIDServiceClose, SimHIDCopyProperty, SimHIDSetProperty,
  SimHIDSetEventCallback, SimHIDSchedule, SimHIDUnschedule, SimHIDCopyEvent,
  SimHIDSetOutputEventCallback
};

static const SimHIDVirtualServiceCallbacks kKeyboardServiceCallbacks = {
  SimHIDServiceOpen, SimHIDServiceClose, SimHIDCopyKeyboardProperty, SimHIDSetProperty,
  SimHIDSetEventCallback, SimHIDSchedule, SimHIDUnschedule, SimHIDCopyEvent,
  SimHIDSetOutputEventCallback
};

static BOOL SimHIDResolvePrivateSymbols(NSError **error) {
  IOHIDServiceCreateVirtualFn createVirtual = (IOHIDServiceCreateVirtualFn)dlsym(RTLD_DEFAULT, "_IOHIDServiceCreateVirtual");
  gAddService = (IOHIDEventSystemAddServiceFn)dlsym(RTLD_DEFAULT, "_IOHIDEventSystemAddService");
  gDispatchEvent = (IOHIDServiceDispatchEventFn)dlsym(RTLD_DEFAULT, "_IOHIDServiceDispatchEvent");
  gCreateFingerEvent = (IOHIDEventCreateDigitizerFingerEventFn)dlsym(RTLD_DEFAULT, "IOHIDEventCreateDigitizerFingerEvent");
  gAppendEvent = (IOHIDEventAppendEventFn)dlsym(RTLD_DEFAULT, "IOHIDEventAppendEvent");
  gSetIntegerValue = (IOHIDEventSetIntegerValueFn)dlsym(RTLD_DEFAULT, "IOHIDEventSetIntegerValue");
  gCreateKeyboardEvent = (IOHIDEventCreateKeyboardEventFn)dlsym(RTLD_DEFAULT, "IOHIDEventCreateKeyboardEvent");
  if (!createVirtual || !gAddService || !gDispatchEvent ||
      !gCreateFingerEvent || !gAppendEvent || !gSetIntegerValue) {
    NSString *missing = [NSString stringWithFormat:@"%@%@%@%@%@%@",
      createVirtual ? @"" : @" _IOHIDServiceCreateVirtual",
      gAddService ? @"" : @" _IOHIDEventSystemAddService",
      gDispatchEvent ? @"" : @" _IOHIDServiceDispatchEvent",
      gCreateFingerEvent ? @"" : @" IOHIDEventCreateDigitizerFingerEvent",
      gAppendEvent ? @"" : @" IOHIDEventAppendEvent",
      gSetIntegerValue ? @"" : @" IOHIDEventSetIntegerValue"];
    SimHIDLog([NSString stringWithFormat:@"SIMHID required IOKit symbols missing:%@", missing]);
    if (error) *error = [NSError errorWithDomain:@"SimulatorHID" code:2 userInfo:@{NSLocalizedDescriptionKey: [NSString stringWithFormat:@"Missing required IOKit symbols:%@", missing]}];
    return NO;
  }
  IOHIDServiceCreateVirtualFn create = createVirtual;
  NSString *identifier = [NSString stringWithFormat:@"com.apple.SimulatorHID.ScreenTouchService.%@", gDisplayUUID];
  gVirtualService = create(kCFAllocatorDefault, (__bridge CFStringRef)identifier, &kServiceCallbacks, 0, (__bridge void *)gManager);
  if (!gVirtualService) {
    SimHIDLog(@"SIMHID _IOHIDServiceCreateVirtual returned NULL");
    if (error) *error = [NSError errorWithDomain:@"SimulatorHID" code:3 userInfo:@{NSLocalizedDescriptionKey: @"_IOHIDServiceCreateVirtual returned NULL"}];
    return NO;
  }
  gAddService(gEventSystem, gVirtualService);
  SimHIDLog([NSString stringWithFormat:@"SIMHID virtual digitizer registered service=%p", gVirtualService]);

  /* Keyboard is optional: a missing symbol or service must not break touch. */
  if (gCreateKeyboardEvent) {
    NSString *keyboardIdentifier = [NSString stringWithFormat:@"com.apple.SimulatorHID.KeyboardService.%@", gDisplayUUID];
    gKeyboardService = create(kCFAllocatorDefault, (__bridge CFStringRef)keyboardIdentifier,
        &kKeyboardServiceCallbacks, 0, (__bridge void *)gManager);
  }
  if (!gCreateKeyboardEvent || !gKeyboardService) {
    SimHIDLog([NSString stringWithFormat:@"SIMHID keyboard unavailable (createEvent=%p service=%p); touch only",
        (void *)gCreateKeyboardEvent, (void *)gKeyboardService]);
  } else {
    gAddService(gEventSystem, gKeyboardService);
    SimHIDLog([NSString stringWithFormat:@"SIMHID virtual keyboard registered service=%p", gKeyboardService]);
  }
  return YES;
}

static void SimHIDInject(NSString *phase, double px, double py) {
  if (!gVirtualService) return;
  double x = fmax(0.0, fmin(1.0, px / 402.0));
  double y = fmax(0.0, fmin(1.0, py / 874.0));
  Boolean range = YES, touch = YES;
  uint32_t mask = kDigitizerPosition;
  if ([phase isEqualToString:@"began"]) mask |= kDigitizerRange | kDigitizerTouch;
  else if ([phase isEqualToString:@"ended"]) { range = NO; touch = NO; mask = kDigitizerRange | kDigitizerTouch; }
  else if (![phase isEqualToString:@"moved"]) return;

  uint64_t timestamp = mach_absolute_time();
  IOHIDEventRef parent = gCreateFingerEvent(kCFAllocatorDefault, timestamp,
      0, 1, mask, x, y, 0.0, touch ? 1.0 : 0.0, 0.0, range, touch, 0);
  if (!parent) {
    SimHIDLog(@"SIMHID digitizer collection event creation failed");
    return;
  }
  IOHIDEventRef finger = gCreateFingerEvent(kCFAllocatorDefault, timestamp,
      0, 1, mask, x, y, 0.0, touch ? 1.0 : 0.0, 0.0, range, touch, 0);
  if (!finger) {
    SimHIDLog(@"SIMHID digitizer event creation failed");
    CFRelease(parent);
    return;
  }
  gSetIntegerValue(parent, kIOHIDEventFieldDigitizerCollection, 1);
  gSetIntegerValue(parent, kIOHIDEventFieldDigitizerDisplayIntegrated, 1);
  gSetIntegerValue(finger, kIOHIDEventFieldDigitizerDisplayIntegrated, 1);
  gAppendEvent(parent, finger, false);
  gDispatchEvent(gVirtualService, parent);
  SimHIDLog([NSString stringWithFormat:@"SIMHID dispatched phase=%@ x=%.4f y=%.4f", phase, x, y]);
  CFRelease(finger);
  CFRelease(parent);
}

static void SimHIDInjectKey(uint32_t usage, Boolean down) {
  if (!gKeyboardService || !gCreateKeyboardEvent) return;
  IOHIDEventRef ev = gCreateKeyboardEvent(kCFAllocatorDefault, mach_absolute_time(), 0x07, usage, down, 0);
  if (!ev) {
    SimHIDLog(@"SIMHID keyboard event creation failed");
    return;
  }
  gDispatchEvent(gKeyboardService, ev);
  SimHIDLog([NSString stringWithFormat:@"SIMHID dispatched key usage=%u down=%d", usage, down ? 1 : 0]);
  CFRelease(ev);
}

static void *SimHIDReadPipe(void *unused __attribute__((unused))) {
  @autoreleasepool {
    const char *path = getenv("SFB_HID_PIPE");
    if (!path || !*path) { SimHIDLog(@"SIMHID SFB_HID_PIPE unset"); return NULL; }
    FILE *f = NULL;
    while (!f) {
      f = fopen(path, "r");
      if (!f) usleep(10000);
    }
    char *line = NULL;
    size_t cap = 0;
    /* Torn appends: getline returns a partial line (no trailing \n) when it hits EOF mid-record.
     * Buffer it and only parse once the newline arrives, so a split "ended"/Shift-up is never lost. */
    char *pending = NULL;
    size_t pending_len = 0, pending_cap = 0;
    for (;;) {
      errno = 0;
      ssize_t n = getline(&line, &cap, f);
      if (n < 0) {
        if (feof(f)) { clearerr(f); usleep(10000); continue; }
        if (errno == EINTR) { clearerr(f); continue; }
        SimHIDLog([NSString stringWithFormat:@"SIMHID SFB_HID_PIPE read error: %s", strerror(errno)]);
        clearerr(f);
        usleep(10000);
        continue;
      }
      if (pending_len + (size_t)n > pending_cap) {
        size_t want = pending_cap ? pending_cap : 256;
        while (want < pending_len + (size_t)n) want *= 2;
        char *grown = realloc(pending, want);
        if (!grown) {
          SimHIDLog(@"SIMHID SFB_HID_PIPE line buffer allocation failed; dropping partial line");
          pending_len = 0;
          continue;
        }
        pending = grown;
        pending_cap = want;
      }
      memcpy(pending + pending_len, line, (size_t)n);
      pending_len += (size_t)n;
      if (pending[pending_len - 1] != '\n') continue;
      size_t record_len = pending_len;
      pending_len = 0;
      @autoreleasepool {
        NSData *data = [NSData dataWithBytes:pending length:(NSUInteger)record_len];
        id json = [NSJSONSerialization JSONObjectWithData:data options:0 error:nil];
        if (![json isKindOfClass:NSDictionary.class]) continue;
        id type = json[@"type"];
        if ([type isKindOfClass:NSString.class] && [type isEqualToString:@"key"]) {
          NSNumber *usage = json[@"usage"], *down = json[@"down"];
          if (![usage isKindOfClass:NSNumber.class] || ![down isKindOfClass:NSNumber.class]) continue;
          NSUInteger value = usage.unsignedIntegerValue;
          if (value < 1 || value > 255) continue;
          SimHIDInjectKey((uint32_t)value, down.boolValue ? YES : NO);
          continue;
        }
        NSString *phase = json[@"phase"];
        NSNumber *nx = json[@"x"], *ny = json[@"y"];
        if (![phase isKindOfClass:NSString.class] || ![nx isKindOfClass:NSNumber.class] || ![ny isKindOfClass:NSNumber.class]) continue;
        SimHIDInject(phase, nx.doubleValue, ny.doubleValue);
      }
    }
    free(line);
    free(pending);
  }
  return NULL;
}

@interface SimHIDSystem : NSObject <SimulatorClientHIDSystemManager>
@end

@implementation SimHIDSystem
- (instancetype)initUsingHIDService:(IOHIDEventSystemRef)hidService error:(NSError **)error {
  self = [super init];
  if (!self) return nil;
  gManager = self;
  gEventSystem = hidService;
  const char *displayUUID = getenv("SIMHID_DISPLAY_UUID");
  NSString *display = displayUUID && *displayUUID ? [NSString stringWithUTF8String:displayUUID] : @"PurpleMain";
  gDisplayUUID = display;
  gDigitizerProperties = @{
    @"PrimaryUsagePage": @0x0d,
    @"PrimaryUsage": @0x04,
    @"Product": @"Simulator Screen Touch Digitizer",
    @"Built-In": @YES,
    @"DisplayIntegrated": @YES
  };
  if (!SimHIDResolvePrivateSymbols(error)) return nil;
  if (pthread_create(&gPipeThread, NULL, SimHIDReadPipe, NULL) == 0) {
    gThreadStarted = 1;
    pthread_detach(gPipeThread);
  } else {
    SimHIDLog(@"SIMHID failed to start SFB_HID_PIPE reader");
  }
  return self;
}
@end
