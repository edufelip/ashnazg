// KeyProbe: Keychain generic-password persistence probe for the iOS Simulator (arm64).
//
// Launch 1 (no digest stored in NSUserDefaults yet):
//   - make a random, non-secret 32-char hex payload (16 random bytes)
//   - SecItemAdd it as a generic password
//   - read it back with SecItemCopyMatching and compare bytes
//   - store its SHA-256 and a marker in NSUserDefaults
//   - show identifier "probe-written"
//
// Launch 2 and later (digest stored):
//   - read the existing item FIRST with SecItemCopyMatching
//   - this path never calls SecItemAdd, SecItemUpdate or SecItemDelete
//   - compare the SHA-256 of the bytes read with the stored digest
//   - show identifier "probe-persisted" on match, otherwise "probe-error"
//
// Any failure shows identifier "probe-error" with the OSStatus number and
// Security's message text on the label.

#import <UIKit/UIKit.h>
#import <Security/Security.h>
#import <CommonCrypto/CommonDigest.h>

static NSString *const kKPService        = @"org.ashnazg.x86probe.keychain";
static NSString *const kKPAccount        = @"probe-payload";
static NSString *const kKPDefaultsDigest = @"org.ashnazg.x86probe.expectedSHA256";
static NSString *const kKPDefaultsMarker = @"org.ashnazg.x86probe.marker";
static NSString *const kKPMarkerValue    = @"keychain-probe-v1";

static NSString *const kKPWritten   = @"probe-written";
static NSString *const kKPPersisted = @"probe-persisted";
static NSString *const kKPError     = @"probe-error";

static NSString *KPHex(const uint8_t *bytes, size_t length) {
    NSMutableString *hex = [NSMutableString stringWithCapacity:length * 2];
    for (size_t i = 0; i < length; i++) {
        [hex appendFormat:@"%02x", bytes[i]];
    }
    return hex;
}

static NSString *KPSHA256Hex(NSData *data) {
    uint8_t digest[CC_SHA256_DIGEST_LENGTH];
    CC_SHA256(data.bytes, (CC_LONG)data.length, digest);
    return KPHex(digest, sizeof(digest));
}

static NSString *KPStatusText(OSStatus status) {
    NSString *message = CFBridgingRelease(SecCopyErrorMessageString(status, NULL));
    return [NSString stringWithFormat:@"OSStatus %d: %@", (int)status, message ?: @"(no message)"];
}

static NSMutableDictionary *KPItemQuery(void) {
    return [@{
        (__bridge NSString *)kSecClass:       (__bridge NSString *)kSecClassGenericPassword,
        (__bridge NSString *)kSecAttrService: kKPService,
        (__bridge NSString *)kSecAttrAccount: kKPAccount,
    } mutableCopy];
}

// Reads the item's data. Returns the Security status; *outValue is nil unless it is errSecSuccess.
static OSStatus KPReadItem(NSData **outValue) {
    NSMutableDictionary *query = KPItemQuery();
    query[(__bridge NSString *)kSecReturnData] = @YES;
    query[(__bridge NSString *)kSecMatchLimit] = (__bridge NSString *)kSecMatchLimitOne;

    CFTypeRef result = NULL;
    OSStatus status = SecItemCopyMatching((__bridge CFDictionaryRef)query, &result);
    *outValue = (__bridge_transfer NSData *)result;
    return status;
}

static void KPFirstLaunch(NSString **identifier, NSString **detail) {
    uint8_t raw[16];
    int random = SecRandomCopyBytes(kSecRandomDefault, sizeof(raw), raw);
    if (random != errSecSuccess) {
        *identifier = kKPError;
        *detail = [NSString stringWithFormat:@"First launch: SecRandomCopyBytes failed. %@", KPStatusText(random)];
        return;
    }
    NSData *payload = [KPHex(raw, sizeof(raw)) dataUsingEncoding:NSUTF8StringEncoding];
    NSString *digest = KPSHA256Hex(payload);

    NSMutableDictionary *add = KPItemQuery();
    add[(__bridge NSString *)kSecValueData] = payload;
    add[(__bridge NSString *)kSecAttrAccessible] = (__bridge NSString *)kSecAttrAccessibleAfterFirstUnlock;
    OSStatus status = SecItemAdd((__bridge CFDictionaryRef)add, NULL);
    if (status != errSecSuccess) {
        *identifier = kKPError;
        *detail = [NSString stringWithFormat:@"First launch: SecItemAdd failed. %@", KPStatusText(status)];
        return;
    }

    NSData *readBack = nil;
    status = KPReadItem(&readBack);
    if (status != errSecSuccess) {
        *identifier = kKPError;
        *detail = [NSString stringWithFormat:@"First launch: SecItemCopyMatching after add failed. %@", KPStatusText(status)];
        return;
    }
    if (![readBack isEqualToData:payload]) {
        *identifier = kKPError;
        *detail = @"First launch: bytes read back differ from bytes written.";
        return;
    }

    NSUserDefaults *defaults = NSUserDefaults.standardUserDefaults;
    [defaults setObject:digest forKey:kKPDefaultsDigest];
    [defaults setObject:kKPMarkerValue forKey:kKPDefaultsMarker];
    [defaults synchronize];

    *identifier = kKPWritten;
    *detail = [NSString stringWithFormat:@"Wrote and read back 32 hex chars of random data.\nSHA-256 %@", digest];
}

