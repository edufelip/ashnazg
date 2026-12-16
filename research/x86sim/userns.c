// x86Sim 0.13.1 Darling namespace holder. Build statically for one runner and
// one Darling cache. No setuid, inherited commands, shell or program execution.
#define _GNU_SOURCE
#include <fcntl.h>
#include <sched.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mount.h>
#include <sys/wait.h>
#include <unistd.h>

#define OPT_DIR ASHNAZG_CACHE "/userns-opt-" ASHNAZG_DARLING_ID
#define PID_FILE ASHNAZG_CACHE "/userns-" ASHNAZG_DARLING_ID ".pid"

static void fail(const char *step) {
    perror(step);
    exit(1);
}

static void publish(const char *path, int flags, const char *value) {
    int fd = open(path, O_WRONLY | O_CLOEXEC | O_NOFOLLOW | flags, 0600);
    size_t len = strlen(value);
    if (fd < 0 || write(fd, value, len) != (ssize_t)len || close(fd))
        fail("namespace setup");
}

static void private_mounts(void) {
    char uid[48], gid[48];
    snprintf(uid, sizeof uid, "0 %u 1\n", getuid());
    snprintf(gid, sizeof gid, "0 %u 1\n", getgid());
    if (unshare(CLONE_NEWUSER | CLONE_NEWNS))
        fail("user and mount namespaces");
    publish("/proc/self/setgroups", 0, "deny");
    publish("/proc/self/uid_map", 0, uid);
    publish("/proc/self/gid_map", 0, gid);
    if (mount(NULL, "/", NULL, MS_REC | MS_PRIVATE, NULL))
        fail("mount propagation");
}

static int probe_proc(void) {
    if (unshare(CLONE_NEWPID))
        fail("PID namespace");
    pid_t child = fork();
    if (child < 0)
        fail("fork");
    if (!child) {
        if (mount("proc", "/proc", "proc", MS_NOSUID | MS_NODEV | MS_NOEXEC, NULL))
            fail("private proc");
        _exit(0);
    }
    int status;
    return waitpid(child, &status, 0) != child || !WIFEXITED(status) || WEXITSTATUS(status);
}

int main(int argc, char **argv) {
    if (!getuid() || getuid() != ASHNAZG_UID || getuid() != geteuid() || getgid() != getegid())
        return 2;
    // The engine may serve several trial roots. Only select this helper for
    // the exact installation it was built for, before running either probe.
    if (argc == 4 && !strcmp(argv[1], "--matches"))
        return strcmp(argv[2], ASHNAZG_CACHE) || strcmp(argv[3], ASHNAZG_DARLING_ID) ? 2 : 0;
    if (argc < 4 || strcmp(argv[1], "-r") || strcmp(argv[2], "-m"))
        return 2;
    if (argc == 4 && !strcmp(argv[3], "true")) {
        private_mounts();
        return 0;
    }
    if (argc == 7 && !strcmp(argv[3], "-p") && !strcmp(argv[4], "-f") &&
        !strcmp(argv[5], "--mount-proc") && !strcmp(argv[6], "true")) {
        private_mounts();
        return probe_proc();
    }
    // darling-userns.sh passes a shell program in argv[5]. Never interpret it.
    if (argc != 9 || strcmp(argv[3], "bash") || strcmp(argv[4], "-c") ||
        strcmp(argv[6], "sh") || strcmp(argv[7], OPT_DIR) || strcmp(argv[8], PID_FILE))
        return 2;
    if (close_range(3, ~0U, 0))
        fail("close inherited descriptors");
    private_mounts();
    if (mount(OPT_DIR, "/opt", NULL, MS_BIND, NULL))
        fail("Darling private mount");
    char pid[32];
    snprintf(pid, sizeof pid, "%d\n", getpid());
    publish(PID_FILE, O_CREAT | O_EXCL, pid);
    for (;;)
        pause();
}
