// p3/net-probe: which networking layer works inside Darling + iOS 26.5 RuntimeRoot?
// L1 getifaddrs, L2 raw TCP (1.1.1.1:80), L3 getaddrinfo + /etc/resolv.conf,
// L4 NSURLSession (http://1.1.1.1, http://example.com, https://example.com),
// L5 SCNetworkReachability + nw_path_monitor.
// Every layer that can block runs in a forked child, so nothing can hang the probe.
// Runs as an x86_64 iOS-simulator binary under `darling exec` (no simulator boot).

#include <arpa/inet.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <ifaddrs.h>
#include <net/if.h>
#include <netdb.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <sys/types.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <unistd.h>

// no Apple SDK headers here: the ObjC entry points are lazy-bound at first call,
// after the framework itself is dlopen()ed.
typedef struct objc_object *id;
typedef struct objc_selector *SEL;
extern id objc_msgSend(id, SEL, ...);
extern SEL sel_registerName(const char *);
extern Class objc_getClass(const char *);

typedef void *dispatch_semaphore_t;
extern dispatch_semaphore_t dispatch_semaphore_create(long);
extern long dispatch_semaphore_wait(dispatch_semaphore_t, long long);
extern long dispatch_semaphore_signal(dispatch_semaphore_t);
extern long long dispatch_time(long long, long long);
extern void *dispatch_get_global_queue(long, unsigned long);
#define DISPATCH_TIME_NOW 0LL
#define NP_SEC 1000000000LL

static id cls(const char *n) { return (id) objc_getClass(n); }
static SEL sl(const char *n) { return sel_registerName(n); }
static id m0(id o, const char *s) { return ((id (*)(id, SEL)) objc_msgSend)(o, sl(s)); }
static id m1(id o, const char *s, id a) { return ((id (*)(id, SEL, id)) objc_msgSend)(o, sl(s), a); }
static long mlen(id o, const char *s) { return ((long (*)(id, SEL)) objc_msgSend)(o, sl(s)); }
static const char *mstr(id o, const char *s) { return ((const char *(*)(id, SEL)) objc_msgSend)(o, sl(s)); }

static id nsstr(const char *s)
{
	return ((id (*)(id, SEL, const char *)) objc_msgSend)(cls("NSString"),
	    sl("stringWithUTF8String:"), s);
}

static double now_ms(void)
{
	struct timeval tv;
	gettimeofday(&tv, NULL);
	return tv.tv_sec * 1000.0 + tv.tv_usec / 1000.0;
}

static const char *famname(int f)
{
	switch (f) {
	case AF_INET: return "AF_INET";
	case AF_INET6: return "AF_INET6";
	case AF_LINK: return "AF_LINK";
	default: return "AF_OTHER";
	}
}

// ---------------------------------------------------------------- L1 getifaddrs
static int layer_l1(void)
{
	struct ifaddrs *ifs = NULL;
	int n = 0, with_addr = 0;

	printf("--- L1 getifaddrs ---\n");
	if (getifaddrs(&ifs) != 0) {
		printf("getifaddrs rc=-1 errno=%d (%s)\n", errno, strerror(errno));
		printf("L1 verdict: FAIL\n");
		return 1;
	}
	for (struct ifaddrs *i = ifs; i; i = i->ifa_next) {
		char addr[INET6_ADDRSTRLEN];
		int fam = i->ifa_addr ? i->ifa_addr->sa_family : -1;
		unsigned f = i->ifa_flags;

		snprintf(addr, sizeof addr, "-");
		if (fam == AF_INET) {
			inet_ntop(AF_INET, &((struct sockaddr_in *) i->ifa_addr)->sin_addr, addr, sizeof addr);
			with_addr++;
		} else if (fam == AF_INET6) {
			inet_ntop(AF_INET6, &((struct sockaddr_in6 *) i->ifa_addr)->sin6_addr, addr, sizeof addr);
			with_addr++;
		}
		printf("%-10s %-8s flags=0x%08x%s%s%s addr=%s\n", i->ifa_name ? i->ifa_name : "(null)",
		    famname(fam), f, (f & IFF_UP) ? " UP" : "", (f & IFF_RUNNING) ? " RUNNING" : "",
		    (f & IFF_LOOPBACK) ? " LOOPBACK" : "", addr);
		n++;
	}
	freeifaddrs(ifs);
	printf("entries=%d with_ip=%d\n", n, with_addr);
	printf("L1 verdict: %s\n", (n > 0 && with_addr > 0) ? "PASS" : "FAIL");
	return (n > 0 && with_addr > 0) ? 0 : 1;
}

