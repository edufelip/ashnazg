// Worker E / Track 1: standalone mk_timer + port-set wakeup reproducer.
// Question: does a mk_timer expiry wake a mach_msg blocked on the timer port directly (case 1),
// and does the same wakeup survive when the timer port is a member of a Mach port set (cases 2, 3)?
// No iOS simulator: runs under `darling exec` as an x86_64 macOS binary.

#include <stdio.h>
#include <string.h>
#include <mach/mach.h>
#include <mach/mach_time.h>
#include <mach/mk_timer.h>

#define RCV_TIMEOUT_MS 1500
#define FIRE_MS 50

static mach_timebase_info_data_t tb;

static uint64_t ms_to_ticks(uint64_t ms)
{
	return (ms * 1000000ULL * tb.denom) / tb.numer;
}

static double ticks_to_ms(uint64_t t)
{
	return (double) t * tb.numer / tb.denom / 1e6;
}

static const char *krname(kern_return_t r)
{
	switch (r) {
	case KERN_SUCCESS: return "KERN_SUCCESS";
	case KERN_INVALID_ARGUMENT: return "KERN_INVALID_ARGUMENT";
	case KERN_INVALID_NAME: return "KERN_INVALID_NAME";
	case KERN_INVALID_RIGHT: return "KERN_INVALID_RIGHT";
	case KERN_NO_SPACE: return "KERN_NO_SPACE";
	case MACH_RCV_TIMED_OUT: return "MACH_RCV_TIMED_OUT";
	case MACH_RCV_INVALID_NAME: return "MACH_RCV_INVALID_NAME";
	case MACH_RCV_PORT_DIED: return "MACH_RCV_PORT_DIED";
	case MACH_RCV_TOO_LARGE: return "MACH_RCV_TOO_LARGE";
	default: return "other";
	}
}

static void report(const char *label, kern_return_t r)
{
	printf("  %-46s kr=%d (%s)\n", label, (int) r, krname(r));
}

// blocks until the timer message arrives or the 1500 ms receive deadline passes
static kern_return_t wait_on(mach_port_name_t name, double *elapsed_ms, mach_port_name_t *from,
    mach_msg_id_t *id)
{
	// the mk_timer expiry message is 48 bytes, but Darling counts a trailer on top of it
	char buf[1024];
	mach_msg_header_t *msg = (mach_msg_header_t *) buf;
	uint64_t t0, t1;
	kern_return_t r;

	memset(buf, 0, sizeof(buf));
	t0 = mach_absolute_time();
	r = mach_msg(msg, MACH_RCV_MSG | MACH_RCV_TIMEOUT, 0, sizeof(buf), name, RCV_TIMEOUT_MS,
	    MACH_PORT_NULL);
	t1 = mach_absolute_time();

	*elapsed_ms = ticks_to_ms(t1 - t0);
	*from = msg->msgh_local_port;
	*id = msg->msgh_id;
	return r;
}

static void print_wait(const char *label, kern_return_t r, double ms, mach_port_name_t from,
    mach_msg_id_t id)
{
	report(label, r);
	printf("  -> elapsed=%.2f ms  from_port=0x%x  msgh_id=%d  %s\n", ms, from, (int) id,
	    r == KERN_SUCCESS ? (ms >= FIRE_MS ? "WOKE FROM BLOCK" : "MESSAGE ALREADY QUEUED") :
	    "NO WAKEUP");
}

// case 1: timer armed, mach_msg blocks on the timer port itself
static int case_single(void)
{
	mach_port_name_t timer;
	kern_return_t r;
	double ms;
	mach_port_name_t from;
	mach_msg_id_t id;

	printf("\nCASE 1: mk_timer_arm + mach_msg on the timer port\n");
	timer = mk_timer_create();
	if (timer == MACH_PORT_NULL) {
		printf("  mk_timer_create -> MACH_PORT_NULL\n");
		return 1;
	}
	printf("  mk_timer_create -> name=0x%x\n", timer);

	r = mk_timer_arm(timer, mach_absolute_time() + ms_to_ticks(FIRE_MS));
	report("mk_timer_arm(now+50ms)", r);
	if (r != KERN_SUCCESS)
		return 1;

	r = wait_on(timer, &ms, &from, &id);
	print_wait("mach_msg(timer_port, timeout 1500ms)", r, ms, from, id);

	mk_timer_destroy(timer);
	return r == KERN_SUCCESS ? 0 : 1;
}

// cases 2/3: same timer, but the timer port is a member of a port set and mach_msg blocks on the set
static int case_pset(int leeway)
{
	mach_port_name_t timer, pset;
	kern_return_t r;
	double ms;
	mach_port_name_t from;
	mach_msg_id_t id;

	printf("\nCASE %d: %s + mach_msg on a port set containing the timer port\n", leeway ? 3 : 2,
	    leeway ? "mk_timer_arm_leeway(flags=MK_TIMER_CRITICAL)" : "mk_timer_arm");

	timer = mk_timer_create();
	if (timer == MACH_PORT_NULL) {
		printf("  mk_timer_create -> MACH_PORT_NULL\n");
		return 1;
	}
	printf("  mk_timer_create -> name=0x%x\n", timer);

	r = mach_port_allocate(mach_task_self(), MACH_PORT_RIGHT_PORT_SET, &pset);
	report("mach_port_allocate(PORT_SET)", r);
	if (r != KERN_SUCCESS)
		return 1;
	printf("  port set -> name=0x%x\n", pset);

	r = mach_port_move_member(mach_task_self(), timer, pset);
	report("mach_port_move_member(timer -> pset)", r);
	if (r != KERN_SUCCESS)
		return 1;

	if (leeway) {
		r = mk_timer_arm_leeway(timer, MK_TIMER_CRITICAL,
		    mach_absolute_time() + ms_to_ticks(FIRE_MS), 0);
		report("mk_timer_arm_leeway(flags=1, now+50ms, leeway=0)", r);
	} else {
		r = mk_timer_arm(timer, mach_absolute_time() + ms_to_ticks(FIRE_MS));
		report("mk_timer_arm(now+50ms)", r);
	}
	if (r != KERN_SUCCESS)
		return 1;

	r = wait_on(pset, &ms, &from, &id);
	print_wait("mach_msg(pset, timeout 1500ms)", r, ms, from, id);

	mk_timer_destroy(timer);
	mach_port_deallocate(mach_task_self(), pset);
	return r == KERN_SUCCESS ? 0 : 1;
}

int main(void)
{
	int rc, c1, c2, c3;

	setvbuf(stdout, NULL, _IONBF, 0);

	if (mach_timebase_info(&tb) != KERN_SUCCESS) {
		printf("mach_timebase_info failed\n");
		return 2;
	}
	printf("mach_timebase_info: numer=%u denom=%u (1 tick = %.4f ns)\n", tb.numer, tb.denom,
	    (double) tb.numer / tb.denom);
	printf("50 ms = %llu ticks; now = %llu ticks\n", (unsigned long long) ms_to_ticks(FIRE_MS),
	    (unsigned long long) mach_absolute_time());
	printf("receive timeout = %d ms\n", RCV_TIMEOUT_MS);

	c1 = case_single();
	c2 = case_pset(0);
	c3 = case_pset(1);

	printf("\nSUMMARY: case1=%s case2=%s case3=%s\n", c1 ? "NO WAKE" : "woke", c2 ? "NO WAKE" : "woke",
	    c3 ? "NO WAKE" : "woke");
	rc = (c1 ? 1 : 0) | (c2 ? 2 : 0) | (c3 ? 4 : 0);
	printf("exit=%d (0: every case received its timer message)\n", rc);
	return rc;
}
