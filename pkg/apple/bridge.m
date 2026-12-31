#import <Foundation/Foundation.h>
#import <Virtualization/Virtualization.h>
#include <signal.h>
#include <poll.h>
#include <sys/socket.h>
#include "../native/stream.h"
#include "../native/packs.h"
#include "../native/input.h"

// A single CLI process owns a single VM. All VZ operations stay on this queue.
static dispatch_queue_t queue;
static VZVirtualMachine *machine;
static VZVirtioSocketConnection *connection;
static int channel = -1;
static unsigned generation;
static BOOL timedOut;

int bs_configure(int bits) {
    @autoreleasepool {
        NSURL *base = NSBundle.mainBundle.executableURL.URLByDeletingLastPathComponent;
        return select_packs(base.fileSystemRepresentation, bits);
    }
}

static VZVirtualMachineConfiguration *configuration(void) {
    if (![VZVirtualMachine isSupported]) {
        fprintf(stderr, "Virtualization unavailable: check Apple Silicon and entitlement\n");
        return nil;
    }
    NSURL *base = NSBundle.mainBundle.executableURL.URLByDeletingLastPathComponent;
    NSURL *kernel = [base URLByAppendingPathComponent:@"Image"];
    NSURL *ramdisk = [base URLByAppendingPathComponent:@"initramfs.gz"];
    if (![kernel checkResourceIsReachableAndReturnError:NULL] ||
        ![ramdisk checkResourceIsReachableAndReturnError:NULL]) {
        fprintf(stderr, "missing Image or initramfs.gz next to executable\n");
        return nil;
    }
    VZLinuxBootLoader *loader = [[VZLinuxBootLoader alloc] initWithKernelURL:kernel];
    loader.initialRamdiskURL = ramdisk;
    NSMutableArray *disks = [NSMutableArray array];
    for (int i = 0; i < PACK_COUNT; i++) {
        if (!selected(i)) continue;
        NSString *file = [NSString stringWithFormat:@"%s.sqfs", packs[i]];
        NSError *error = nil;
        VZDiskImageStorageDeviceAttachment *disk = [[VZDiskImageStorageDeviceAttachment alloc]
            initWithURL:[base URLByAppendingPathComponent:file] readOnly:YES error:&error];
        if (!disk) {
            fprintf(stderr, "VZ disk: %s\n", error.localizedDescription.UTF8String);
            return nil;
        }
        [disks addObject:[[VZVirtioBlockDeviceConfiguration alloc] initWithAttachment:disk]];
    }
    loader.commandLine = [NSString stringWithFormat:@"console=hvc0 quiet panic=-1 rdinit=/init bs.disks=%lu",
                          (unsigned long)disks.count];
    VZVirtualMachineConfiguration *config = [VZVirtualMachineConfiguration new];
    config.storageDevices = disks;
    config.bootLoader = loader;
    BOOL compilerImage = selected(1);
    // Reading a scanned page takes 13-17 CPU seconds, spread over all cores.
    BOOL pdfImage = selected(6);
    NSUInteger cores = MIN(4, NSProcessInfo.processInfo.activeProcessorCount);
    config.CPUCount = compilerImage ? 2 : pdfImage ? cores : 1;
    config.memorySize = (compilerImage ? 3072ULL : pdfImage ? 1024ULL : 512ULL) * 1024 * 1024;
    config.entropyDevices = @[[[VZVirtioEntropyDeviceConfiguration alloc] init]];
    config.socketDevices = @[[[VZVirtioSocketDeviceConfiguration alloc] init]];
    // Never forward console input. Boot diagnostics are opt-in for trusted images.
    VZVirtioConsoleDeviceSerialPortConfiguration *console =
        [[VZVirtioConsoleDeviceSerialPortConfiguration alloc] init];
    NSFileHandle *log = getenv("BS_BOOT_LOG") ? NSFileHandle.fileHandleWithStandardError
                                              : [NSFileHandle fileHandleForWritingAtPath:@"/dev/null"];
    if (!log) return nil;
    console.attachment = [[VZFileHandleSerialPortAttachment alloc]
        initWithFileHandleForReading:nil fileHandleForWriting:log];
    config.serialPorts = @[console];
    NSError *error = nil;
    if (![config validateWithError:&error]) {
        fprintf(stderr, "VZ configuration: %s\n", error.localizedDescription.UTF8String);
        return nil;
    }
    return config;
}

int bs_capacity(void) {
    @autoreleasepool {
        VZVirtualMachineConfiguration *config = configuration();
        if (!config) return 0;
        NSProcessInfo *host = NSProcessInfo.processInfo;
        NSUInteger cpu = host.activeProcessorCount / config.CPUCount;
        NSUInteger ram = host.physicalMemory / 2 / config.memorySize;
        return (int)MIN(cpu, ram);
    }
}