// ---------------------------------------------------------------- L2 raw TCP
static int layer_l2(void)
{
	struct sockaddr_in sa;
	struct pollfd pfd;
	socklen_t slen = sizeof(int);
	int fd, rc, err = 0, soerr = 0, fl;
	double t0, ms;

	printf("--- L2 raw TCP IPv4 (no DNS, no TLS) ---\n");
	fd = socket(AF_INET, SOCK_STREAM, 0);
	printf("socket(AF_INET, SOCK_STREAM, 0) -> fd=%d errno=%d (%s)\n", fd, errno,
	    fd < 0 ? strerror(errno) : "ok");
	if (fd < 0) {
		printf("L2 verdict: FAIL\n");
		return 1;
	}
	fl = fcntl(fd, F_GETFL, 0);
	fcntl(fd, F_SETFL, fl | O_NONBLOCK);

	memset(&sa, 0, sizeof sa);
	sa.sin_family = AF_INET;
	sa.sin_port = htons(80);
	inet_pton(AF_INET, "1.1.1.1", &sa.sin_addr);

	t0 = now_ms();
	rc = connect(fd, (struct sockaddr *) &sa, sizeof sa);
	err = errno;
	if (rc != 0 && err == EINPROGRESS) {
		pfd.fd = fd;
		pfd.events = POLLOUT;
		pfd.revents = 0;
		rc = poll(&pfd, 1, 5000);
		if (rc == 0) {
			printf("connect(1.1.1.1:80) -> TIMEOUT after 5000 ms\n");
			printf("L2 verdict: FAIL\n");
			close(fd);
			return 1;
		}
		if (rc > 0) {
			if (getsockopt(fd, SOL_SOCKET, SO_ERROR, &soerr, &slen) != 0)
				soerr = errno;
			rc = soerr == 0 ? 0 : -1;
			err = soerr;
		}
	}
	ms = now_ms() - t0;
	printf("connect(1.1.1.1:80) -> rc=%d errno=%d (%s) elapsed=%.2f ms\n", rc, err,
	    strerror(err), ms);
	if (rc == 0) {
		char peer[INET_ADDRSTRLEN] = "?";
		struct sockaddr_in got = {0};
		socklen_t gl = sizeof got;
		if (getpeername(fd, (struct sockaddr *) &got, &gl) == 0)
			inet_ntop(AF_INET, &got.sin_addr, peer, sizeof peer);
		printf("connected peer=%s:%d\n", peer, ntohs(got.sin_port));
	}
	close(fd);
	printf("L2 verdict: %s\n", rc == 0 ? "PASS" : "FAIL");
	return rc == 0 ? 0 : 1;
}

