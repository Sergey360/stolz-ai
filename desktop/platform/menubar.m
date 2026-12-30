// AppKit shell for the local .app. All task data stays in the service.
// Only the opaque instance name, translated menu text and notice indices cross this ABI.
#import <AppKit/AppKit.h>
#import <Carbon/Carbon.h>
#import <UserNotifications/UserNotifications.h>
#include <errno.h>
#include <fcntl.h>
#include <stdbool.h>
#include <stdint.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>

typedef void (*StolzCallback)(uint32_t, uint32_t);
static StolzCallback postEvent;
static EventHotKeyRef keyRef;
static EventHandlerRef handlerRef;
static int lockFD = -1;
static const OSType keyTag = 'Stlz';

static NSString *label(const char *text) {
    return text ? ([NSString stringWithUTF8String:text] ?: @"") : @"";
}

@interface StolzPanel : NSObject <UNUserNotificationCenterDelegate>
@property(nonatomic,strong) NSStatusItem *item;
@property(nonatomic,copy) NSString *wakeName;
@property(nonatomic,copy) NSString *session;
@property(nonatomic,strong) UNUserNotificationCenter *center;
@end

static StolzPanel *panel;

@implementation StolzPanel

// Wait until GPUI has created its NSApplication subclass before accessing
// the system notification service. Install the delegate before didFinish.
- (void)willLaunch:(NSNotification *)note {
    if ([NSBundle.mainBundle.bundleIdentifier isEqualToString:@"ai.stolz.desktop"]) {
        @try {
            self.center = [UNUserNotificationCenter currentNotificationCenter];
            self.center.delegate = self;
        } @catch (NSException *exception) {
            self.center = nil;
        }
    }
}

- (void)chosen:(NSMenuItem *)sender {
    if ((sender.tag >= 1 && sender.tag <= 5) || sender.tag == 11) postEvent((uint32_t)sender.tag, 0);
}

- (void)reopen:(NSNotification *)note {
    // Sender is not trusted. Ignore the payload, including any URLs or paths.
    postEvent(1, 0);
}

- (void)pause:(NSNotification *)note { postEvent(8, 0); }
- (void)resume:(NSNotification *)note { postEvent(9, 0); }
- (void)appearance:(NSNotification *)note {
    for (NSWindow *window in NSApp.windows) {
        if (!window.canBecomeMainWindow || window.miniaturized ||
            (window.styleMask & NSWindowStyleMaskFullScreen)) continue;
        NSScreen *screen = window.screen ?: NSScreen.mainScreen;
        if (!screen) continue;
        NSRect frame = [window constrainFrameRect:window.frame toScreen:screen];
        if (!NSEqualRects(frame, window.frame)) [window setFrame:frame display:YES];
    }
    postEvent(10, 0);
}

- (void)userNotificationCenter:(UNUserNotificationCenter *)center
        willPresentNotification:(UNNotification *)notification
        withCompletionHandler:(void (^)(UNNotificationPresentationOptions))done {
    done(UNNotificationPresentationOptionBanner | UNNotificationPresentationOptionList);
}

- (void)userNotificationCenter:(UNUserNotificationCenter *)center
        didReceiveNotificationResponse:(UNNotificationResponse *)response
        withCompletionHandler:(void (^)(void))done {
    if ([response.actionIdentifier isEqualToString:UNNotificationDefaultActionIdentifier]) {
        NSString *identifier = response.notification.request.identifier;
        NSString *prefix = [self.session stringByAppendingString:@"."];
        uint32_t token = 0;
        if ([identifier hasPrefix:prefix]) {
            NSString *suffix = [identifier substringFromIndex:prefix.length];
            unsigned long long parsed = 0;
            NSScanner *scanner = [NSScanner scannerWithString:suffix];
            if ([scanner scanUnsignedLongLong:&parsed] && scanner.isAtEnd && parsed <= UINT32_MAX) {
                token = (uint32_t)parsed;
            }
        }
        // A click after a restart always opens the inbox.
        postEvent(6, token);
    }
    done();
}
@end

void stolz_start_error(void) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        NSAlert *alert = [NSAlert new];
        alert.messageText = @"Stolz AI";
        alert.informativeText = @"Проверьте поддержку Metal и доступ к службе Stolz AI. При нескольких профилях укажите папку через --home. Чтобы открыть веб-интерфейс, выполните в Терминале команду ниже.\n\n"
                                 @"Check Metal support and access to the Stolz AI service. Use --home to select one of several profiles. For the browser, run this command in Terminal.\n\n"
                                 @"\"/Applications/Stolz AI.app/Contents/MacOS/StolzAI\" --web";
        [alert runModal];
    }
}

void stolz_prepare(StolzCallback callback) {
    postEvent = callback;
    panel = [StolzPanel new];
    panel.session = NSUUID.UUID.UUIDString;
    [NSNotificationCenter.defaultCenter addObserver:panel selector:@selector(willLaunch:)
        name:NSApplicationWillFinishLaunchingNotification object:nil];
}

