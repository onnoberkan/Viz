import hashlib
import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

VERSION = '3.17.4'
BUILD = '105'
PACKAGES = ('pyinstaller==6.22.3', 'PySide6_Essentials==6.12.0', 'pyqtgraph==0.14.0', 'numpy==2.5.4', 'scipy==1.18.1',
            'scikit-learn==1.9.1', 'astropy==8.0.2', 'threadpoolctl==3.7.0', 'pillow==13.0.0')
SOURCE = Path(__file__).resolve().parent
ENVIRONMENT = Path(os.environ.get('VIZ_VENV', Path.home() / '.venvs/Viz'))
WORK = Path(os.environ.get('VIZ_BUILD_DIR', Path.home() / 'Library/Caches/Viz build'))
STARTER = r'''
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
    pid_t pid;
    int status = -1;
    if (posix_spawn(&pid, argv[0], NULL, NULL, argv, environ)) return -1;
    return waitpid(pid, &status, 0) == pid && WIFEXITED(status) ? WEXITSTATUS(status) : -1;
}

static void stop(const char *why) {
    fprintf(stderr, "Viz: %s\n", why);
    if (!getenv("QT_QPA_PLATFORM")) {
        CFStringRef text = CFStringCreateWithCString(NULL, why, kCFStringEncodingUTF8);
        CFUserNotificationDisplayAlert(0, kCFUserNotificationStopAlertLevel, NULL, NULL, NULL,
                                       CFSTR("Viz could not open"), text, NULL, NULL, NULL, NULL);
    }
    exit(1);
}

static void original(char *path) {
    void *security = dlopen("/System/Library/Frameworks/Security.framework/Security", RTLD_LAZY);
    CFURLRef (*find)(CFURLRef, CFErrorRef *) =
        security ? dlsym(security, "SecTranslocateCreateOriginalPathForURL") : NULL;
    CFURLRef here = CFURLCreateFromFileSystemRepresentation(NULL, (const UInt8 *)path, strlen(path), true);
    CFURLRef found = find && here && strstr(path, "/AppTranslocation/") ? find(here, NULL) : NULL;
    if (found) CFURLGetFileSystemRepresentation(found, true, (UInt8 *)path, PATH_MAX);
}

int main(int argc, char *argv[]) {
    char raw[PATH_MAX], here[PATH_MAX], delivery[PATH_MAX], zip[PATH_MAX], store[PATH_MAX], build[PATH_MAX];
    char app[PATH_MAX], temporary[PATH_MAX], partial[PATH_MAX];
    uint32_t size = sizeof raw;
    if (_NSGetExecutablePath(raw, &size) || !realpath(raw, here)) stop("Its own location could not be read.");
    for (int i = 0; i < 3; i++) *strrchr(here, '/') = 0;
    snprintf(zip, sizeof zip, "%s/Contents/Resources/app.zip", here);
    strcpy(delivery, here);
    original(delivery);
    *strrchr(delivery, '/') = 0;
    if (strstr(delivery, "/AppTranslocation/"))
        stop("macOS is running it from a temporary copy. "
             "In Finder, drag Viz out of its folder and back in, then open it again.");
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

        int failed = run((char *[]){"/usr/bin/ditto", "-x", "-k", "--noqtn", zip, partial, NULL});
        if (!failed) rename(partial, build);
        run((char *[]){"/bin/rm", "-rf", temporary, NULL});

        if (!failed) run((char *[]){"/bin/sh", "-c",
            "pgrep -f '[S]upport/Viz/.*/Contents/MacOS/' >/dev/null || "
            "find \"$1\" -mindepth 1 -maxdepth 1 ! -name \"$2\" -exec rm -rf {} +", "sh", store, VIZ_BUILD, NULL});
        if (access(app, X_OK))
            stop(failed ? "The app is incomplete or the disk is full. Let Box finish syncing, then try again."
                        : "The app could not be unpacked.");
    }
    setenv("VIZ_DELIVERY", delivery, 1);
    argv[0] = app;
    execv(app, argv);
    stop("The unpacked app did not start.");
}
'''


def run(*command, **options):
    subprocess.run([str(part) for part in command], check=True, **options)


def set_up_python():
    python = ENVIRONMENT / 'bin/python'
    if not python.exists():
        run('python3.12', '-m', 'venv', ENVIRONMENT)
        run(python, '-m', 'pip', 'install', *PACKAGES)
        run(python, '-m', 'pip', 'install', '--no-deps', 'finnpy==2.0.0')
    return python


def build_app(python):
    run(python, '-m', 'PyInstaller', '--noconfirm', '--onedir', '--windowed', '--target-arch', 'arm64', '--name', 'Viz',
        '--osx-bundle-identifier', 'local.intraop.viz', '--distpath', WORK / 'dist', '--workpath', WORK / 'work',
        '--specpath', WORK, '--paths', SOURCE, SOURCE / 'viz.py',
        env={**os.environ, 'PYINSTALLER_CONFIG_DIR': str(WORK / 'pyinstaller-config')})
    app = WORK / 'dist/Viz.app'
    details = app / 'Contents/Info.plist'
    values = plistlib.loads(details.read_bytes())
    values.update(CFBundleShortVersionString=VERSION, CFBundleVersion=BUILD, LSMinimumSystemVersion='14.4')
    details.write_bytes(plistlib.dumps(values))
    run('codesign', '--force', '--deep', '--sign', '-', app)
    return app


def wrap_in_starter(app):
    starter = WORK / 'starter/Viz.app'
    shutil.rmtree(starter.parent, ignore_errors=True)
    resources, programs = starter / 'Contents/Resources', starter / 'Contents/MacOS'
    resources.mkdir(parents=True)
    programs.mkdir()
    shutil.copy(app / 'Contents/Info.plist', starter / 'Contents')
    shutil.copy(app / 'Contents/Resources/icon-windowed.icns', resources)
    packed = resources / 'app.zip'
    run('ditto', '-c', '-k', '--norsrc', '--noextattr', '--keepParent', app, packed)
    name = f'{VERSION}-{hashlib.sha256(packed.read_bytes()).hexdigest()[:12]}'
    run('clang', '-O2', '-Wall', '-arch', 'arm64', '-mmacosx-version-min=11.0', '-framework', 'CoreFoundation',
        f'-DVIZ_BUILD="{name}"', '-x', 'c', '-o', programs / 'Viz', '-', input=STARTER.encode())
    run('codesign', '--force', '--sign', '-', starter)
    return starter


def main():
    python = set_up_python()
    if Path(sys.prefix).resolve() != ENVIRONMENT.resolve():
        os.execv(python, [str(python), str(Path(__file__).resolve()), *sys.argv[1:]])
    target = Path(sys.argv[1] if len(sys.argv) > 1 else SOURCE.parent).resolve() / 'Viz.app'
    starter = wrap_in_starter(build_app(python))
    shutil.rmtree(target, ignore_errors=True)
    run('ditto', starter, target)
    shutil.rmtree(WORK / 'dist')
    shutil.rmtree(WORK / 'starter')
    print(f'Built {target}')


if __name__ == '__main__':
    main()