// ---------------------------------------------------------------- L3 getaddrinfo
static int layer_l3(void)
{
	struct addrinfo hints, *res = NULL, *p;
	FILE *f;
	int rc, gai = 0;
	double t0, ms;
	char host[INET6_ADDRSTRLEN];

	printf("--- L3 DNS getaddrinfo ---\n");
	{
		// the resolver backends Darling's libinfo can talk to
		const char *p[] = { "/var/run/dnsinfo/dnsinfo", "/var/run/mDNSResponder",
		    "/var/run/system_socket", "/var/run/configd/configd" };
		for (unsigned k = 0; k < sizeof p / sizeof p[0]; k++) {
			struct stat st;
			if (stat(p[k], &st) == 0)
				printf("backend %-32s exists size=%lld\n", p[k],
				    (long long) st.st_size);
			else
				printf("backend %-32s MISSING errno=%d (%s)\n", p[k], errno,
				    strerror(errno));
		}
	}
	f = fopen("/etc/resolv.conf", "r");
	if (!f) {
		printf("fopen(/etc/resolv.conf) -> NULL errno=%d (%s)\n", errno, strerror(errno));
	} else {
		char line[256];
		int n = 0;
		while (n++ < 20 && fgets(line, sizeof line, f)) {
			line[strcspn(line, "\n")] = 0;
			printf("resolv.conf| %s\n", line);
		}
		if (n == 1)
			printf("resolv.conf| (empty)\n");
		fclose(f);
	}

	memset(&hints, 0, sizeof hints);
	hints.ai_family = AF_UNSPEC;
	hints.ai_socktype = SOCK_STREAM;
	t0 = now_ms();
	errno = 0;
	rc = getaddrinfo("example.com", "80", &hints, &res);
	ms = now_ms() - t0;
	gai = rc;
	printf("getaddrinfo(\"example.com\", \"80\") -> rc=%d (%s) elapsed=%.1f ms\n", rc,
	    rc ? (gai_strerror(rc) ? gai_strerror(rc) : "(gai_strerror=NULL)") : "success", ms);
	if (rc == 0) {
		for (p = res; p; p = p->ai_next) {
			if (!p->ai_addr)
				continue;
			if (p->ai_family == AF_INET)
				inet_ntop(AF_INET, &((struct sockaddr_in *) p->ai_addr)->sin_addr, host,
				    sizeof host);
			else if (p->ai_family == AF_INET6)
				inet_ntop(AF_INET6, &((struct sockaddr_in6 *) p->ai_addr)->sin6_addr,
				    host, sizeof host);
			else
				snprintf(host, sizeof host, "?");
			printf("resolved %s %s socktype=%d\n", famname(p->ai_family), host,
			    p->ai_socktype);
		}
	}
	if (res)
		freeaddrinfo(res);

	// does pure numeric resolution survive (no DNS query at all)?
	{
		struct addrinfo h2, *r2 = NULL;
		int rc2;
		memset(&h2, 0, sizeof h2);
		h2.ai_family = AF_INET;
		h2.ai_socktype = SOCK_STREAM;
		h2.ai_flags = AI_NUMERICHOST;
		errno = 0;
		rc2 = getaddrinfo("1.1.1.1", "80", &h2, &r2);
		printf("getaddrinfo(\"1.1.1.1\", AI_NUMERICHOST) -> rc=%d (%s)\n", rc2,
		    rc2 ? (gai_strerror(rc2) ? gai_strerror(rc2) : "?") : "success");
		if (r2)
			freeaddrinfo(r2);
	}
	printf("L3 verdict: %s\n", gai == 0 ? "PASS" : "FAIL");
	return gai == 0 ? 0 : 1;
}

// ---------------------------------------------------------------- L4 NSURLSession
static void *fw_load(const char *name)
{
	char path[512];
	void *h;

	snprintf(path, sizeof path, "/System/Library/Frameworks/%s.framework/%s", name, name);
	h = dlopen(path, RTLD_NOW | RTLD_GLOBAL);
	if (!h) {
		const char *e = dlerror();
		printf("dlopen(%s) -> NULL: %s\n", path, e ? e : "?");
		h = dlopen(name, RTLD_NOW | RTLD_GLOBAL);
		if (h)
			printf("dlopen(\"%s\") -> ok\n", name);
		else
			printf("dlopen(\"%s\") -> NULL: %s\n", name,
			    dlerror() ? dlerror() : "?");
	}
	return h;
}

