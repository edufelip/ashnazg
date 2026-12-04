/*
 * kqueueprobe.m - kqueue/EVPFILT_READ behaviour on an unconnected TCP socket.
 *
 * Reproduces what libdispatch/libnetwork do when a client socket is watched
 * before connect(): kevent(EV_ADD, EVFILT_READ) on a socket in TCP_CLOSE must
 * stay silent. Linux epoll reports EPOLLHUP there, which libkqueue used to hand
 * up as EVFILT_READ|EV_EOF.
 *
 * Built and run exactly like p3/net-probe/netprobe.m (guest, darling exec).
 */

#include <arpa/inet.h>
#include <errno.h>
#include <netinet/in.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/event.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <sys/types.h>
#include <unistd.h>

#define NS_PER_MS 1000000LL

static int failures;

static double now_ms(void)
{
	struct timeval tv;
	gettimeofday(&tv, NULL);
	return tv.tv_sec * 1000.0 + tv.tv_usec / 1000.0;
}

static double cpu_ms(void)
{
	struct rusage ru;
	getrusage(RUSAGE_SELF, &ru);
	return (ru.ru_utime.tv_sec + ru.ru_stime.tv_sec) * 1000.0 +
	    (ru.ru_utime.tv_usec + ru.ru_stime.tv_usec) / 1000.0;
}

/* Returns number of events, -1 on kevent(2) error. Prints them all. */
static int wait_events(int kq, int timeout_ms)
{
	struct kevent ev;
	struct timespec ts = { timeout_ms / 1000, (timeout_ms % 1000) * NS_PER_MS };
	int n = kevent(kq, NULL, 0, &ev, 1, &ts);

	if (n < 0) {
		printf("    kevent(wait) -> errno=%d (%s)\n", errno, strerror(errno));
		return -1;
	}
	if (n == 0)
		return 0;
	printf("    kevent -> filter=%d flags=0x%04x data=%lld ident=%lld\n",
	    (int) ev.filter, (unsigned) ev.flags, (long long) ev.data, (long long) ev.ident);
	return n;
}

static void check(const char *label, int ok, const char *detail)
{
	printf("  %-58s %s%s%s\n", label, ok ? "PASS" : "FAIL",
	    detail && *detail ? " - " : "", detail ? detail : "");
	if (!ok)
		failures++;
}

static int add_read(int kq, int fd, unsigned flags)
{
	struct kevent ev;

	EV_SET(&ev, fd, EVFILT_READ, EV_ADD | flags, 0, 0, NULL);
	if (kevent(kq, &ev, 1, NULL, 0, NULL) < 0) {
		printf("    kevent(EV_ADD %s) -> errno=%d (%s)\n",
		    flags & EV_DISPATCH ? "EV_DISPATCH|EV_UDATA_SPECIFIC" : "plain",
		    errno, strerror(errno));
		return -1;
	}
	return 0;
}

/* libdispatch re-arms a source with EV_ADD|EV_ENABLE|<its flags>
   (libdispatch/src/event/event_epoll.c, dux_merge_evt call sites). */
static int rearm_read(int kq, int fd, unsigned flags)
{
	struct kevent ev;

	EV_SET(&ev, fd, EVFILT_READ, EV_ADD | EV_ENABLE | flags, 0, 0, NULL);
	return kevent(kq, &ev, 1, NULL, 0, NULL);
}

static int make_listener(int *port_out)
{
	struct sockaddr_in a;
	socklen_t al = sizeof(a);
	int fd = socket(AF_INET, SOCK_STREAM, 0);

	if (fd < 0)
		return -1;
	memset(&a, 0, sizeof(a));
	a.sin_family = AF_INET;
	a.sin_port = 0;
	a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
	if (bind(fd, (struct sockaddr *) &a, sizeof(a)) < 0 ||
	    listen(fd, 4) < 0 ||
	    getsockname(fd, (struct sockaddr *) &a, &al) < 0) {
		int saved = errno;

		close(fd);
		errno = saved;
		return -1;
	}
	*port_out = ntohs(a.sin_port);
	return fd;
}

