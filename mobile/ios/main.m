// LocalForge Mobile 0.1.0-alpha — iOS companion app (UIKit + WKWebView).
//
// The shared mobile web UI (mobile/www) is bundled under LocalForge.app/www and
// served to the WKWebView from a loopback-only static server on 127.0.0.1:18767
// (stable origin so localStorage persists between launches). There is no
// on-device inference in this build: the UI runs in standalone/remote mode and
// talks directly to the llama.cpp (OpenAI-compatible) server configured in
// Settings. No account, no analytics, no third-party code.

#import <UIKit/UIKit.h>
#import <WebKit/WebKit.h>
#import <arpa/inet.h>
#import <errno.h>
#import <netinet/in.h>
#import <signal.h>
#import <stdio.h>
#import <string.h>
#import <sys/socket.h>
#import <sys/stat.h>
#import <sys/time.h>
#import <unistd.h>

#pragma mark - Loopback static file server

@interface LFStaticServer : NSObject
@property (nonatomic, readonly) int port;
- (BOOL)startWithRoot:(NSString *)root preferredPort:(int)preferredPort;
- (void)stop;
@end

@implementation LFStaticServer {
    NSString *_root;
    int _listenFd;
    BOOL _running;
    int _port;
}

- (int)port { return _port; }

- (instancetype)init {
    if ((self = [super init])) {
        _listenFd = -1;
        _port = 0;
    }
    return self;
}

- (BOOL)bindToPort:(int)port {
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) return NO;
    int one = 1;
    setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_len = sizeof(addr);
    addr.sin_family = AF_INET;
    addr.sin_port = htons((uint16_t)port);
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (bind(fd, (struct sockaddr *)&addr, sizeof(addr)) != 0) { close(fd); return NO; }
    if (listen(fd, 16) != 0) { close(fd); return NO; }
    socklen_t len = sizeof(addr);
    if (getsockname(fd, (struct sockaddr *)&addr, &len) != 0) { close(fd); return NO; }
    _port = ntohs(addr.sin_port);
    _listenFd = fd;
    return YES;
}

- (BOOL)startWithRoot:(NSString *)root preferredPort:(int)preferredPort {
    _root = [[root stringByStandardizingPath] copy];
    if (![self bindToPort:preferredPort]) {
        if (![self bindToPort:0]) return NO;
    }
    _running = YES;
    [NSThread detachNewThreadSelector:@selector(acceptLoop:) toTarget:self withObject:nil];
    return YES;
}

- (void)stop {
    _running = NO;
    int fd = _listenFd;
    if (fd >= 0) {
        shutdown(fd, SHUT_RDWR);
        close(fd);
        _listenFd = -1;
    }
}

- (void)acceptLoop:(id)unused {
    (void)unused;
    while (_running) {
        @autoreleasepool {
            int fd = _listenFd;
            if (fd < 0) break;
            int cfd = accept(fd, NULL, NULL);
            if (cfd < 0) {
                if (!_running) break;
                usleep(50000);
                continue;
            }
            [self serveClient:cfd];
            close(cfd);
        }
    }
}

- (void)writeAll:(int)fd data:(NSData *)data {
    const uint8_t *p = (const uint8_t *)data.bytes;
    size_t left = data.length;
    while (left > 0) {
        ssize_t w = send(fd, p, left, 0);
        if (w <= 0) {
            if (w < 0 && errno == EINTR) continue;
            break;
        }
        p += w;
        left -= (size_t)w;
    }
}

- (void)sendStatus:(int)fd code:(int)code body:(NSString *)body {
    NSData *b = [body dataUsingEncoding:NSUTF8StringEncoding];
    NSString *head = [NSString stringWithFormat:
        @"HTTP/1.1 %d %@\r\nContent-Type: text/plain; charset=utf-8\r\nContent-Length: %lu\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n",
        code, code == 404 ? @"Not Found" : (code == 403 ? @"Forbidden" : (code == 405 ? @"Method Not Allowed" : @"Bad Request")),
        (unsigned long)b.length];
    NSMutableData *out = [NSMutableData dataWithData:[head dataUsingEncoding:NSUTF8StringEncoding]];
    [out appendData:b];
    [self writeAll:fd data:out];
}

