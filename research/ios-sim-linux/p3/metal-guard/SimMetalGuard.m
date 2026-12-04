//
// SimMetalGuard.m
//
// Keeps stock, unmodified Meer.app from freezing when it runs in an iOS
// Simulator whose host has no Metal (MTLCreateSystemDefaultDevice() == nil).
//
// Verified call chain in p3/apps/Meer.app/Frameworks/MapboxMaps.framework/
// MapboxMaps (x86_64, MapboxMaps 11.x).  Class names are the real ObjC names
// from the binary (`llvm-nm`, __objc_methlist):
//
//   CADisplayLink
//     -> -[MapboxMaps.MapView updateFromDisplayLink:]        (selref "draw")
//         -> -[MTKView draw]                                class _TtC10MapboxMaps9MetalView
//             -> -[MetalView drawRect:]                     calls [super drawRect:] + onRender()
//                 -> MapboxCoreMaps Metal renderer
//                     -> -[MetalView nextDrawable]          returns -[MTKView currentDrawable]
//                         -> -[CAMetalLayer nextDrawable]
//
// Why it deadlocks: a CAMetalLayer keeps a 3-slot in-flight semaphore for its
// drawables.  With no Metal service the first three -nextDrawable calls return
// nil (nothing is ever presented, so nothing releases a slot) and the fourth
// call blocks the main thread inside the layer.  The fix is to stop the frame
// from starting at all, at the top of the funnel (-[MTKView draw]) and at the
// Swift render callback (-drawRect:).  The -nextDrawable hook is only a
// last-resort safety net.
//
// Link safety: this image links Foundation + libobjc + libSystem ONLY, exactly
// like SimInspector.dylib.  Metal, MetalKit and QuartzCore are never linked:
// MTLCreateSystemDefaultDevice is resolved with dlsym() and every class with
// objc_getClass(), so DYLD_INSERT_LIBRARIES into a daemon without those
// frameworks (logd, trustd, ...) loads it cleanly instead of pulling MetalKit
// and QuartzCore into the process.
//
// Activation (opt-in): only when SIM_METAL_GUARD is set to something other
// than "0".  Anything else connects or returns and the image does nothing.
//   * if MTLCreateSystemDefaultDevice() is missing or returns nil -> no Metal;
//   * if neither MTKView nor CAMetalLayer is registered -> not a UI process
//     (logd/trustd), return before touching the runtime.
//
// Build: ./build-macos.sh   (x86_64 iOS simulator slice, matches Meer.app)
// Load:  DYLD_INSERT_LIBRARIES=<dir>/SimMetalGuard.dylib SIM_METAL_GUARD=1
//

#import <Foundation/Foundation.h>
#import <objc/message.h>
#import <objc/runtime.h>
#import <dlfcn.h>
#import <stdlib.h>
#import <string.h>

// CoreGraphics-free geometry: CGRect is two points, 32 bytes on x86_64.
typedef struct { double x, y; } SMGPoint;
typedef struct { double width, height; } SMGSize;
typedef struct { SMGPoint origin; SMGSize size; } SMGRect;

// MARK: - runtime helpers

static id SMGObject(id object, const char *selector) {
    return ((id (*)(id, SEL))objc_msgSend)(object, sel_registerName(selector));
}

// IMP and a typed method pointer are not compatible function types, and
// -Wcast-function-type-mismatch is an error under -Werror: go through a union.
typedef union { IMP imp; void (*call)(id, SEL); } SMGUnary;
typedef union { IMP imp; void (*call)(id, SEL, BOOL); } SMGFlag;
typedef union { IMP imp; id (*call)(id, SEL); } SMGValue;
typedef union { IMP imp; void (*call)(id, SEL, SMGRect); } SMGRectValue;

static IMP SMGOriginalDraw = NULL;
static IMP SMGOriginalSetPaused = NULL;
static IMP SMGOriginalStartAnimating = NULL;
static IMP SMGOriginalNextDrawable = NULL;
static IMP SMGOriginalMetalViewDrawRect = NULL;

static BOOL SMGNoDevice(id view) { return SMGObject(view, "device") == nil; }

