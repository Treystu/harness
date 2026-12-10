"""Test-owned T3 target application: spawned and fully owned by the proof.

A minimal Win32 window with an Edit control and a Save button. On Save it
opens the standard Windows Save As common dialog (#32770, "Save As") and
writes the Edit control's text to the chosen file. Owned entirely by the
proof that spawns it; the proof records its PID and identity triple before
acting and is responsible for closing it.
"""
import ctypes
import ctypes.wintypes as wt
import os
import sys

user32 = ctypes.windll.user32
user32.CreateWindowExW.restype = wt.HWND
user32.DefWindowProcW.argtypes = [wt.HWND, ctypes.c_uint, wt.WPARAM, wt.LPARAM]
user32.DefWindowProcW.restype = ctypes.c_ssize_t
kernel32 = ctypes.windll.kernel32
comdlg32 = ctypes.windll.comdlg32

CLASS_NAME = "T3ProofTarget"
WM_CREATE = 0x0001
WM_COMMAND = 0x0111
WM_CLOSE = 0x0010
WM_DESTROY = 0x0002
BN_CLICKED = 0
ID_SAVE_BTN = 100
ID_EDIT = 101

WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, ctypes.c_uint, wt.WPARAM, wt.LPARAM)

class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("style", ctypes.c_uint),
                ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", wt.HINSTANCE),
                ("hIcon", wt.HICON), ("hCursor", wt.HCURSOR),
                ("hbrBackground", wt.HBRUSH), ("lpszMenuName", wt.LPCWSTR),
                ("lpszClassName", wt.LPCWSTR), ("hIconSm", wt.HICON)]

class MSG(ctypes.Structure):
    _fields_ = [("hwnd", wt.HWND), ("message", ctypes.c_uint),
                ("wParam", wt.WPARAM), ("lParam", wt.LPARAM),
                ("time", ctypes.c_ulong), ("pt", wt.POINT)]

class OPENFILENAMEW(ctypes.Structure):
    _fields_ = [("lStructSize", ctypes.c_uint), ("hwndOwner", wt.HWND),
                ("hInstance", wt.HINSTANCE), ("lpstrFilter", wt.LPCWSTR),
                ("lpstrCustomFilter", wt.LPWSTR), ("nMaxCustFilter", ctypes.c_uint),
                ("nFilterIndex", ctypes.c_uint), ("lpstrFile", wt.LPWSTR),
                ("nMaxFile", ctypes.c_uint), ("lpstrFileTitle", wt.LPWSTR),
                ("nMaxFileTitle", ctypes.c_uint), ("lpstrInitialDir", wt.LPCWSTR),
                ("lpstrTitle", wt.LPCWSTR), ("Flags", ctypes.c_uint),
                ("nFileOffset", ctypes.c_ushort), ("nFileExtension", ctypes.c_ushort),
                ("lpstrDefExt", wt.LPCWSTR), ("lCustData", ctypes.c_void_p),
                ("lpfnHook", ctypes.c_void_p), ("lpTemplateName", wt.LPCWSTR),
                ("pvReserved", ctypes.c_void_p), ("dwReserved", ctypes.c_ulong),
                ("FlagsEx", ctypes.c_uint)]

edit_hwnd = [None]
save_btn = [None]
main_hwnd = [None]

def wndproc(hwnd, msg, wparam, lparam):
    if msg == WM_CREATE:
        edit_hwnd[0] = user32.CreateWindowExW(
            0, "Edit", "", 0x50810000, 10, 10, 400, 120, hwnd, ID_EDIT,
            kernel32.GetModuleHandleW(None), None)
        save_btn[0] = user32.CreateWindowExW(
            0, "Button", "Save", 0x50010001, 10, 140, 80, 30, hwnd, ID_SAVE_BTN,
            kernel32.GetModuleHandleW(None), None)
        return 0
    if msg == WM_COMMAND:
        if (wparam & 0xFFFF) == ID_SAVE_BTN and ((wparam >> 16) & 0xFFFF) == BN_CLICKED:
            buf = ctypes.create_unicode_buffer(32768)
            user32.GetWindowTextW(edit_hwnd[0], buf, 32768)
            text = buf.value
            with open(r"C:/Users/SCM/Desktop/t3appdbg.txt","w") as _f:
                _f.write("edit_hwnd=%s text=%r" % (edit_hwnd[0], text))
            ofn = OPENFILENAMEW()
            ofn.lStructSize = ctypes.sizeof(OPENFILENAMEW)
            ofn.hwndOwner = hwnd
            ofn.lpstrFilter = "Text files\0*.txt\0All files\0*.*\0"
            ofn.lpstrFile = ctypes.cast(buf, wt.LPWSTR)
            ofn.nMaxFile = 32768
            ofn.lpstrTitle = "Save As"
            ofn.Flags = 0x00000002 | 0x00000004  # OFN_OVERWRITEPROMPT | OFN_HIDEREADONLY
            ok = comdlg32.GetSaveFileNameW(ctypes.byref(ofn))
            if not ok:
                err = comdlg32.CommDlgExtendedError()
                user32.MessageBoxW(hwnd, "GetSaveFileName failed err=%d" % err, "Debug", 0x10)
            else:
                path = buf.value
                try:
                    with open(path, "w", encoding="utf-8") as f:
                        f.write(text)
                    user32.MessageBoxW(hwnd, "Saved to " + path, "Debug", 0x40)
                except Exception as e:
                    user32.MessageBoxW(hwnd, str(e), "Error", 0x10)
            return 0
    if msg == WM_CLOSE:
        user32.DestroyWindow(hwnd)
        return 0
    if msg == WM_DESTROY:
        user32.PostQuitMessage(0)
        return 0
    return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

def main():
    hinst = kernel32.GetModuleHandleW(None)
    wc = WNDCLASSEXW()
    wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
    wc.style = 0x0003  # CS_HREDRAW | CS_VREDRAW
    wc.lpfnWndProc = WNDPROC(wndproc)
    wc.hInstance = hinst
    wc.hCursor = user32.LoadCursorW(None, 32512)  # IDC_ARROW
    wc.hbrBackground = 6  # COLOR_WINDOW+1? 6 = COLOR_WINDOW+1? use 5+1
    wc.lpszClassName = CLASS_NAME
    if not user32.RegisterClassExW(ctypes.byref(wc)):
        print("RegisterClassEx failed", file=sys.stderr)
        sys.exit(1)
    title = "T3 Proof Target - %d" % os.getpid()
    main_hwnd[0] = user32.CreateWindowExW(
        0, CLASS_NAME, title, 0x00CF0000,  # WS_OVERLAPPEDWINDOW
        100, 100, 460, 220, None, None, hinst, None)
    if not main_hwnd[0]:
        print("CreateWindow failed", file=sys.stderr)
        sys.exit(1)
    user32.ShowWindow(main_hwnd[0], 1)  # SW_SHOWNORMAL
    user32.UpdateWindow(main_hwnd[0])
    msg = MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))
    sys.exit(0)

if __name__ == "__main__":
    main()