int bs_doctor(void) {
    @autoreleasepool {
        VZVirtualMachineConfiguration *config = configuration();
        if (!config) return -1;
        printf("apple/arm64: VZ configuration valid; network=none; %lu vCPU; %llu MiB; boot not tested\n",
               (unsigned long)config.CPUCount, (unsigned long long)(config.memorySize >> 20));
        return 0;
    }
}

static dispatch_time_t after(int seconds) {
    return dispatch_time(DISPATCH_TIME_NOW, seconds * (int64_t)NSEC_PER_SEC);
}

static void connectGuest(dispatch_semaphore_t done, int attempts) {
    if (!attempts || machine.state != VZVirtualMachineStateRunning) {
        dispatch_semaphore_signal(done);
        return;
    }
    VZVirtioSocketDevice *socket = (VZVirtioSocketDevice *)machine.socketDevices.firstObject;
    [socket connectToPort:4050 completionHandler:^(VZVirtioSocketConnection *peer, NSError *error) {
        if (!peer) {
            if (attempts == 1) fprintf(stderr, "vsock: %s\n", error.localizedDescription.UTF8String);
            dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 5 * NSEC_PER_MSEC), queue, ^{
                connectGuest(done, attempts - 1);
            });
            return;
        }
        connection = peer;
        channel = peer.fileDescriptor;
        dispatch_semaphore_signal(done);
    }];
}

int bs_boot(void) {
    @autoreleasepool {
        VZVirtualMachineConfiguration *config = configuration();
        if (!config) return -1;
        signal(SIGPIPE, SIG_IGN);
        queue = dispatch_queue_create("sandbox.apple.vm", DISPATCH_QUEUE_SERIAL);
        dispatch_semaphore_t ready = dispatch_semaphore_create(0);
        dispatch_async(queue, ^{
            machine = [[VZVirtualMachine alloc] initWithConfiguration:config queue:queue];
            [machine startWithCompletionHandler:^(NSError *error) {
                if (error) {
                    fprintf(stderr, "VZ start: %s\n", error.localizedDescription.UTF8String);
                    dispatch_semaphore_signal(ready);
                } else {
                    connectGuest(ready, 2000);
                }
            }];
        });
        if (dispatch_semaphore_wait(ready, after(15)) || channel < 0) {
            fprintf(stderr, "guest vsock not ready\n");
            return -1;
        }

        return 0;
    }
}

void bs_deadline(int milliseconds) {
    dispatch_sync(queue, ^{
        unsigned ticket = ++generation;
        if (input_seconds) return;
        if (milliseconds <= 0) return;
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, milliseconds * (int64_t)NSEC_PER_MSEC), queue, ^{
            if (ticket == generation && connection) {
                timedOut = YES;
                shutdown(connection.fileDescriptor, SHUT_RDWR);
            }
        });
    });
}

int bs_expired(void) {
    bs_deadline(0);
    return timedOut || input_timeout ? 1 : 0;
}

extern int bs_peer_fd(void);

int bs_read(uint8_t *p, size_t n) {
    if (input_seconds) return input_read(channel, p, n);
    // Cancellation: if a named client disconnects before completion, invalidate
    // the session rather than leaving a silent command running until its deadline.
    int client = bs_peer_fd();
    if (client < 0) return read_all(channel, p, n);
    struct pollfd fds[] = {{channel, POLLIN, 0}, {client, POLLIN, 0}};
    while (n) {
        int ready = poll(fds, 2, -1);
        if (ready < 0 && errno == EINTR) continue;
        if (ready < 0 || fds[1].revents) return -1;
        ssize_t size = read(channel, p, n);
        if (size <= 0) return -1;
        p += size;
        n -= size;
    }
    return 0;
}
int bs_write(const uint8_t *p, size_t n) { return write_all(channel, p, n); }
int bs_output(int fd, const uint8_t *p, size_t n) { return write_all(fd, p, n); }

int bs_stop(void) {
    if (!queue) return 0;
    dispatch_semaphore_t done = dispatch_semaphore_create(0);
    __block int result = -1;
    dispatch_async(queue, ^{
        [connection close];
        connection = nil;
        channel = -1;
        if (!machine.canStop) {
            result = (!machine || machine.state == VZVirtualMachineStateStopped) ? 0 : -1;
            machine = nil;
            dispatch_semaphore_signal(done);
            return;
        }
        [machine stopWithCompletionHandler:^(NSError *error) {
            if (error) fprintf(stderr, "VZ stop: %s\n", error.localizedDescription.UTF8String);
            result = !error && machine.state == VZVirtualMachineStateStopped ? 0 : -1;
            machine = nil;
            dispatch_semaphore_signal(done);
        }];
    });
    return dispatch_semaphore_wait(done, after(5)) ? -1 : result;
}