static int layer_l4_one(const char *urlstr)
{
	id url, session, task;
	dispatch_semaphore_t sem;
	__block long status = -1, len = -1;
	__block struct { char s[512]; } errmsg = { "" };
	long wait_rc;

	printf("--- L4 NSURLSession GET %s ---\n", urlstr);
	url = m1(cls("NSURL"), "URLWithString:", nsstr(urlstr));
	printf("NSURL URLWithString -> %s\n", url ? "ok" : "nil");
	if (!url) {
		printf("L4 verdict: FAIL\n");
		return 1;
	}
	session = m0(cls("NSURLSession"), "sharedSession");
	printf("NSURLSession sharedSession -> %s\n", session ? "ok" : "nil");
	if (!session) {
		printf("L4 verdict: FAIL\n");
		return 1;
	}
	sem = dispatch_semaphore_create(0);
	void (^handler)(id, id, id) = ^(id data, id resp, id err) {
		if (resp && ((signed char (*)(id, SEL, SEL)) objc_msgSend)(resp,
		    sl("respondsToSelector:"), sl("statusCode")))
			status = ((long (*)(id, SEL)) objc_msgSend)(resp, sl("statusCode"));
		if (data)
			len = ((long (*)(id, SEL)) objc_msgSend)(data, sl("length"));
		if (err) {
			const char *dom = mstr(m0(err, "domain"), "UTF8String");
			const char *desc = mstr(m0(err, "localizedDescription"), "UTF8String");
			snprintf(errmsg.s, sizeof errmsg.s, "domain=%s code=%ld desc=%s",
			    dom ? dom : "?", mlen(err, "code"), desc ? desc : "?");
		}
		dispatch_semaphore_signal(sem);
	};
	task = ((id (*)(id, SEL, id, id)) objc_msgSend)(session,
	    sl("dataTaskWithURL:completionHandler:"), url, (id) handler);
	printf("dataTaskWithURL -> %s\n", task ? "ok" : "nil");
	if (!task) {
		printf("L4 verdict: FAIL\n");
		return 1;
	}
	((void (*)(id, SEL)) objc_msgSend)(task, sl("resume"));
	wait_rc = dispatch_semaphore_wait(sem, dispatch_time(DISPATCH_TIME_NOW, 4 * NP_SEC));
	if (wait_rc != 0) {
		printf("callback -> TIMEOUT (no completion in 4 s)\n");
		printf("L4 verdict: FAIL\n");
		return 1;
	}
	if (errmsg.s[0]) {
		printf("NSError %s\n", errmsg.s);
		printf("L4 verdict: FAIL\n");
		return 1;
	}
	printf("HTTP status=%ld bytes=%ld\n", status, len);
	printf("L4 verdict: %s\n", status > 0 ? "PASS" : "FAIL");
	return status > 0 ? 0 : 1;
}

static int layer_l4(const char *urlstr)
{
	if (!fw_load("Foundation")) {
		printf("Foundation unavailable, NSURLSession cannot run\n");
		printf("L4 verdict: FAIL\n");
		return 1;
	}
	return layer_l4_one(urlstr);
}

