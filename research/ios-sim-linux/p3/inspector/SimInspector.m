// SimInspector.dylib — injectable UIKit view-tree inspector for the Linux iOS
// Simulator. Agents and UI tests query visible elements by testID
// (accessibilityIdentifier), accessibilityLabel or visible text and get exact
// screen-point centres back, so nothing has to hardcode coordinates.
//
// The dylib links Foundation only: every UIKit class is looked up by name at
// runtime and every UIKit message goes through a typed objc_msgSend function
// pointer. That keeps DYLD_INSERT_LIBRARIES safe in any process — one without
// UIKit (or without the expected bundle id) never opens a listener.
//
// Enabled only when the launch environment sets SIM_INSPECTOR_PORT (loopback
// TCP, primary; no path-length limit) and/or SIM_INSPECTOR_SOCK (AF_UNIX,
// optional). Both unset: the dylib does nothing at all. SIM_INSPECTOR_APP
// (bundle id) narrows injection to one app when several guest processes are
// launched with the same environment.
//
// Protocol: one request per connection. Connect and send "tree\n", close the
// write half, or send nothing; the reply is a single JSON line:
//   {"ok":true,"count":N,"elements":[{"class":…,"id":…,…,"x":…,"cx":…}]}
//   {"error":"main_thread_timeout"} when the main queue is blocked > 3 s.

#import <Foundation/Foundation.h>
#import <objc/message.h>
#import <objc/runtime.h>
#include <arpa/inet.h>
#include <errno.h>
#include <math.h>
#include <netinet/in.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <sys/un.h>
#include <unistd.h>

static const NSUInteger kMaxDepth = 64;
static const NSUInteger kMaxNodes = 2000;

// CoreGraphics geometry without linking CoreGraphics: CGRect is two points,
// CGPoint/CGSize are two CGFloat (double on every 64-bit simulator).
typedef struct { double x, y; } SimPoint;
typedef struct { double width, height; } SimSize;
typedef struct { SimPoint origin; SimSize size; } SimRect;

#pragma mark - Runtime UIKit access

static id SimObject(id object, const char *selector) {
    return ((id (*)(id, SEL))objc_msgSend)(object, sel_registerName(selector));
}

static BOOL SimBool(id object, const char *selector) {
    return ((BOOL (*)(id, SEL))objc_msgSend)(object, sel_registerName(selector));
}

static double SimDouble(id object, const char *selector) {
    return ((double (*)(id, SEL))objc_msgSend)(object, sel_registerName(selector));
}

static SimRect SimRectOf(id object, const char *selector) {
#if defined(__x86_64__)
    return ((SimRect (*)(id, SEL))objc_msgSend_stret)(object, sel_registerName(selector));
#else
    return ((SimRect (*)(id, SEL))objc_msgSend)(object, sel_registerName(selector));
#endif
}

static SimRect SimConvertRect(id object, SimRect rect, id view) {
#if defined(__x86_64__)
    return ((SimRect (*)(id, SEL, SimRect, id))objc_msgSend_stret)(
        object, sel_registerName("convertRect:toView:"), rect, view);
#else
    return ((SimRect (*)(id, SEL, SimRect, id))objc_msgSend)(
        object, sel_registerName("convertRect:toView:"), rect, view);
#endif
}

static BOOL SimIsKindOf(id object, const char *className) {
    Class cls = objc_getClass(className);
    return cls != Nil && [object isKindOfClass:cls];
}

#pragma mark - Tree collection (main thread)

static NSArray *SimWindows(void) {
    Class application = objc_getClass("UIApplication");
    if (application == Nil) return @[];
    id app = ((id (*)(id, SEL))objc_msgSend)((id)application,
                                             sel_registerName("sharedApplication"));
    if (!app) return @[];

    NSMutableArray *windows = [NSMutableArray array];
    Class sceneClass = objc_getClass("UIWindowScene");
    NSSet *scenes = SimObject(app, "connectedScenes");
    if (sceneClass != Nil) {
        for (id scene in scenes) {
            if (![scene isKindOfClass:sceneClass]) continue;
            NSArray *sceneWindows = SimObject(scene, "windows");
            for (id window in sceneWindows) {
                if (![windows containsObject:window]) [windows addObject:window];
            }
        }
    }
    if (windows.count == 0) {
        id key = SimObject(app, "keyWindow");
        if (key) [windows addObject:key];
        NSArray *appWindows = SimObject(app, "windows");
        for (id window in appWindows) {
            if (![windows containsObject:window]) [windows addObject:window];
        }
    }
    return windows;
}

static double SimRound1(double value) { return round(value * 10.0) / 10.0; }