static void KPLaterLaunch(NSString *expectedDigest, NSString **identifier, NSString **detail) {
    // Read first. Nothing on this path writes to the Keychain.
    NSData *value = nil;
    OSStatus status = KPReadItem(&value);
    if (status != errSecSuccess) {
        *identifier = kKPError;
        *detail = [NSString stringWithFormat:@"Later launch: SecItemCopyMatching failed. %@", KPStatusText(status)];
        return;
    }

    NSString *actual = KPSHA256Hex(value);
    if (![actual isEqualToString:expectedDigest]) {
        *identifier = kKPError;
        *detail = [NSString stringWithFormat:@"Later launch: value read, but SHA-256 differs.\nexpected %@\nactual %@", expectedDigest, actual];
        return;
    }

    NSString *marker = [NSUserDefaults.standardUserDefaults stringForKey:kKPDefaultsMarker];
    *identifier = kKPPersisted;
    *detail = [NSString stringWithFormat:@"Read existing item without writing.\nSHA-256 matches stored digest.\nmarker %@", marker];
}

static void KPRunProbe(NSString **identifier, NSString **detail) {
    NSString *expectedDigest = [NSUserDefaults.standardUserDefaults stringForKey:kKPDefaultsDigest];
    if (expectedDigest.length == 0) {
        KPFirstLaunch(identifier, detail);
    } else {
        KPLaterLaunch(expectedDigest, identifier, detail);
    }
}

@interface KPAppDelegate : UIResponder <UIApplicationDelegate>
@end

@implementation KPAppDelegate
@end

@interface KPSceneDelegate : UIResponder <UIWindowSceneDelegate>
@property (nonatomic, strong) UIWindow *window;
@end

@implementation KPSceneDelegate

- (void)scene:(UIScene *)scene
    willConnectToSession:(UISceneSession *)session
                 options:(UISceneConnectionOptions *)connectionOptions {
    if (![scene isKindOfClass:UIWindowScene.class]) {
        return;
    }

    NSString *identifier = kKPError;
    NSString *detail = @"Probe did not run.";
    KPRunProbe(&identifier, &detail);

    UIViewController *controller = [[UIViewController alloc] init];
    controller.view.backgroundColor = UIColor.systemBackgroundColor;

    UILabel *label = [[UILabel alloc] init];
    label.translatesAutoresizingMaskIntoConstraints = NO;
    label.numberOfLines = 0;
    label.textAlignment = NSTextAlignmentCenter;
    label.font = [UIFont systemFontOfSize:17 weight:UIFontWeightRegular];
    label.text = [NSString stringWithFormat:@"%@\n%@", identifier, detail];
    label.isAccessibilityElement = YES;
    label.accessibilityIdentifier = identifier;
    label.accessibilityLabel = label.text;
    [controller.view addSubview:label];

    UILayoutGuide *safe = controller.view.safeAreaLayoutGuide;
    [NSLayoutConstraint activateConstraints:@[
        [label.centerXAnchor constraintEqualToAnchor:controller.view.centerXAnchor],
        [label.centerYAnchor constraintEqualToAnchor:controller.view.centerYAnchor],
        [label.leadingAnchor constraintGreaterThanOrEqualToAnchor:safe.leadingAnchor constant:16],
        [label.trailingAnchor constraintLessThanOrEqualToAnchor:safe.trailingAnchor constant:-16],
    ]];

    self.window = [[UIWindow alloc] initWithWindowScene:(UIWindowScene *)scene];
    self.window.rootViewController = controller;
    [self.window makeKeyAndVisible];
}

@end

int main(int argc, char *argv[]) {
    @autoreleasepool {
        return UIApplicationMain(argc, argv, nil, NSStringFromClass(KPAppDelegate.class));
    }
}