static OSStatus hotkey(EventHandlerCallRef handler, EventRef event, void *unused) {
    EventHotKeyID fired = {0, 0};
    OSStatus status = GetEventParameter(event, kEventParamDirectObject, typeEventHotKeyID,
                                         NULL, sizeof(fired), NULL, &fired);
    if (status != noErr || fired.signature != keyTag || fired.id != 1 || !keyRef) {
        return eventNotHandledErr;
    }
    postEvent(1, 0);
    return noErr;
}

int32_t stolz_claim(const char *identity) {
    NSString *name = [@"ai.stolz.desktop." stringByAppendingString:label(identity)];
    NSString *path = [NSTemporaryDirectory() stringByAppendingPathComponent:name];
    lockFD = open(path.fileSystemRepresentation, O_CREAT | O_RDWR | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (lockFD < 0) return -1;
    struct stat attr;
    if (fstat(lockFD, &attr) != 0 || !S_ISREG(attr.st_mode) || attr.st_uid != geteuid()) {
        close(lockFD);
        lockFD = -1;
        return -1;
    }
    NSDistributedNotificationCenter *bus = NSDistributedNotificationCenter.defaultCenter;
    if (flock(lockFD, LOCK_EX | LOCK_NB) != 0) {
        int failure = errno;
        close(lockFD);
        lockFD = -1;
        if (failure != EWOULDBLOCK) return -1;
        [bus postNotificationName:name object:nil userInfo:nil deliverImmediately:YES];
        return 0;
    }
    // GPUI asks AppKit about window tabs even for the first single window.
    // AppKit would resolve the tab's default app image via IconServices on
    // the main thread. Supply the actual bundled artwork before any window.
    NSURL *resource = [NSBundle.mainBundle URLForResource:@"stolz" withExtension:@"icns"];
    NSData *artwork = resource ? [NSData dataWithContentsOfURL:resource] : nil;
    NSImage *icon = artwork ? [[NSImage alloc] initWithData:artwork] : nil;
    if (icon.isValid) [NSApp setApplicationIconImage:icon];

    panel.wakeName = name;
    [bus addObserver:panel selector:@selector(reopen:) name:name object:nil
         suspensionBehavior:NSNotificationSuspensionBehaviorCoalesce];
    NSNotificationCenter *workspace = NSWorkspace.sharedWorkspace.notificationCenter;
    for (NSNotificationName event in @[NSWorkspaceSessionDidResignActiveNotification, NSWorkspaceWillSleepNotification]) {
        [workspace addObserver:panel selector:@selector(pause:) name:event object:nil];
    }
    for (NSNotificationName event in @[NSWorkspaceSessionDidBecomeActiveNotification, NSWorkspaceDidWakeNotification]) {
        [workspace addObserver:panel selector:@selector(resume:) name:event object:nil];
    }
    [NSNotificationCenter.defaultCenter addObserver:panel selector:@selector(appearance:)
        name:NSApplicationDidChangeScreenParametersNotification object:nil];
    EventTypeSpec spec = {kEventClassKeyboard, kEventHotKeyPressed};
    InstallApplicationEventHandler(hotkey, 1, &spec, NULL, &handlerRef);
    return 1;
}

// Use an in-process template matching the workspace logo. Looking up the
// application icon can block the main thread waiting on the system icon service.
static NSImage *statusGlyph(void) {
    NSImage *image = [NSImage imageWithSize:NSMakeSize(18, 18)
                                   flipped:YES
                            drawingHandler:^BOOL(NSRect bounds) {
        NSBezierPath *mark = [NSBezierPath bezierPath];
        [mark moveToPoint:NSMakePoint(56, 5)];
        [mark lineToPoint:NSMakePoint(25, 5)];
        [mark curveToPoint:NSMakePoint(5, 23)
             controlPoint1:NSMakePoint(13.4, 5) controlPoint2:NSMakePoint(5, 12.6)];
        [mark curveToPoint:NSMakePoint(13.3, 37.5)
             controlPoint1:NSMakePoint(5, 29) controlPoint2:NSMakePoint(8.1, 34.2)];
        [mark lineToPoint:NSMakePoint(26.8, 24)];
        [mark lineToPoint:NSMakePoint(23, 24)];
        [mark curveToPoint:NSMakePoint(19.9, 21.3)
             controlPoint1:NSMakePoint(21, 24) controlPoint2:NSMakePoint(19.9, 22.9)];
        [mark curveToPoint:NSMakePoint(24, 18)
             controlPoint1:NSMakePoint(19.9, 19.5) controlPoint2:NSMakePoint(21.3, 18)];
        [mark lineToPoint:NSMakePoint(43, 18)];
        [mark closePath];

        NSBezierPath *bottom = [mark copy];
        NSAffineTransform *turn = [NSAffineTransform transform];
        turn.transformStruct = (NSAffineTransformStruct){-1, 0, 0, -1, 64, 64};
        [bottom transformUsingAffineTransform:turn];
        [mark appendBezierPath:bottom];

        [mark moveToPoint:NSMakePoint(15.2, 41)];
        [mark lineToPoint:NSMakePoint(35, 21.2)];
        [mark lineToPoint:NSMakePoint(49, 21.2)];
        [mark lineToPoint:NSMakePoint(29.2, 41)];
        [mark closePath];

        NSAffineTransform *fit = [NSAffineTransform transform];
        [fit translateXBy:NSMinX(bounds) yBy:NSMinY(bounds)];
        [fit scaleXBy:NSWidth(bounds) / 64.0 yBy:NSHeight(bounds) / 64.0];
        [mark transformUsingAffineTransform:fit];
        [NSColor.blackColor setFill];
        [mark fill];
        return YES;
    }];
    image.template = YES;
    return image;
}

uint32_t stolz_apply(bool tray, bool keys, bool alert, const char *tooltip) {
    if (!keys && keyRef) {
        UnregisterEventHotKey(keyRef);
        keyRef = NULL;
    }
    if (keys && !keyRef && handlerRef) {
        EventHotKeyID keyID = {keyTag, 1};
        if (RegisterEventHotKey(kVK_Space, controlKey | shiftKey, keyID,
                                GetApplicationEventTarget(), 0, &keyRef) != noErr) keyRef = NULL;
    }
    if (tray) {
        if (!panel.item) {
            panel.item = [NSStatusBar.systemStatusBar statusItemWithLength:NSVariableStatusItemLength];
            panel.item.button.image = statusGlyph();
            [panel.item.button setAccessibilityLabel:@"Stolz AI"];
            panel.item.button.imagePosition = NSImageLeft;
        }
        panel.item.button.toolTip = label(tooltip);
        panel.item.button.title = alert ? @" •" : @"";
        panel.item.menu = [[NSMenu alloc] initWithTitle:@"Stolz AI"];
        panel.item.menu.autoenablesItems = NO;
    } else if (panel.item) {
        [NSStatusBar.systemStatusBar removeStatusItem:panel.item];
        panel.item = nil;
    }
    return ((panel.item.button && panel.item.isVisible) ? 1u : 0u) | (keyRef ? 2u : 0u);
}

void stolz_row(uint32_t index, const char *title, bool checked) {
    if (index == 0) {
        [panel.item.menu addItem:NSMenuItem.separatorItem];
        return;
    }
    NSMenuItem *item = [[NSMenuItem alloc] initWithTitle:label(title)
                                                   action:@selector(chosen:) keyEquivalent:@""];
    item.target = panel;
    item.tag = index;
    item.enabled = YES;
    item.state = checked ? NSControlStateValueOn : NSControlStateValueOff;
    [panel.item.menu addItem:item];
}

void stolz_permission(void) {
    if (!panel.center) {
        postEvent(7, 0);
        return;
    }
    [panel.center requestAuthorizationWithOptions:UNAuthorizationOptionAlert
        completionHandler:^(BOOL granted, NSError *error) {
            if (!granted || error) postEvent(7, 0);
        }];
}

bool stolz_notice(uint32_t index, const char *title) {
    UNUserNotificationCenter *center = panel.center;
    if (!center) return false;
    NSString *identifier = [panel.session stringByAppendingFormat:@".%u", index];
    UNMutableNotificationContent *text = [UNMutableNotificationContent new];
    text.title = @"Stolz AI";
    text.body = label(title);
    [center getNotificationSettingsWithCompletionHandler:^(UNNotificationSettings *settings) {
        if (settings.authorizationStatus != UNAuthorizationStatusAuthorized &&
            settings.authorizationStatus != UNAuthorizationStatusProvisional) {
            postEvent(7, 0);
            return;
        }
        UNNotificationRequest *request = [UNNotificationRequest requestWithIdentifier:identifier
            content:text trigger:nil];
        [center addNotificationRequest:request withCompletionHandler:^(NSError *error) {
            if (error) postEvent(7, 0);
        }];
    }];
    return true;
}

void stolz_finish(void) {
    [NSDistributedNotificationCenter.defaultCenter removeObserver:panel];
    [NSWorkspace.sharedWorkspace.notificationCenter removeObserver:panel];
    [NSNotificationCenter.defaultCenter removeObserver:panel];
    if (panel.item) [NSStatusBar.systemStatusBar removeStatusItem:panel.item];
    panel.center.delegate = nil;
    if (keyRef) UnregisterEventHotKey(keyRef);
    if (handlerRef) RemoveEventHandler(handlerRef);
    if (lockFD >= 0) close(lockFD);
    panel = nil;
}