// ---------------------------------------------------------------- L5 reachability
static int layer_l5(void)
{
	typedef void *(*create_monitor_f)(void);
	typedef void (*set_handler_f)(void *, void *);
	typedef void (*set_queue_f)(void *, void *);
	typedef void (*start_f)(void *);
	typedef void (*cancel_f)(void *);
	typedef int (*get_status_f)(void *);
	typedef const char *(*status_str_f)(int);
	void *sc, *nw, *mon;
	create_monitor_f create_monitor = NULL;
	set_handler_f set_handler = NULL;
	set_queue_f set_queue = NULL;
	start_f start = NULL;
	cancel_f cancel = NULL;
	get_status_f get_status = NULL;
	status_str_f status_str = NULL;
	int flags = 0;
	__block int status = -1;
	signed char ok = 0;
	dispatch_semaphore_t sem;
	printf("--- L5 SCNetworkReachability + nw_path_monitor ---\n");
	sc = fw_load("SystemConfiguration");
	if (sc) {
		typedef void *(*create_name_f)(void *, const char *);
		typedef signed char (*get_flags_f)(void *, int *);
		create_name_f create_name =
		    (create_name_f) dlsym(sc, "SCNetworkReachabilityCreateWithName");
		get_flags_f get_flags = (get_flags_f) dlsym(sc, "SCNetworkReachabilityGetFlags");
		printf("SCNetworkReachability symbols -> create=%s get_flags=%s\n",
		    create_name ? "ok" : "MISSING", get_flags ? "ok" : "MISSING");
		if (create_name && get_flags) {
			void *ref = create_name(NULL, "1.1.1.1");
			printf("SCNetworkReachabilityCreateWithName(\"1.1.1.1\") -> %s\n",
			    ref ? "ref" : "NULL");
			if (ref) {
				ok = get_flags(ref, &flags);
				printf("SCNetworkReachabilityGetFlags -> %s flags=0x%08x%s%s%s%s%s%s%s%s%s\n",
				    ok ? "TRUE" : "FALSE", flags,
				    (flags & (1 << 1)) ? " REACHABLE" : "",
				    (flags & (1 << 2)) ? " TRANSIENT_CONNECTION" : "",
				    (flags & (1 << 3)) ? " CONNECTION_REQUIRED" : "",
				    (flags & (1 << 4)) ? " CONNECTION_ON_TRAFFIC" : "",
				    (flags & (1 << 5)) ? " INTERVENTION_REQUIRED" : "",
				    (flags & (1 << 6)) ? " CONNECTION_ON_DEMAND" : "",
				    (flags & (1 << 16)) ? " IS_LOCAL_ADDRESS" : "",
				    (flags & (1 << 17)) ? " IS_DIRECT" : "",
				    (flags & (1 << 18)) ? " IS_WWAN" : "");
			}
		}
	}
	nw = fw_load("Network");
	if (nw) {
		create_monitor = (create_monitor_f) dlsym(nw, "nw_path_monitor_create");
		set_handler =
		    (set_handler_f) dlsym(nw, "nw_path_monitor_set_update_handler");
		set_queue = (set_queue_f) dlsym(nw, "nw_path_monitor_set_queue");
		start = (start_f) dlsym(nw, "nw_path_monitor_start");
		cancel = (cancel_f) dlsym(nw, "nw_path_monitor_cancel");
		get_status = (get_status_f) dlsym(nw, "nw_path_get_status");
		status_str = (status_str_f) dlsym(nw, "nw_path_status_to_string");
	}
	printf("nw_path symbols -> create=%s handler=%s queue=%s start=%s status=%s\n",
	    create_monitor ? "ok" : "MISSING", set_handler ? "ok" : "MISSING",
	    set_queue ? "ok" : "MISSING", start ? "ok" : "MISSING",
	    get_status ? "ok" : "MISSING");
	if (create_monitor && set_handler && set_queue && start && get_status) {
		sem = dispatch_semaphore_create(0);
		mon = create_monitor();
		printf("nw_path_monitor_create -> %s\n", mon ? "ok" : "NULL");
		if (mon) {
			void (^update)(void *) = ^(void *path) {
				status = get_status(path);
				dispatch_semaphore_signal(sem);
			};
			set_handler(mon, (void *) update);
			set_queue(mon, dispatch_get_global_queue(0, 0));
			start(mon);
			if (dispatch_semaphore_wait(sem, dispatch_time(DISPATCH_TIME_NOW,
			    4 * NP_SEC)) != 0) {
				printf("nw_path update -> TIMEOUT (4 s)\n");
			} else {
				printf("nw_path_get_status -> %d (%s)\n", status,
				    status_str ? status_str(status) :
				    (status == 0 ? "INVALID" : status == 1 ? "SATISFIED" :
				    status == 2 ? "UNSATISFIED" : status == 3 ?
				    "REQUIRES_CONNECTION" : "?"));
			}
			if (cancel)
				cancel(mon);
		}
	}
	/* PASS needs the reachability call to succeed AND report
	   kSCNetworkReachabilityFlagsReachable (1 << 1), not just succeed. */
	int reachable = ok && (flags & 0x2);
	printf("L5 verdict: %s\n",
	    (reachable && status == 1) ? "PASS (reachable + path satisfied)" :
	    (ok || status >= 0) ? "PARTIAL" : "FAIL");
	return (reachable && status == 1) ? 0 : 1;
}

// ---------------------------------------------------------------- fork runner
static int run_layer(const char *label, int timeout_s, int (*fn)(void) __attribute__((unused)),
    int (*child_fn)(void))
{
	pid_t pid;
	int st = 0, i;

	fflush(NULL);
	pid = fork();
	if (pid < 0) {
		printf("%s: fork failed errno=%d (%s)\n", label, errno, strerror(errno));
		return -1;
	}
	if (pid == 0) {
		int rc = child_fn();
		fflush(NULL);
		_exit(rc < 0 ? 1 : rc);
	}
	for (i = 0; i < timeout_s * 100; i++) {
		if (waitpid(pid, &st, WNOHANG) == pid) {
			if (WIFEXITED(st))
				return WEXITSTATUS(st);
			printf("%s: child died on signal %d\n", label, WTERMSIG(st));
			return -2;
		}
		usleep(10000);
	}
	kill(pid, SIGKILL);
	waitpid(pid, &st, 0);
	printf("%s: killed after %d s (HUNG)\n", label, timeout_s);
	return -3;
}