static void SimWalk(id view, NSMutableArray *out, NSUInteger depth) {
    if (depth > kMaxDepth || out.count >= kMaxNodes) return;
    if (SimBool(view, "isHidden") || SimDouble(view, "alpha") <= 0.01) return;

    // Window coordinates are screen coordinates once the window's own origin
    // is added; the second term is 0 for an ordinary full-screen window.
    SimRect bounds = SimRectOf(view, "bounds");
    SimRect frame = SimConvertRect(view, bounds, nil);
    id window = SimObject(view, "window");
    if (window) {
        SimRect windowFrame = SimRectOf(window, "frame");
        frame.origin.x += windowFrame.origin.x;
        frame.origin.y += windowFrame.origin.y;
    }
    if (frame.size.width <= 0.0 || frame.size.height <= 0.0) return;

    NSString *identifier = SimObject(view, "accessibilityIdentifier");
    NSString *label = SimObject(view, "accessibilityLabel");
    NSString *text = nil;
    NSString *placeholder = nil;
    if (SimIsKindOf(view, "UILabel")) {
        text = SimObject(view, "text");
    } else if (SimIsKindOf(view, "UITextField")) {
        text = SimObject(view, "text");
        placeholder = SimObject(view, "placeholder");
    } else if (SimIsKindOf(view, "UITextView")) {
        text = SimObject(view, "text");
    } else if (SimIsKindOf(view, "UIButton")) {
        text = SimObject(view, "currentTitle");
    }

    BOOL interactive = SimBool(view, "isUserInteractionEnabled");
    if (identifier.length || label.length || text.length || placeholder.length ||
        SimIsKindOf(view, "UIControl")) {
        NSMutableDictionary *element = [NSMutableDictionary dictionaryWithCapacity:11];
        element[@"class"] = NSStringFromClass([view class]);
        if (identifier.length) element[@"id"] = identifier;
        if (label.length) element[@"label"] = label;
        if (text.length) element[@"text"] = text;
        if (placeholder.length) element[@"placeholder"] = placeholder;
        element[@"interactive"] = @(interactive);
        element[@"x"] = @(SimRound1(frame.origin.x));
        element[@"y"] = @(SimRound1(frame.origin.y));
        element[@"w"] = @(SimRound1(frame.size.width));
        element[@"h"] = @(SimRound1(frame.size.height));
        element[@"cx"] = @(lround(frame.origin.x + frame.size.width / 2.0));
        element[@"cy"] = @(lround(frame.origin.y + frame.size.height / 2.0));
        [out addObject:element];
    }

    if (out.count >= kMaxNodes) return;
    NSArray *subviews = SimObject(view, "subviews");
    for (id subview in subviews) {
        SimWalk(subview, out, depth + 1);
        if (out.count >= kMaxNodes) return;
    }
}

static NSData *SimCaptureJSON(void) {
    NSMutableArray *elements = [NSMutableArray array];
    for (id window in SimWindows()) {
        SimWalk(window, elements, 0);
        if (elements.count >= kMaxNodes) break;
    }
    NSDictionary *root = @{ @"ok": @YES, @"count": @(elements.count), @"elements": elements };
    NSError *error = nil;
    NSData *data = [NSJSONSerialization dataWithJSONObject:root options:0 error:&error];
    if (!data) {
        const char *message = error.localizedDescription.UTF8String;
        fprintf(stderr, "siminspector: serialize failed: %s\n", message ? message : "unknown");
    }
    return data;
}

#pragma mark - Socket server (background queue)

static void SimSendAll(int fd, const void *bytes, size_t length) {
    const uint8_t *cursor = (const uint8_t *)bytes;
    while (length > 0) {
        ssize_t written = send(fd, cursor, length, 0);
        if (written < 0) {
            if (errno == EINTR) continue;
            return;
        }
        if (written == 0) return;
        cursor += written;
        length -= (size_t)written;
    }
}

static void SimServeConnection(int fd) {
    struct timeval receive = { 0, 250000 };
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &receive, sizeof receive);
    struct timeval send = { 2, 0 };
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &send, sizeof send);

    // One read covers all three client styles: a "tree\n" command, a closed
    // write half (read returns 0), or silence (the receive timeout fires).
    // Every one of them means "dump now".
    char request[256];
    ssize_t received = read(fd, request, sizeof request);
    (void)received;

    __block NSData *json = nil;
    dispatch_semaphore_t done = dispatch_semaphore_create(0);
    dispatch_async(dispatch_get_main_queue(), ^{
        json = SimCaptureJSON();
        dispatch_semaphore_signal(done);
    });

    if (dispatch_semaphore_wait(done, dispatch_time(DISPATCH_TIME_NOW, 3 * NSEC_PER_SEC)) != 0) {
        static const char timeout[] = "{\"error\":\"main_thread_timeout\"}\n";
        SimSendAll(fd, timeout, sizeof timeout - 1);
    } else if (json) {
        SimSendAll(fd, json.bytes, json.length);
        SimSendAll(fd, "\n", 1);
    } else {
        static const char failure[] = "{\"error\":\"serialize_failed\"}\n";
        SimSendAll(fd, failure, sizeof failure - 1);
    }
    close(fd);
}