/* One full scenario for a given registration flag set. */
static void scenario(const char *name, unsigned regflags)
{
	struct sockaddr_in a;
	int port = 0, lfd = -1, cfd = -1, sfd = -1, kq = -1;
	char buf[16];
	double t_cpu0, t0;
	int n;

	printf("\n== %s ==\n", name);

	lfd = make_listener(&port);
	if (lfd < 0) {
		printf("  listener setup failed errno=%d\n", errno);
		failures++;
		return;
	}
	cfd = socket(AF_INET, SOCK_STREAM, 0);
	kq = kqueue();
	if (cfd < 0 || kq < 0 || add_read(kq, cfd, regflags) < 0) {
		printf("  registration failed errno=%d (%s)\n", errno, strerror(errno));
		failures++;
		goto out;
	}

	/* The bug: an unconnected socket must not look readable/EOF. */
	t_cpu0 = cpu_ms();
	t0 = now_ms();
	n = wait_events(kq, 300);
	{
		char detail[160];
		snprintf(detail, sizeof(detail), "after %.2f ms, cpu %.2f ms",
		    now_ms() - t0, cpu_ms() - t_cpu0);
		if (n > 0)
			check("EV_ADD on unconnected socket: no event", 0, detail);
		else if (n < 0)
			check("EV_ADD on unconnected socket: no event", 0, "kevent failed");
		else
			check("EV_ADD on unconnected socket: no event", 1, detail);
	}

	/* No spin: repeated waits return nothing and burn no CPU. Counted on
	   their own, so a failure above is not reported twice. */
	t_cpu0 = cpu_ms();
	n = 0;
	for (int i = 0; i < 5; i++)
		n += (wait_events(kq, 100) > 0);
	{
		char detail[80];
		snprintf(detail, sizeof(detail), "cpu %.2f ms over 500 ms", cpu_ms() - t_cpu0);
		check("unconnected socket: no repeated wakeups (no spin)", n == 0, detail);
	}

	memset(&a, 0, sizeof(a));
	a.sin_family = AF_INET;
	a.sin_port = htons(port);
	a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
	if (connect(cfd, (struct sockaddr *) &a, sizeof(a)) < 0) {
		printf("  connect failed errno=%d (%s)\n", errno, strerror(errno));
		failures++;
		goto out;
	}
	sfd = accept(lfd, NULL, NULL);
	if (sfd < 0) {
		printf("  accept failed errno=%d (%s)\n", errno, strerror(errno));
		failures++;
		goto out;
	}

	/* Connect completion alone is not readability. */
	n = wait_events(kq, 300);
	check("after connect(): still no read event", n == 0, "");

	if (regflags & EV_DISPATCH) {
		int rc = rearm_read(kq, cfd, regflags);
		char detail[80];
		snprintf(detail, sizeof(detail), "rc=%d errno=%d", rc, errno);
		check("re-arm (EV_ADD|EV_ENABLE) on a still-armed source", rc == 0, detail);
	}

	/* Real data must still be delivered. */
	if (write(sfd, "hello", 5) != 5)
		printf("  short write\n");
	n = wait_events(kq, 1000);
	check("data arrives after connect(): read event delivered", n > 0, "");
	if (n > 0 && (regflags & EV_DISPATCH)) {
		int rc = rearm_read(kq, cfd, regflags);
		char detail[80];

		snprintf(detail, sizeof(detail), "rc=%d errno=%d", rc, errno);
		check("re-arm after a delivered dispatch event", rc == 0, detail);
	}

	/* Read the payload, then wait: nothing more until the peer closes. */
	{
		ssize_t r = read(cfd, buf, sizeof(buf));
		char detail[80];
		snprintf(detail, sizeof(detail), "read %zd byte(s)", r);
		check("payload readable from the socket", r == 5, detail);
	}
	if (regflags & EV_DISPATCH)
		(void) rearm_read(kq, cfd, regflags);
	n = wait_events(kq, 300);
	check("after draining: no event until peer closes", n == 0, "");

	/* A real peer close must still report EOF. */
	close(sfd);
	sfd = -1;
	if (regflags & EV_DISPATCH)
		(void) rearm_read(kq, cfd, regflags);
	{
		struct kevent ev;
		struct timespec ts = { 1, 0 };
		n = kevent(kq, NULL, 0, &ev, 1, &ts);
		if (n == 1)
			printf("    peer close -> filter=%d flags=0x%04x data=%lld\n",
			    (int) ev.filter, (unsigned) ev.flags, (long long) ev.data);
		check("peer close still reports EVFILT_READ with EV_EOF",
		    n == 1 && ev.filter == EVFILT_READ && (ev.flags & EV_EOF) != 0, "");
	}

out:
	if (sfd >= 0) close(sfd);
	if (cfd >= 0) close(cfd);
	if (lfd >= 0) close(lfd);
	if (kq >= 0) close(kq);
}

