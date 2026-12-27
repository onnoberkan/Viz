// Viz.app as people see it. Box does not sync symbolic links, and the real app is full of them, so the real app
// travels inside this one as Resources/app.zip. The first time on each Mac this unpacks it into
// ~/Library/Application Support/Viz/<build>, then it starts it. VIZ_DELIVERY tells it which folder it came from.
#include <CoreFoundation/CoreFoundation.h>
#include <dlfcn.h>
#include <limits.h>
#include <mach-o/dyld.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

extern char **environ;

static int run(char *const argv[]) {
    pid_t pid; int status = -1;
    if (posix_spawn(&pid, argv[0], NULL, NULL, argv, environ)) return -1;
    return waitpid(pid, &status, 0) == pid && WIFEXITED(status) ? WEXITSTATUS(status) : -1;
}

static void stop(const char *why) {
    fprintf(stderr, "Viz: %s\n", why);
    if (!getenv("QT_QPA_PLATFORM")) {
        CFStringRef text = CFStringCreateWithCString(NULL, why, kCFStringEncodingUTF8);
        CFUserNotificationDisplayAlert(0, kCFUserNotificationStopAlertLevel, NULL, NULL, NULL, CFSTR("Viz could not open"), text, NULL, NULL, NULL, NULL);
    }
    exit(1);
}

// macOS runs a downloaded app from a hidden copy. Ask it where the app really is.
static void original(char *path) {
    void *security = dlopen("/System/Library/Frameworks/Security.framework/Security", RTLD_LAZY);
    CFURLRef (*find)(CFURLRef, CFErrorRef *) = security ? dlsym(security, "SecTranslocateCreateOriginalPathForURL") : NULL;
    CFURLRef here = CFURLCreateFromFileSystemRepresentation(NULL, (const UInt8 *)path, strlen(path), true);
    CFURLRef found = find && here && strstr(path, "/AppTranslocation/") ? find(here, NULL) : NULL;
    if (found) CFURLGetFileSystemRepresentation(found, true, (UInt8 *)path, PATH_MAX);
}

int main(int argc, char *argv[]) {
    char raw[PATH_MAX], here[PATH_MAX], delivery[PATH_MAX], zip[PATH_MAX], store[PATH_MAX], build[PATH_MAX], app[PATH_MAX], temporary[PATH_MAX], partial[PATH_MAX];
    uint32_t size = sizeof raw;
    if (_NSGetExecutablePath(raw, &size) || !realpath(raw, here)) stop("Its own location could not be read.");
    for (int i = 0; i < 3; i++) *strrchr(here, '/') = 0;                // Viz.app/Contents/MacOS/Viz
    snprintf(zip, sizeof zip, "%s/Contents/Resources/app.zip", here);
    strcpy(delivery, here); original(delivery); *strrchr(delivery, '/') = 0;
    if (strstr(delivery, "/AppTranslocation/")) stop("macOS is running it from a temporary copy. In Finder, drag Viz out of its folder and back in, then open it again.");
    const char *home = getenv("VIZ_STORE") ? getenv("VIZ_STORE") : getenv("HOME");
    if (!home) stop("The home folder could not be found.");
    snprintf(store, sizeof store, "%s/Library/Application Support/Viz", home);
    snprintf(build, sizeof build, "%s/" VIZ_BUILD, store);
    snprintf(app, sizeof app, "%s/Viz.app/Contents/MacOS/Viz", build);
    if (access(app, X_OK)) {
        snprintf(temporary, sizeof temporary, "%s/unpacking-XXXXXX", store);
        run((char *[]){"/bin/mkdir", "-p", store, NULL});
        if (!mkdtemp(temporary)) stop("The Application Support folder cannot be written to.");
        snprintf(partial, sizeof partial, "%s/app", temporary);
        // Opening this app already approved its signed contents, so the unpacked app needs no second approval.
        int failed = run((char *[]){"/usr/bin/ditto", "-x", "-k", "--noqtn", zip, partial, NULL});
        if (!failed) rename(partial, build);                            // a second start may have finished first
        run((char *[]){"/bin/rm", "-rf", temporary, NULL});
        // Older builds go, unless one is open.
        if (!failed) run((char *[]){"/bin/sh", "-c", "pgrep -f '[S]upport/Viz/.*/Contents/MacOS/' >/dev/null || find \"$1\" -mindepth 1 -maxdepth 1 ! -name \"$2\" -exec rm -rf {} +", "sh", store, VIZ_BUILD, NULL});
        if (access(app, X_OK)) stop(failed ? "The app is incomplete or the disk is full. Let Box finish syncing, then try again." : "The app could not be unpacked.");
    }
    setenv("VIZ_DELIVERY", delivery, 1);
    argv[0] = app; execv(app, argv);
    stop("The unpacked app did not start.");
}