- (void)serveClient:(int)fd {
    int one = 1;
    setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &one, sizeof(one));
    struct timeval tv;
    tv.tv_sec = 5;
    tv.tv_usec = 0;
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));

    char req[4096];
    ssize_t n = recv(fd, req, sizeof(req) - 1, 0);
    if (n <= 0) return;
    req[n] = '\0';
    char method[16];
    char target[2048];
    method[0] = target[0] = '\0';
    if (sscanf(req, "%15s %2047s", method, target) != 2) return;
    if (strcmp(method, "GET") != 0) {
        [self sendStatus:fd code:405 body:@"Method Not Allowed"];
        return;
    }

    NSString *raw = [NSString stringWithCString:target encoding:NSUTF8StringEncoding];
    if (raw == nil) { [self sendStatus:fd code:400 body:@"Bad Request"]; return; }
    NSRange cut = [raw rangeOfString:@"?"];
    if (cut.location != NSNotFound) raw = [raw substringToIndex:cut.location];
    cut = [raw rangeOfString:@"#"];
    if (cut.location != NSNotFound) raw = [raw substringToIndex:cut.location];
    NSString *rel = [raw stringByRemovingPercentEncoding];
    if (rel == nil) rel = raw;
    while ([rel hasPrefix:@"/"]) rel = [rel substringFromIndex:1];
    if (rel.length == 0) rel = @"index.html";
    if ([rel containsString:@".."] || [rel containsString:@"\\"]) {
        [self sendStatus:fd code:403 body:@"Forbidden"];
        return;
    }

    NSString *file = [[_root stringByAppendingPathComponent:rel] stringByStandardizingPath];
    NSString *rootPrefix = [_root hasSuffix:@"/"] ? _root : [_root stringByAppendingString:@"/"];
    if (![file hasPrefix:rootPrefix]) {
        [self sendStatus:fd code:403 body:@"Forbidden"];
        return;
    }
    NSData *data = [NSData dataWithContentsOfFile:file options:0 error:nil];
    if (data == nil) {
        [self sendStatus:fd code:404 body:@"Not Found"];
        return;
    }

    NSString *ext = file.pathExtension.lowercaseString;
    NSString *type = @"application/octet-stream";
    if ([ext isEqualToString:@"html"] || [ext isEqualToString:@"htm"]) type = @"text/html; charset=utf-8";
    else if ([ext isEqualToString:@"js"]) type = @"application/javascript; charset=utf-8";
    else if ([ext isEqualToString:@"css"]) type = @"text/css; charset=utf-8";
    else if ([ext isEqualToString:@"png"]) type = @"image/png";
    else if ([ext isEqualToString:@"svg"]) type = @"image/svg+xml";
    else if ([ext isEqualToString:@"json"]) type = @"application/json; charset=utf-8";

    NSString *head = [NSString stringWithFormat:
        @"HTTP/1.1 200 OK\r\nContent-Type: %@\r\nContent-Length: %lu\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n",
        type, (unsigned long)data.length];
    NSMutableData *out = [NSMutableData dataWithData:[head dataUsingEncoding:NSUTF8StringEncoding]];
    [out appendData:data];
    [self writeAll:fd data:out];
}

- (void)dealloc {
    [self stop];
}

@end

#pragma mark - Root view controller (WKWebView host)

@interface LFViewController : UIViewController <WKNavigationDelegate, WKUIDelegate>
@property (nonatomic, copy) NSString *urlString;
@property (nonatomic, copy) NSString *localIndexPath;
@end

@implementation LFViewController {
    WKWebView *_webView;
}

- (void)viewDidLoad {
    [super viewDidLoad];
    UIColor *bg = [UIColor colorWithRed:7.0 / 255.0 green:9.0 / 255.0 blue:12.0 / 255.0 alpha:1.0];
    self.view.backgroundColor = bg;

    WKWebViewConfiguration *cfg = [[WKWebViewConfiguration alloc] init];
    cfg.allowsInlineMediaPlayback = YES;
    if (@available(iOS 14.0, *)) {
        cfg.defaultWebpagePreferences.allowsContentJavaScript = YES;
    }
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"
    cfg.preferences.javaScriptEnabled = YES;
#pragma clang diagnostic pop

    _webView = [[WKWebView alloc] initWithFrame:self.view.bounds configuration:cfg];
    _webView.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
    _webView.navigationDelegate = self;
    _webView.UIDelegate = self;
    _webView.backgroundColor = bg;
    _webView.opaque = YES;
    _webView.scrollView.backgroundColor = bg;
    _webView.scrollView.contentInsetAdjustmentBehavior = UIScrollViewContentInsetAdjustmentNever;
    _webView.scrollView.bounces = NO;
    _webView.allowsBackForwardNavigationGestures = NO;
    _webView.allowsLinkPreview = NO;
    [self.view addSubview:_webView];

    if (self.urlString.length > 0) {
        NSURL *url = [NSURL URLWithString:self.urlString];
        NSURLRequest *req = [NSURLRequest requestWithURL:url cachePolicy:NSURLRequestReloadIgnoringLocalCacheData timeoutInterval:15.0];
        [_webView loadRequest:req];
    } else if (self.localIndexPath.length > 0) {
        NSURL *file = [NSURL fileURLWithPath:self.localIndexPath];
        [_webView loadFileURL:file allowingReadAccessToURL:[file URLByDeletingLastPathComponent]];
    }
}