/* EVFILT_WRITE on an unconnected socket: same Linux EPOLLHUP-on-TCP_CLOSE trap. */
static void scenario_write(unsigned regflags)
{
	struct sockaddr_in a;
	int port = 0, lfd = -1, cfd = -1, sfd = -1, kq = -1;
	struct kevent ev;
	struct timespec ts;
	int n;

	printf("\n== EVFILT_WRITE on an unconnected socket%s ==\n",
	    regflags ? " (EV_DISPATCH|EV_UDATA_SPECIFIC)" : " (plain)");

	lfd = make_listener(&port);
	cfd = socket(AF_INET, SOCK_STREAM, 0);
	kq = kqueue();
	if (lfd < 0 || cfd < 0 || kq < 0) {
		printf("  setup failed errno=%d\n", errno);
		failures++;
		goto out;
	}
	EV_SET(&ev, cfd, EVFILT_WRITE, EV_ADD | regflags, 0, 0, NULL);
	if (kevent(kq, &ev, 1, NULL, 0, NULL) < 0) {
		printf("  kevent(EV_ADD EVFILT_WRITE) -> errno=%d (%s)\n", errno, strerror(errno));
		failures++;
		goto out;
	}
	ts.tv_sec = 0;
	ts.tv_nsec = 300 * NS_PER_MS;
	n = kevent(kq, NULL, 0, &ev, 1, &ts);
	if (n == 1)
		printf("    kevent -> filter=%d flags=0x%04x data=%lld\n",
		    (int) ev.filter, (unsigned) ev.flags, (long long) ev.data);
	check("EVFILT_WRITE on unconnected socket: no event", n == 0, "");

	memset(&a, 0, sizeof(a));
	a.sin_family = AF_INET;
	a.sin_port = htons(port);
	a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
	connect(cfd, (struct sockaddr *) &a, sizeof(a));
	sfd = accept(lfd, NULL, NULL);
	ts.tv_sec = 1;
	ts.tv_nsec = 0;
	n = kevent(kq, NULL, 0, &ev, 1, &ts);
	if (n == 1)
		printf("    after connect -> filter=%d flags=0x%04x data=%lld\n",
		    (int) ev.filter, (unsigned) ev.flags, (long long) ev.data);
	check("after connect(): writable, without EV_EOF",
	    n == 1 && ev.filter == EVFILT_WRITE && (ev.flags & EV_EOF) == 0, "");

out:
	if (sfd >= 0) close(sfd);
	if (cfd >= 0) close(cfd);
	if (lfd >= 0) close(lfd);
	if (kq >= 0) close(kq);
}

int main(void)
{
	double t0 = cpu_ms();

	setvbuf(stdout, NULL, _IONBF, 0);
	printf("=== libkqueue unconnected-socket probe ===\npid=%d\n", (int) getpid());

	scenario("plain EVFILT_READ (level-triggered)", 0);
	scenario("libdispatch-style EVFILT_READ (EV_DISPATCH|EV_UDATA_SPECIFIC)", EV_DISPATCH | EV_UDATA_SPECIFIC);
	scenario_write(0);
	scenario_write(EV_DISPATCH | EV_UDATA_SPECIFIC);

	printf("\ncpu used %.1f ms\n", cpu_ms() - t0);
	printf("RESULT: %s (%d failure(s))\n", failures ? "FAIL" : "PASS", failures);
	return failures ? 1 : 0;
}