static void SimServe(int listener) {
    for (;;) {
        int fd = accept(listener, NULL, NULL);
        if (fd < 0) {
            if (errno == EINTR || errno == ECONNABORTED) continue;
            if (errno == EMFILE || errno == ENFILE) {
                usleep(100000);
                continue;
            }
            fprintf(stderr, "siminspector: accept failed: %s\n", strerror(errno));
            return;
        }
#ifdef SO_NOSIGPIPE
        int one = 1;
        setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &one, sizeof one);
#endif
        SimServeConnection(fd);
    }
}

static int SimListenTCP(unsigned short port) {
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) {
        fprintf(stderr, "siminspector: loopback socket failed: %s\n", strerror(errno));
        return -1;
    }
    int one = 1;
    setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
#ifdef SO_NOSIGPIPE
    setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &one, sizeof one);
#endif
    struct sockaddr_in address;
    memset(&address, 0, sizeof address);
    address.sin_family = AF_INET;
    address.sin_port = htons(port);
    address.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (bind(fd, (struct sockaddr *)&address, sizeof address) < 0 || listen(fd, 8) < 0) {
        fprintf(stderr, "siminspector: bind 127.0.0.1:%u failed: %s\n", (unsigned)port, strerror(errno));
        close(fd);
        return -1;
    }
    return fd;
}

static int SimListenUNIX(const char *path) {
    struct sockaddr_un address;
    memset(&address, 0, sizeof address);
    address.sun_family = AF_UNIX;
    size_t length = strlen(path);
    if (length >= sizeof address.sun_path) {
        fprintf(stderr, "siminspector: SIM_INSPECTOR_SOCK is %zu bytes, sun_path allows %zu; use SIM_INSPECTOR_PORT\n",
                length, sizeof address.sun_path - 1);
        return -1;
    }
    memcpy(address.sun_path, path, length + 1);

    unlink(path);
    int fd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0) {
        fprintf(stderr, "siminspector: unix socket failed: %s\n", strerror(errno));
        return -1;
    }
#ifdef SO_NOSIGPIPE
    int one = 1;
    setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &one, sizeof one);
#endif
    if (bind(fd, (struct sockaddr *)&address, sizeof address) < 0 || listen(fd, 8) < 0) {
        fprintf(stderr, "siminspector: bind %s failed: %s\n", path, strerror(errno));
        close(fd);
        return -1;
    }
    chmod(path, 0600);
    return fd;
}

#pragma mark - Entry

// Both gates run on the main queue one second after load: constructor time is
// before the app's own libraries are registered, so UIApplication may not be
// resolvable yet.
static BOOL SimInspectorAllowed(void) {
    if (objc_getClass("UIApplication") == Nil) {
        fprintf(stderr, "siminspector: UIApplication unavailable, not a UIKit app; idle\n");
        return NO;
    }
    const char *expected_value = getenv("SIM_INSPECTOR_APP");
    NSString *actual = [NSBundle mainBundle].bundleIdentifier;
    // No --app: attach to any non-Apple app, never to the system daemons.
    if (!expected_value || !expected_value[0]) return ![actual hasPrefix:@"com.apple."];

    NSString *expected = [NSString stringWithUTF8String:expected_value];
    if (![actual isEqualToString:expected]) {
        fprintf(stderr, "siminspector: bundle %s != SIM_INSPECTOR_APP %s; idle\n",
                actual.UTF8String ?: "(none)", expected_value);
        return NO;
    }
    return YES;
}

__attribute__((constructor)) static void SimInspectorInit(void) {
    const char *port_value = getenv("SIM_INSPECTOR_PORT");
    const char *socket_path = getenv("SIM_INSPECTOR_SOCK");
    BOOL has_port = port_value && port_value[0] != '\0';
    BOOL has_socket = socket_path && socket_path[0] != '\0';
    if (!has_port && !has_socket) return;

    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(1 * NSEC_PER_SEC)),
                   dispatch_get_main_queue(), ^{
        if (!SimInspectorAllowed()) return;
        if (has_port) {
            dispatch_queue_t queue = dispatch_queue_create("dev.siminspector.port", DISPATCH_QUEUE_SERIAL);
            dispatch_async(queue, ^{
                long port = strtol(port_value, NULL, 10);
                if (port <= 0 || port > 65535) {
                    fprintf(stderr, "siminspector: bad SIM_INSPECTOR_PORT '%s'\n", port_value);
                    return;
                }
                int listener = SimListenTCP((unsigned short)port);
                if (listener < 0) return;
                fprintf(stderr, "siminspector: listening on 127.0.0.1:%ld\n", port);
                SimServe(listener);
            });
        }
        if (has_socket) {
            dispatch_queue_t queue = dispatch_queue_create("dev.siminspector.unix", DISPATCH_QUEUE_SERIAL);
            dispatch_async(queue, ^{
                int listener = SimListenUNIX(socket_path);
                if (listener < 0) return;
                fprintf(stderr, "siminspector: listening on %s\n", socket_path);
                SimServe(listener);
            });
        }
    });
}