- (UIStatusBarStyle)preferredStatusBarStyle {
    return UIStatusBarStyleLightContent;
}

- (BOOL)isInternalURL:(NSURL *)url {
    NSString *host = url.host.lowercaseString ?: @"";
    NSString *scheme = url.scheme.lowercaseString ?: @"";
    if ([scheme isEqualToString:@"about"] || [scheme isEqualToString:@"data"] || [scheme isEqualToString:@"blob"]) return YES;
    if (([scheme isEqualToString:@"http"] || [scheme isEqualToString:@"https"])
        && ([host isEqualToString:@"127.0.0.1"] || [host isEqualToString:@"localhost"])) return YES;
    return NO;
}

- (void)openExternally:(NSURL *)url {
    NSString *scheme = url.scheme.lowercaseString ?: @"";
    if (![scheme isEqualToString:@"http"] && ![scheme isEqualToString:@"https"]) return;
    [[UIApplication sharedApplication] openURL:url options:@{} completionHandler:nil];
}

- (void)webView:(WKWebView *)webView decidePolicyForNavigationAction:(WKNavigationAction *)navigationAction decisionHandler:(void (^)(WKNavigationActionPolicy))decisionHandler {
    (void)webView;
    NSURL *url = navigationAction.request.URL;
    if (navigationAction.targetFrame == nil) {
        if (![self isInternalURL:url]) [self openExternally:url];
        decisionHandler(WKNavigationActionPolicyCancel);
        return;
    }
    if ([self isInternalURL:url]) {
        decisionHandler(WKNavigationActionPolicyAllow);
    } else {
        [self openExternally:url];
        decisionHandler(WKNavigationActionPolicyCancel);
    }
}

- (void)webView:(WKWebView *)webView didFailProvisionalNavigation:(WKNavigation *)navigation withError:(NSError *)error {
    (void)webView; (void)navigation;
    NSLog(@"[LocalForge] navigation failed: %@", error.localizedDescription);
}

- (void)webView:(WKWebView *)webView didFailNavigation:(WKNavigation *)navigation withError:(NSError *)error {
    (void)webView; (void)navigation;
    NSLog(@"[LocalForge] navigation failed: %@", error.localizedDescription);
}

- (void)webView:(WKWebView *)webView runJavaScriptAlertPanelWithMessage:(NSString *)message initiatedByFrame:(WKFrameInfo *)frame completionHandler:(void (^)(void))completionHandler {
    (void)webView; (void)frame;
    UIAlertController *alert = [UIAlertController alertControllerWithTitle:@"LocalForge" message:message preferredStyle:UIAlertControllerStyleAlert];
    [alert addAction:[UIAlertAction actionWithTitle:@"OK" style:UIAlertActionStyleDefault handler:^(UIAlertAction *a) { (void)a; completionHandler(); }]];
    [self presentViewController:alert animated:YES completion:nil];
}

@end

#pragma mark - App delegate

@interface LFAppDelegate : UIResponder <UIApplicationDelegate>
@property (nonatomic, strong) UIWindow *window;
@property (nonatomic, strong) LFStaticServer *server;
@end

@implementation LFAppDelegate

- (BOOL)application:(UIApplication *)application didFinishLaunchingWithOptions:(NSDictionary *)launchOptions {
    (void)application; (void)launchOptions;
    signal(SIGPIPE, SIG_IGN);
    self.window = [[UIWindow alloc] initWithFrame:[[UIScreen mainScreen] bounds]];
    self.window.backgroundColor = [UIColor colorWithRed:7.0 / 255.0 green:9.0 / 255.0 blue:12.0 / 255.0 alpha:1.0];

    LFViewController *vc = [[LFViewController alloc] init];
    NSString *www = [[NSBundle mainBundle] pathForResource:@"www" ofType:nil];
    self.server = [[LFStaticServer alloc] init];
    if (www.length > 0 && [self.server startWithRoot:www preferredPort:18767]) {
        vc.urlString = [NSString stringWithFormat:@"http://127.0.0.1:%d/", self.server.port];
        NSLog(@"[LocalForge] serving %@ at %@", www, vc.urlString);
    } else if (www.length > 0) {
        vc.localIndexPath = [www stringByAppendingPathComponent:@"index.html"];
        NSLog(@"[LocalForge] loopback server unavailable; loading %@ directly", vc.localIndexPath);
    } else {
        NSLog(@"[LocalForge] bundled www directory is missing");
    }

    self.window.rootViewController = vc;
    [self.window makeKeyAndVisible];
    return YES;
}

- (void)applicationWillTerminate:(UIApplication *)application {
    (void)application;
    [self.server stop];
}

@end

int main(int argc, char *argv[]) {
    @autoreleasepool {
        return UIApplicationMain(argc, argv, nil, NSStringFromClass([LFAppDelegate class]));
    }
}