static int child_l1(void) { return layer_l1(); }
static int child_l2(void) { return layer_l2(); }
static int child_l3(void) { return layer_l3(); }
static int child_l5(void) { return layer_l5(); }

static const char *g_l4_url;
static int child_l4(void) { return layer_l4(g_l4_url); }

static int run_l4(const char *label, const char *url)
{
	g_l4_url = url;
	return run_layer(label, 8, NULL, child_l4);
}

int main(int argc, char **argv)
{
	int l1, l2, l3, l4a, l4b, l4c, l5;
	const char *first = "none - all layers behaved";

	setvbuf(stdout, NULL, _IONBF, 0);
	if (argc > 2 && strcmp(argv[1], "only") == 0) {
		if (strcmp(argv[2], "l1") == 0) return layer_l1();
		if (strcmp(argv[2], "l2") == 0) return layer_l2();
		if (strcmp(argv[2], "l3") == 0) return layer_l3();
		if (strcmp(argv[2], "l4") == 0) return layer_l4(argc > 3 ? argv[3] :
		    "http://1.1.1.1/");
		if (strcmp(argv[2], "l5") == 0) return layer_l5();
		printf("unknown layer %s\n", argv[2]);
		return 2;
	}

	printf("=== ios-sim network layer probe (Darling + iOS 26.5 RuntimeRoot) ===\n");
	printf("pid=%d argv0=%s\n", (int) getpid(), argv[0]);
	printf("DYLD_ROOT_PATH=%s\n\n", getenv("DYLD_ROOT_PATH") ? getenv("DYLD_ROOT_PATH") : "(unset)");

	l1 = run_layer("L1", 10, NULL, child_l1);
	printf("\n[L1 exit=%d]\n\n", l1);
	l2 = run_layer("L2", 8, NULL, child_l2);
	printf("\n[L2 exit=%d]\n\n", l2);
	l3 = run_layer("L3", 8, NULL, child_l3);
	printf("\n[L3 exit=%d]\n\n", l3);
	l4a = run_l4("L4a", "http://1.1.1.1/");
	printf("\n[L4a exit=%d]\n\n", l4a);
	l4b = run_l4("L4b", "http://example.com/");
	printf("\n[L4b exit=%d]\n\n", l4b);
	l4c = run_l4("L4c", "https://example.com/");
	printf("\n[L4c exit=%d]\n\n", l4c);
	l5 = run_layer("L5", 8, NULL, child_l5);
	printf("\n[L5 exit=%d]\n\n", l5);

	if (l1) first = "L1 getifaddrs";
	else if (l2) first = "L2 raw TCP connect";
	else if (l3) first = "L3 getaddrinfo (DNS)";
	else if (l4a) first = "L4a NSURLSession plain HTTP to 1.1.1.1 (HTTP stack)";
	else if (l4b) first = "L4b NSURLSession plain HTTP to example.com (DNS + HTTP)";
	else if (l4c) first = "L4c NSURLSession HTTPS to example.com (TLS)";
	else if (l5) first = "L5 reachability (SCNetworkReachability / nw_path)";

	printf("SUMMARY (0=pass 1=fail -2=crash -3=hang)\n");
	printf("  L1 getifaddrs   = %d\n", l1);
	printf("  L2 raw TCP      = %d\n", l2);
	printf("  L3 getaddrinfo  = %d\n", l3);
	printf("  L4a HTTP 1.1.1.1= %d\n", l4a);
	printf("  L4b HTTP dns    = %d\n", l4b);
	printf("  L4c HTTPS dns   = %d\n", l4c);
	printf("  L5 reachability = %d\n", l5);
	printf("FIRST FAILING LAYER: %s\n", first);
	return l1 || l2 || l3 || l4a || l4b || l4c || l5;
}
