/* Rebuild: zig cc -target x86_64-windows-gnu -O2 -s -o win_trampoline.exe trampoline.c
   CreateProcess cannot start a shebang script or a .cmd (WinError 193). This
   console exe runs "<self>.python" (the interpreter path, UTF-16LE) on
   "<self>.py" and appends the original command line after argv0, so a spaced
   argument stays one argument. stdout, stderr and the exit code are the
   interpreter's. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>

static void fail(const char *msg) {
    HANDLE err = GetStdHandle(STD_ERROR_HANDLE);
    DWORD n = 0;
    if (err != NULL && err != INVALID_HANDLE_VALUE)
        WriteFile(err, msg, lstrlenA(msg), &n, NULL);
    ExitProcess(1);
}

static WCHAR *skip_argv0(WCHAR *cmd) {
    if (*cmd == L'"') {
        cmd++;
        while (*cmd && *cmd != L'"')
            cmd++;
        if (*cmd == L'"')
            cmd++;
    } else {
        while (*cmd && *cmd != L' ' && *cmd != L'\t')
            cmd++;
    }
    return cmd;
}

int main(void) {
    WCHAR self[1024];
    DWORD len = GetModuleFileNameW(NULL, self, 1023);
    if (len == 0 || len >= 1023)
        fail("trampoline: module path\n");
    self[len] = 0;

    WCHAR pyfile[1040];
    WCHAR script[1040];
    lstrcpyW(pyfile, self);
    lstrcatW(pyfile, L".python");
    lstrcpyW(script, self);
    lstrcatW(script, L".py");

    HANDLE file = CreateFileW(pyfile, GENERIC_READ, FILE_SHARE_READ, NULL, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    if (file == INVALID_HANDLE_VALUE)
        fail("trampoline: no python path\n");
    WCHAR python[1024];
    DWORD got = 0;
    BOOL read = ReadFile(file, python, sizeof(python) - sizeof(WCHAR), &got, NULL);
    CloseHandle(file);
    if (!read)
        fail("trampoline: read python\n");
    python[got / sizeof(WCHAR)] = 0;
    for (WCHAR *p = python; *p; p++) {
        if (*p == L'\r' || *p == L'\n') {
            *p = 0;
            break;
        }
    }
    if (python[0] == 0)
        fail("trampoline: empty python\n");

    WCHAR cmd[32768];
    lstrcpyW(cmd, L"\"");
    lstrcatW(cmd, python);
    lstrcatW(cmd, L"\" \"");
    lstrcatW(cmd, script);
    lstrcatW(cmd, L"\"");
    lstrcatW(cmd, skip_argv0(GetCommandLineW()));

    STARTUPINFOW si;
    PROCESS_INFORMATION pi;
    ZeroMemory(&si, sizeof si);
    ZeroMemory(&pi, sizeof pi);
    si.cb = sizeof si;
    si.dwFlags = STARTF_USESTDHANDLES;
    si.hStdInput = GetStdHandle(STD_INPUT_HANDLE);
    si.hStdOutput = GetStdHandle(STD_OUTPUT_HANDLE);
    si.hStdError = GetStdHandle(STD_ERROR_HANDLE);
    SetHandleInformation(si.hStdInput, HANDLE_FLAG_INHERIT, HANDLE_FLAG_INHERIT);
    SetHandleInformation(si.hStdOutput, HANDLE_FLAG_INHERIT, HANDLE_FLAG_INHERIT);
    SetHandleInformation(si.hStdError, HANDLE_FLAG_INHERIT, HANDLE_FLAG_INHERIT);

    if (!CreateProcessW(python, cmd, NULL, NULL, TRUE, 0, NULL, NULL, &si, &pi))
        fail("trampoline: create process\n");
    WaitForSingleObject(pi.hProcess, INFINITE);
    DWORD code = 1;
    GetExitCodeProcess(pi.hProcess, &code);
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    ExitProcess(code);
}
