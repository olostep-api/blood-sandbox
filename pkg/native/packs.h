#pragma once
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdio.h>
#include <string.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>

// The boot adapters accept only the runtime selector, never caller paths.
static const char *const packs[] = {"base", "blood", "python", "node", "bash", "browser", "pdf"};
#define PACK_COUNT 7
static int selection;

static int selected(int i) {
    return i == 0 ? selection != 0 : (selection & (1 << (i - 1))) != 0;
}

static int select_packs(const char *dir, int bits) {
    if (bits < 0 || bits > 63) return -1;
    selection = bits;
    char path[PATH_MAX], line[32];
    // Managed installations hold the shared lock for this VM's lifetime.
    // Source builds have no activation pointer or installer lock.
    if (snprintf(path, sizeof(path), "%s/.in-use", dir) >= (int)sizeof(path)) return -1;
    int lock = open(path, O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
    if (lock >= 0) {
        struct stat before, after;
        if (flock(lock, LOCK_SH | LOCK_NB) || fstat(lock, &before) || lstat(path, &after) ||
            before.st_dev != after.st_dev || before.st_ino != after.st_ino) {
            close(lock);
            return -1;
        }
    } else if (errno != ENOENT) return -1;
    if (snprintf(path, sizeof(path), "%s/profile", dir) >= (int)sizeof(path)) return -1;
    FILE *profile = fopen(path, "r");
    if (!profile) return -1;
    unsigned installed = 0;
    while (fgets(line, sizeof(line), profile)) {
        line[strcspn(line, "\n")] = 0;
        for (int i = 0; i < PACK_COUNT; i++) {
            if (!strcmp(line, packs[i])) installed |= 1u << i;
        }
    }
    fclose(profile);
    for (int i = 0; i < PACK_COUNT; i++) {
        if (!selected(i)) continue;
        struct stat st;
        if (!(installed & (1u << i)) ||
            snprintf(path, sizeof(path), "%s/%s.sqfs", dir, packs[i]) >= (int)sizeof(path) ||
            lstat(path, &st) || !S_ISREG(st.st_mode) || !st.st_size) {
            if (!strcmp(packs[i], "pdf")) {
                fprintf(stderr, "sandbox: missing runtime pack 'pdf'; it needs a source build with PACKS=pdf\n");
                return -1;
            }
            fprintf(stderr, "sandbox: missing runtime pack '%s'; use blood-sandbox install %s or rebuild with PACKS\n",
                    packs[i], packs[i]);
            return -1;
        }
    }
    return 0;
}
