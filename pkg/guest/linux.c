#define _GNU_SOURCE
#include "../native/stream.h"
#include <fcntl.h>
#include <grp.h>
#include <sys/socket.h>
#include <linux/vm_sockets.h>
#include <poll.h>
#include <signal.h>
#include <sched.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/syscall.h>
#include <sys/wait.h>

// One active workload per connection. This descriptor is never inherited by the workload.
static int channel = -1;
static pid_t child;
static struct pollfd streams[3];
static int feed = -1;
static uint8_t input_block[4096];
static size_t pending;

int bs_accept(void) {
    int server = socket(AF_VSOCK, SOCK_STREAM | SOCK_CLOEXEC, 0);
    struct sockaddr_vm address = {
        .svm_family = AF_VSOCK, .svm_port = 4050, .svm_cid = VMADDR_CID_ANY
    };
    if (server < 0 || bind(server, (void *)&address, sizeof(address)) || listen(server, 1)) {
        perror("guest vsock");
        return -1;
    }
    channel = accept4(server, NULL, NULL, SOCK_CLOEXEC);
    close(server);
    return channel < 0 ? -1 : 0;
}

int bs_read(uint8_t *p, size_t n) { return read_all(channel, p, n); }
int bs_write(const uint8_t *p, size_t n) { return write_all(channel, p, n); }

static void limit(int resource, rlim_t value) {
    struct rlimit cap = {value, value};
    if (setrlimit(resource, &cap)) _exit(126);
}

static void execute(char **argv, int input, int out, int err) {
    if (input < 0) input = open("/dev/null", O_RDONLY | O_CLOEXEC);
    if (input < 0 || dup2(input, 0) < 0 || dup2(out, 1) < 0 || dup2(err, 2) < 0) _exit(126);
    if (syscall(SYS_close_range, 3, ~0U, 0)) _exit(126);
    limit(RLIMIT_CORE, 0);
    // One scanned page needs 13-17 CPU seconds. The host deadline (at most 600 s
    // on 4 vCPUs) still bounds the whole VM.
    limit(RLIMIT_CPU, strcmp(argv[0], "blood-pdf") ? 8 : 2400);
    limit(RLIMIT_FSIZE, 96 * 1024 * 1024);
    limit(RLIMIT_NOFILE, 512);
    limit(RLIMIT_NPROC, 64);
    if (prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) || setgroups(0, NULL) ||
        setgid(1000) || setuid(1000) || chdir("/work")) _exit(126);
    char *env[] = {
        "PATH=/bin:/usr/bin", "BLOOD_OFFLINE=1", "BLOOD_TOOLCHAIN_AUTO=0",
        "HOME=/tmp", "XDG_CACHE_HOME=/tmp/cache", "TMPDIR=/tmp", "LANG=C", NULL
    };
    environ = env;
    execvp(argv[0], argv);
    perror("guest exec");
    _exit(127);
}

// Paths come from guest literals, never a host-provided pathname.
int bs_stage(const char *name, const uint8_t *data, size_t len) {
    if (unlink(name) && errno != ENOENT) return -1;
    int fd = open(name, O_CREAT | O_EXCL | O_WRONLY | O_NOFOLLOW | O_CLOEXEC, 0644);
    if (fd < 0) return -1;
    int result = write_all(fd, data, len);
    return close(fd) == 0 ? result : -1;
}

int bs_spawn(const uint8_t *data, size_t len, int mode) {
    char *args[65] = {0};
    if (!len || len > 16384 || data[len - 1] || !data[0]) return -1;
    size_t count = 0;
    for (size_t i = 0; i < len; i++) {
        if (!i || !data[i - 1]) {
            if (count == 64) return -1;
            args[count++] = (char *)data + i;
        }
    }
    int out[2], err[2], in[2] = {-1, -1};
    if (pipe2(out, O_CLOEXEC) || pipe2(err, O_CLOEXEC)) return -1;
    if (mode == 2 && pipe2(in, O_CLOEXEC)) return -1;
    // A fresh PID namespace prevents descendants from outliving the command.
    child = (pid_t)syscall(SYS_clone, CLONE_NEWPID | SIGCHLD, NULL, NULL, NULL, 0);
    if (child < 0) return -1;
    if (!child) {
        int output = mode == 1 ? open("/dev/null", O_WRONLY | O_CLOEXEC) : out[1];
        execute(args, in[0], output, err[1]);
    }
    close(out[1]);
    close(err[1]);
    streams[0] = (struct pollfd){.fd = out[0], .events = POLLIN};
    streams[1] = (struct pollfd){.fd = err[0], .events = POLLIN};
    streams[2].fd = -1;
    if (mode == 2) {
        close(in[0]);
        feed = in[1];
        signal(SIGPIPE, SIG_IGN);
        streams[2] = (struct pollfd){.fd = channel, .events = POLLIN};
    }
    return 0;
}

// Only the agent owns vsock. One outstanding PIPE_BUF-sized block bounds
// buffering when the guest stops reading while it is still writing output.
static int input_ready(void) {
    if (pending) {
        if (!write_all(feed, input_block, pending)) {
            pending = 0;
            streams[2] = (struct pollfd){.fd = channel, .events = POLLIN};
            return 0;
        }
        if (errno != EPIPE) return -1;
    } else {
        uint8_t size[2];
        if (read_all(channel, size, 2)) return -1;
        pending = 256u * size[0] + size[1];
        if (pending > sizeof(input_block)) return -1;
        if (pending) {
            if (read_all(channel, input_block, pending)) return -1;
            streams[2] = (struct pollfd){.fd = feed, .events = POLLOUT};
            return 0;
        }
    }
    close(feed);
    feed = streams[2].fd = -1;
    return 0;
}

int bs_next(uint8_t *data, size_t capacity) {
    while (streams[0].fd >= 0 || streams[1].fd >= 0) {
        if (poll(streams, 3, -1) < 0) {
            if (errno == EINTR) continue;
            return INT32_MIN;
        }
        if (streams[2].revents && input_ready()) return INT32_MIN;
        for (int i = 0; i < 2; i++) {
            if (!streams[i].revents) continue;
            ssize_t n = read(streams[i].fd, data, capacity);
            if (n > 0) return i ? -(int)n : (int)n;
            if (n < 0) {
                if (errno == EINTR) continue;
                return INT32_MIN;
            }
            close(streams[i].fd);
            streams[i].fd = -1;
        }
    }
    return 0;
}

int bs_wait(void) {
    int status;
    while (waitpid(child, &status, 0) < 0) if (errno != EINTR) return -1;
    return WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status);
}