// A view without a device must never enter a frame: skipping -draw stops the
// render funnel, skipping -startAnimating/setPaused: keeps its display link off.
static void SMGDraw(id self, SEL _cmd) {
    if (SMGNoDevice(self)) return;
    SMGUnary original = { .imp = SMGOriginalDraw };
    original.call(self, _cmd);
}

static void SMGSetPaused(id self, SEL _cmd, BOOL paused) {
    SMGFlag original = { .imp = SMGOriginalSetPaused };
    original.call(self, _cmd, SMGNoDevice(self) ? YES : paused);
}

static void SMGStartAnimating(id self, SEL _cmd) {
    if (SMGNoDevice(self)) return;
    SMGUnary original = { .imp = SMGOriginalStartAnimating };
    original.call(self, _cmd);
}

// Safety net: return nil instead of parking the main thread in the layer's
// 3-slot in-flight wait.
static id SMGNextDrawable(id self, SEL _cmd) {
    if (SMGNoDevice(self)) return nil;
    SMGValue original = { .imp = SMGOriginalNextDrawable };
    return original.call(self, _cmd);
}

// The Swift override is the render callback: it calls [super drawRect:] and
// then onRender(), which drives the MapboxCoreMaps renderer.
static void SMGMetalViewDrawRect(id self, SEL _cmd, SMGRect rect) {
    if (SMGNoDevice(self)) return;
    SMGRectValue original = { .imp = SMGOriginalMetalViewDrawRect };
    original.call(self, _cmd, rect);
}

// MARK: - install

static IMP SMGReplace(Class cls, const char *selector, IMP replacement) {
    Method method = class_getInstanceMethod(cls, sel_registerName(selector));
    if (method == NULL) return NULL;
    return method_setImplementation(method, replacement);
}

static BOOL SMGHasMetalDevice(void) {
    static void *resolved = NULL;
    static BOOL looked_up = NO;
    if (!looked_up) {
        resolved = dlsym(RTLD_DEFAULT, "MTLCreateSystemDefaultDevice");
        looked_up = YES;
    }
    if (resolved == NULL) return NO; // no Metal framework in this process
    id (*create)(void) = (id (*)(void))resolved;
    return create() != nil;
}

__attribute__((constructor))
static void SMGInstall(void) {
    const char *env = getenv("SIM_METAL_GUARD");
    if (env == NULL || env[0] == '\0' || strcmp(env, "0") == 0) return;

    // Daemons (logd, trustd) link neither MetalKit nor QuartzCore: zero work.
    Class mtkView = objc_getClass("MTKView");
    Class metalLayer = objc_getClass("CAMetalLayer");
    if (mtkView == Nil && metalLayer == Nil) return;

    if (SMGHasMetalDevice()) return; // real Metal host: do nothing at all

    if (mtkView != Nil) {
        SMGOriginalDraw = SMGReplace(mtkView, "draw", (IMP)SMGDraw);
        SMGOriginalSetPaused = SMGReplace(mtkView, "setPaused:", (IMP)SMGSetPaused);
        SMGOriginalStartAnimating = SMGReplace(mtkView, "startAnimating", (IMP)SMGStartAnimating);
    }
    if (metalLayer != Nil) {
        SMGOriginalNextDrawable = SMGReplace(metalLayer, "nextDrawable", (IMP)SMGNextDrawable);
    }

    // MapboxMaps is linked into Meer, so its Swift class is registered by now.
    Class metalView = objc_getClass("_TtC10MapboxMaps9MetalView");
    if (metalView != Nil) {
        SMGOriginalMetalViewDrawRect = SMGReplace(metalView, "drawRect:", (IMP)SMGMetalViewDrawRect);
    }

    NSLog(@"[SimMetalGuard] no Metal device: draw=%d paused=%d startAnimating=%d "
          @"nextDrawable=%d MetalView.drawRect=%d",
          SMGOriginalDraw != NULL, SMGOriginalSetPaused != NULL,
          SMGOriginalStartAnimating != NULL, SMGOriginalNextDrawable != NULL,
          SMGOriginalMetalViewDrawRect != NULL);
}
