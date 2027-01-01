param(
    [string]$ConfigDir = '',
    [string]$SupervisorDir = '',
    [string]$Repo = '',
    [int]$Port = 8765,
    [int]$ProbeTimeoutMs = 12000,
    [string]$OpenUrl = '',
    [string]$OpenScript = '',
    [string]$StartScript = '',
    [string]$StopScript = '',
    [string]$ServerExe = '',
    [string]$ServerArgumentsTemplate = 'serve --host 127.0.0.1 --port {port} --log-file "{log}"',
    [string]$ControlExe = '',
    [string]$ControlRepo = '',
    [int]$ControlPort = 0,
    [int]$MemoryBoundMb = 0,
    [int]$HardRssMb = 0,
    [int]$CriticalFreeMb = 0,
    [int]$SustainedOverrunCycles = 3,
    [int]$DrainTimeoutSeconds = 0,
    [int]$RecycleDeadlineSeconds = 30,
    [string]$ExpectedCommit = '',
    [string]$ExpectedVersion = '0.6.0',
    [int]$StopDeadlineMs = 1000,
    [switch]$SimulateStopFailure,
    [int]$CycleSeconds = 30,
    [int]$RunForSeconds = 0,
    [switch]$SnapshotJson,
    [switch]$OpenTargetPath,
    [switch]$StopAction,
    [switch]$EmergencyStop,
    [int]$HealthFailureThreshold = 2,
    [switch]$ActiveRunStateProbe,
    [int]$ProbeCurrentPid = 0,
    [long]$ProbeCurrentBirthTicks = 0,
    [int]$SimulateStallMs = 0,
    [switch]$SimulateQueryFailure
)

$ErrorActionPreference = 'Continue'

# Harness Windows service: the one product that supervises the local GUI server
# and owns the status tray in the same process. One scheduled task starts this
# script; the tray is its control surface, not a second service.
if (-not $ConfigDir) { $ConfigDir = Join-Path $env:USERPROFILE '.config\harness' }
if (-not $SupervisorDir) { $SupervisorDir = Join-Path $env:USERPROFILE '.harness\supervisor' }
if (-not $Repo) { $Repo = Split-Path -Parent $PSScriptRoot }
if (-not $OpenUrl) { $OpenUrl = Join-Path $ConfigDir 'gui-open.url' }
if (-not $StartScript) { $StartScript = Join-Path $SupervisorDir 'start-supervisor.ps1' }
if (-not $StopScript) { $StopScript = Join-Path $SupervisorDir 'stop-supervisor.ps1' }
if (-not $ServerExe) { $ServerExe = Join-Path $Repo '.venv\Scripts\harness.exe' }
if (-not $ControlRepo) { $ControlRepo = $Repo }
if ($ControlPort -le 0) { $ControlPort = $Port + 1 }

$State = Join-Path $SupervisorDir 'state.json'
$ServiceLog = Join-Path $SupervisorDir 'supervisor.log'
$TrayLog = Join-Path $SupervisorDir 'tray.log'
$ServeLog = Join-Path (Split-Path -Parent $SupervisorDir) 'logs\serve-8765.log'
$Probe = Join-Path $SupervisorDir 'mcp-probe.py'
$DrainAudit = Join-Path $SupervisorDir 'drain_audit.jsonl'
$PyExe = Join-Path $Repo '.venv\Scripts\python.exe'
$HarnessExe = Join-Path $Repo '.venv\Scripts\harness.exe'
$StateMaxAgeSeconds = 120
$TaskName = 'Harness-Gui-Supervisor'
$McpProbeSeconds = 300

New-Item -ItemType Directory -Force -Path $SupervisorDir | Out-Null
New-Item -ItemType Directory -Force -Path (Split-Path -Parent $ServeLog) | Out-Null
$env:PYTHONPATH = $Repo
$env:HARNESS_UI_PORT = "$Port"
# The managed server and the control daemon must resolve the same supervisor
# folder this script was given (#1192 P2), not the operator default.
$env:HARNESS_SUPERVISOR_DIR = $SupervisorDir

function Initialize-HarnessNative {
    if ('HarnessNativeStop' -as [type]) { return $true }
    try {
        Add-Type -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;

public class HarnessProcessEntry {
    public int Pid;
    public int ParentPid;
}

public static class HarnessNativeStop {
    const uint PROCESS_TERMINATE = 0x0001;
    const uint PROCESS_QUERY_LIMITED_INFORMATION = 0x1000;
    const uint SYNCHRONIZE = 0x00100000;
    const uint TH32CS_SNAPPROCESS = 0x00000002;
    const uint WAIT_OBJECT_0 = 0;
    const uint STILL_ACTIVE = 259;
    const int ERROR_NO_MORE_FILES = 18;
    const int AF_INET = 2;
    const int TCP_TABLE_OWNER_PID_LISTENER = 3;

    [StructLayout(LayoutKind.Sequential)]
    struct FILETIME { public uint dwLowDateTime; public uint dwHighDateTime; }

    [StructLayout(LayoutKind.Sequential)]
    struct PROCESS_MEMORY_COUNTERS {
        public uint cb;
        public uint PageFaultCount;
        public UIntPtr PeakWorkingSetSize;
        public UIntPtr WorkingSetSize;
        public UIntPtr QuotaPeakPagedPoolUsage;
        public UIntPtr QuotaPagedPoolUsage;
        public UIntPtr QuotaPeakNonPagedPoolUsage;
        public UIntPtr QuotaNonPagedPoolUsage;
        public UIntPtr PagefileUsage;
        public UIntPtr PeakPagefileUsage;
    }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    struct PROCESSENTRY32 {
        public uint dwSize;
        public uint cntUsage;
        public uint th32ProcessID;
        public IntPtr th32DefaultHeapID;
        public uint th32ModuleID;
        public uint cntThreads;
        public uint th32ParentProcessID;
        public int pcPriClassBase;
        public uint dwFlags;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 260)] public string szExeFile;
    }

    [DllImport("kernel32.dll", SetLastError = true)]
    static extern IntPtr OpenProcess(uint access, bool inherit, int pid);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool GetProcessTimes(IntPtr h, out FILETIME creation, out FILETIME exit, out FILETIME kernel, out FILETIME user);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool GetExitCodeProcess(IntPtr h, out uint code);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool TerminateProcess(IntPtr h, uint code);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern uint WaitForSingleObject(IntPtr h, uint ms);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool CloseHandle(IntPtr h);
    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    static extern bool QueryFullProcessImageName(IntPtr h, uint flags, StringBuilder name, ref uint size);
    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    static extern IntPtr CreateToolhelp32Snapshot(uint flags, uint pid);
    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    static extern bool Process32First(IntPtr snap, ref PROCESSENTRY32 entry);
    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    static extern bool Process32Next(IntPtr snap, ref PROCESSENTRY32 entry);
    [DllImport("iphlpapi.dll", SetLastError = true)]
    static extern uint GetExtendedTcpTable(IntPtr table, ref int size, bool order, int af, int tableClass, uint reserved);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool K32GetProcessMemoryInfo(IntPtr h, out PROCESS_MEMORY_COUNTERS counters, uint cb);

    static long ReadBirth(IntPtr h, out int error) {
        FILETIME c, e, k, u;
        if (!GetProcessTimes(h, out c, out e, out k, out u)) {
            error = Marshal.GetLastWin32Error();
            return 0;
        }
        error = 0;
        return ((long)c.dwHighDateTime << 32) | (long)c.dwLowDateTime;
    }

    static string ReadImage(IntPtr h, out int error) {
        StringBuilder sb = new StringBuilder(32768);
        uint size = (uint)sb.Capacity;
        if (!QueryFullProcessImageName(h, 0, sb, ref size)) {
            error = Marshal.GetLastWin32Error();
            return null;
        }
        error = 0;
        return sb.ToString();
    }

    static IntPtr OpenRaw(int pid, out string status, out long birth, out string image) {
        status = "query_failed";
        birth = 0;
        image = null;
        if (pid <= 0) { status = "gone"; return IntPtr.Zero; }
        IntPtr h = OpenProcess(PROCESS_TERMINATE | PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE, false, pid);
        if (h == IntPtr.Zero) {
            int err = Marshal.GetLastWin32Error();
            if (err == 87) { status = "gone"; } else { status = "query_failed:" + err.ToString(); }
            return IntPtr.Zero;
        }
        uint code;
        if (!GetExitCodeProcess(h, out code)) {
            int err = Marshal.GetLastWin32Error();
            CloseHandle(h);
            status = "query_failed:" + err.ToString();
            return IntPtr.Zero;
        }
        if (code != STILL_ACTIVE) { CloseHandle(h); status = "gone"; return IntPtr.Zero; }
        int terr;
        long b = ReadBirth(h, out terr);
        if (b <= 0) { CloseHandle(h); status = "query_failed:" + terr.ToString(); return IntPtr.Zero; }
        string img = ReadImage(h, out terr);
        if (img == null) { CloseHandle(h); status = "query_failed:" + terr.ToString(); return IntPtr.Zero; }
        birth = b;
        image = img;
        status = "ok";
        return h;
    }

    public static IntPtr OpenVerified(int pid, long expectedBirth, string expectedImage, out string status, out long actualBirth, out string actualImage) {
        string st; long b; string img;
        IntPtr h = OpenRaw(pid, out st, out b, out img);
        status = st; actualBirth = b; actualImage = img;
        if (h == IntPtr.Zero) { return IntPtr.Zero; }
        if (expectedBirth <= 0 || string.IsNullOrEmpty(expectedImage) || b != expectedBirth || !string.Equals(img, expectedImage, StringComparison.OrdinalIgnoreCase)) {
            CloseHandle(h);
            status = "refused_identity";
            return IntPtr.Zero;
        }
        return h;
    }

    public static IntPtr OpenFresh(int pid, out string status, out long actualBirth, out string actualImage) {
        string st; long b; string img;
        IntPtr h = OpenRaw(pid, out st, out b, out img);
        status = st; actualBirth = b; actualImage = img;
        return h;
    }

    public static void Close(IntPtr handle) {
        if (handle != IntPtr.Zero) { CloseHandle(handle); }
    }

    public static string Kill(IntPtr handle, int timeoutMs) {
        if (handle == IntPtr.Zero) { return "gone"; }
        uint code;
        if (!GetExitCodeProcess(handle, out code)) { return "query_failed:" + Marshal.GetLastWin32Error().ToString(); }
        if (code != STILL_ACTIVE) { return "gone"; }
        if (!TerminateProcess(handle, 1)) { return "terminate_failed:" + Marshal.GetLastWin32Error().ToString(); }
        uint waited = WaitForSingleObject(handle, (uint)Math.Max(1, timeoutMs));
        if (waited != WAIT_OBJECT_0) { return "still_alive:" + waited.ToString(); }
        return "terminated";
    }

    public static int InspectIdentity(int pid, out long birth, out string image) {
        string st; string img; long b;
        IntPtr h = OpenRaw(pid, out st, out b, out img);
        birth = b; image = img;
        if (h != IntPtr.Zero) { CloseHandle(h); return 1; }
        if (st == "gone") { return 0; }
        return -1;
    }

    public static bool IdentityMatches(int pid, long expectedBirth, string expectedImage) {
        if (pid <= 0 || expectedBirth <= 0 || string.IsNullOrEmpty(expectedImage)) { return false; }
        string st; string img; long b;
        IntPtr h = OpenRaw(pid, out st, out b, out img);
        if (h == IntPtr.Zero) { return false; }
        CloseHandle(h);
        return b == expectedBirth && string.Equals(img, expectedImage, StringComparison.OrdinalIgnoreCase);
    }

    public static HarnessProcessEntry[] Snapshot(out int error) {
        error = 0;
        IntPtr snap = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
        if (snap == new IntPtr(-1)) { error = Marshal.GetLastWin32Error(); return null; }
        try {
            List<HarnessProcessEntry> list = new List<HarnessProcessEntry>();
            PROCESSENTRY32 pe = new PROCESSENTRY32();
            pe.dwSize = (uint)Marshal.SizeOf(typeof(PROCESSENTRY32));
            if (!Process32First(snap, ref pe)) {
                int err = Marshal.GetLastWin32Error();
                if (err != ERROR_NO_MORE_FILES) { error = err; return null; }
                return list.ToArray();
            }
            while (true) {
                HarnessProcessEntry e = new HarnessProcessEntry();
                e.Pid = (int)pe.th32ProcessID;
                e.ParentPid = (int)pe.th32ParentProcessID;
                list.Add(e);
                if (!Process32Next(snap, ref pe)) {
                    int err = Marshal.GetLastWin32Error();
                    if (err == ERROR_NO_MORE_FILES) { break; }
                    error = err;
                    return null;
                }
            }
            return list.ToArray();
        } finally {
            CloseHandle(snap);
        }
    }

    public static int ListenerPid(int port, out int error) {
        error = 0;
        int size = 0;
        uint res = GetExtendedTcpTable(IntPtr.Zero, ref size, false, AF_INET, TCP_TABLE_OWNER_PID_LISTENER, 0);
        if (res != 0 && res != 122) { error = (int)res; return 0; }
        if (size <= 0) { return 0; }
        IntPtr buf = Marshal.AllocHGlobal(size);
        try {
            res = GetExtendedTcpTable(buf, ref size, false, AF_INET, TCP_TABLE_OWNER_PID_LISTENER, 0);
            if (res != 0) { error = (int)res; return 0; }
            int count = Marshal.ReadInt32(buf);
            for (int i = 0; i < count; i++) {
                IntPtr row = new IntPtr(buf.ToInt64() + 4 + (i * 24));
                uint localPort = (uint)Marshal.ReadInt32(row, 8);
                int p = ((int)(localPort & 0xFF) << 8) | (int)((localPort >> 8) & 0xFF);
                if (p == port) { return Marshal.ReadInt32(row, 20); }
            }
            return 0;
        } finally {
            Marshal.FreeHGlobal(buf);
        }
    }

    // Exact IPv4 loopback/wildcard listeners eligible to serve 127.0.0.1.
    // Different PIDs on the same port are ambiguous, never a ready proof.
    public static int LoopbackListenerPid(int port, out int error) {
        error = 0;
        int size = 0;
        uint res = GetExtendedTcpTable(IntPtr.Zero, ref size, false, AF_INET, TCP_TABLE_OWNER_PID_LISTENER, 0);
        if (res != 0 && res != 122) { error = (int)res; return 0; }
        if (size <= 0) { return 0; }
        IntPtr buf = Marshal.AllocHGlobal(size);
        try {
            res = GetExtendedTcpTable(buf, ref size, false, AF_INET, TCP_TABLE_OWNER_PID_LISTENER, 0);
            if (res != 0) { error = (int)res; return 0; }
            int count = Marshal.ReadInt32(buf);
            int found = 0;
            for (int i = 0; i < count; i++) {
                IntPtr row = new IntPtr(buf.ToInt64() + 4 + (i * 24));
                uint localPort = (uint)Marshal.ReadInt32(row, 8);
                int p = ((int)(localPort & 0xFF) << 8) | (int)((localPort >> 8) & 0xFF);
                if (p != port) { continue; }
                bool eligible = (Marshal.ReadByte(row,4) == 127 &&
                                 Marshal.ReadByte(row,5) == 0 &&
                                 Marshal.ReadByte(row,6) == 0 &&
                                 Marshal.ReadByte(row,7) == 1)
                                || Marshal.ReadInt32(row,4) == 0;
                if (!eligible) { continue; }
                int pid = Marshal.ReadInt32(row,20);
                if (found != 0 && found != pid) { error = -2; return 0; }
                found = pid;
            }
            return found;
        } finally { Marshal.FreeHGlobal(buf); }
    }

    [StructLayout(LayoutKind.Sequential)]
    struct MEMORYSTATUSEX {
        public uint dwLength;
        public uint dwMemoryLoad;
        public ulong ullTotalPhys;
        public ulong ullAvailPhys;
        public ulong ullTotalPageFile;
        public ulong ullAvailPageFile;
        public ulong ullTotalVirtual;
        public ulong ullAvailVirtual;
        public ulong ullAvailExtendedVirtual;
    }

    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool GlobalMemoryStatusEx(ref MEMORYSTATUSEX status);

    public static bool MemoryMb(out int freeMb, out int totalMb) {
        freeMb = 0; totalMb = 0;
        MEMORYSTATUSEX ms = new MEMORYSTATUSEX();
        ms.dwLength = (uint)Marshal.SizeOf(typeof(MEMORYSTATUSEX));
        if (!GlobalMemoryStatusEx(ref ms)) { return false; }
        freeMb = (int)(ms.ullAvailPhys / 1048576UL);
        totalMb = (int)(ms.ullTotalPhys / 1048576UL);
        return true;
    }

    public static int WorkingSetMb(int pid) {
        if (pid <= 0) { return -1; }
        IntPtr h = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid);
        if (h == IntPtr.Zero) { return -1; }
        try {
            PROCESS_MEMORY_COUNTERS c;
            if (!K32GetProcessMemoryInfo(h, out c, (uint)Marshal.SizeOf(typeof(PROCESS_MEMORY_COUNTERS)))) { return -1; }
            return (int)(c.WorkingSetSize.ToUInt64() / 1048576UL);
        } finally {
            CloseHandle(h);
        }
    }

    public static bool Alive(IntPtr handle) {
        if (handle == IntPtr.Zero) { return false; }
        uint code;
        if (!GetExitCodeProcess(handle, out code)) { return true; }
        return code == STILL_ACTIVE;
    }

    public static int DescendsFrom(int pid, int ancestorPid, long ancestorBirth, string ancestorImage) {
        // 1 = verified descendant of the exact live ancestor, 0 = no, -1 = query failed.
        // No CIM: one Toolhelp snapshot plus native handle birth checks.
        if (pid <= 0 || ancestorPid <= 0) { return 0; }
        if (pid == ancestorPid) { return 1; }
        string st; long ab; string aimg;
        IntPtr ah = OpenVerified(ancestorPid, ancestorBirth, ancestorImage, out st, out ab, out aimg);
        if (ah == IntPtr.Zero) {
            if (st == "gone" || st == "refused_identity") { return 0; }
            return -1;
        }
        try {
            if (!Alive(ah)) { return 0; }
            string cst; long cb; string cimg;
            IntPtr ch = OpenRaw(pid, out cst, out cb, out cimg);
            if (ch == IntPtr.Zero) {
                if (cst == "gone") { return 0; }
                return -1;
            }
            CloseHandle(ch);
            if (cb < ancestorBirth) { return 0; }
            int err;
            HarnessProcessEntry[] snap = Snapshot(out err);
            if (snap == null) { return -1; }
            Dictionary<int, int> parentOf = new Dictionary<int, int>();
            foreach (HarnessProcessEntry e in snap) { if (!parentOf.ContainsKey(e.Pid)) { parentOf[e.Pid] = e.ParentPid; } }
            int cursor = pid;
            long prevBirth = cb;
            for (int depth = 0; depth < 16; depth++) {
                if (cursor == ancestorPid) { return Alive(ah) ? 1 : 0; }
                int pp;
                if (!parentOf.TryGetValue(cursor, out pp) || pp <= 0 || pp == cursor) { return 0; }
                IntPtr ph = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pp);
                if (ph == IntPtr.Zero) {
                    int oerr = Marshal.GetLastWin32Error();
                    if (oerr == 87 && pp == ancestorPid) { cursor = pp; continue; }
                    return oerr == 87 ? 0 : -1;
                }
                long pb; int terr;
                pb = ReadBirth(ph, out terr);
                CloseHandle(ph);
                if (pb <= 0) { return terr == 87 || terr == 0 ? 0 : -1; }
                if (pb > prevBirth) { return 0; }
                prevBirth = pb;
                cursor = pp;
            }
            return 0;
        } finally {
            CloseHandle(ah);
        }
    }
}
'@ -ErrorAction Stop
        return $true
    } catch {
        return $false
    }
}

function Write-ServiceLog([string]$msg) {
    $line = ('{0} {1}' -f (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ'), $msg)
    try {
        if ((Test-Path -LiteralPath $ServiceLog) -and ((Get-Item -LiteralPath $ServiceLog).Length -gt 5MB)) {
            Move-Item -Force -LiteralPath $ServiceLog -Destination ($ServiceLog + '.1')
        }
        # Readers poll this file while the supervisor writes. Open with
        # FileShare.ReadWrite so a concurrent read cannot drop a log line
        # (Add-Content fails on a sharing violation and the old catch hid it).
        $stream = [System.IO.File]::Open($ServiceLog, [System.IO.FileMode]::Append,
            [System.IO.FileAccess]::Write, [System.IO.FileShare]::ReadWrite)
        try {
            $bytes = [System.Text.Encoding]::UTF8.GetBytes($line + "`r`n")
            $stream.Write($bytes, 0, $bytes.Length)
        } finally {
            $stream.Dispose()
        }
    } catch { }
}

function Write-TrayLog([string]$msg) {
    $line = ('{0} {1}' -f (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ'), $msg)
    try {
        if ((Test-Path -LiteralPath $TrayLog) -and ((Get-Item -LiteralPath $TrayLog).Length -gt 1MB)) {
            Move-Item -Force -LiteralPath $TrayLog -Destination ($TrayLog + '.1')
        }
        $stream = [System.IO.File]::Open($TrayLog, [System.IO.FileMode]::Append,
            [System.IO.FileAccess]::Write, [System.IO.FileShare]::ReadWrite)
        try {
            $bytes = [System.Text.Encoding]::UTF8.GetBytes($line + "`r`n")
            $stream.Write($bytes, 0, $bytes.Length)
        } finally {
            $stream.Dispose()
        }
    } catch { }
}

function Get-FreeMb {
    # RAM free/total in MB, used only for the memory bound. Never publish these
    # values in a disk-named state field; disk uses Get-FreeDiskMb.
    # Native GlobalMemoryStatusEx: no CIM/WMI query on the supervisor timer path.
    if (Initialize-HarnessNative) {
        $freeMb = 0
        $totalMb = 0
        if ([HarnessNativeStop]::MemoryMb([ref]$freeMb, [ref]$totalMb)) {
            return [pscustomobject]@{ Free = [int]$freeMb; Total = [int]$totalMb }
        }
    }
    $os = Get-CimInstance Win32_OperatingSystem
    return [pscustomobject]@{
        Free  = [int][math]::Round($os.FreePhysicalMemory / 1024)
        Total = [int][math]::Round($os.TotalVisibleMemorySize / 1024)
    }
}

function Get-FreeDiskMb([string]$Path) {
    # Real free space in MB on the drive that holds the Harness work path.
    # Returns $null when the path or drive is unavailable; never a RAM value.
    try {
        $root = [System.IO.Path]::GetPathRoot([System.IO.Path]::GetFullPath($Path))
        if (-not $root) { return $null }
        $drive = New-Object System.IO.DriveInfo -ArgumentList $root
        if (-not $drive.IsReady) { return $null }
        return [int][math]::Floor($drive.AvailableFreeSpace / 1MB)
    } catch { return $null }
}

function Get-WorkingSetMb([int]$ProcessId) {
    if ($ProcessId -le 0) { return 0 }
    if (Initialize-HarnessNative) {
        $mb = [HarnessNativeStop]::WorkingSetMb($ProcessId)
        if ($mb -ge 0) { return [int]$mb }
    }
    try { return [int][math]::Round((Get-Process -Id $ProcessId -ErrorAction Stop).WorkingSet64 / 1MB) } catch { return 0 }
}

function Get-BoundMb {
    # Bound: 35 percent of live free physical memory, never below 512 MB and never
    # above a quarter of total RAM. Recomputed every cycle. -MemoryBoundMb is a
    # deterministic test override; production leaves it at 0.
    $m = Get-FreeMb
    if ($MemoryBoundMb -gt 0) {
        return [pscustomobject]@{ Bound = $MemoryBoundMb; Free = $m.Free; Total = $m.Total }
    }
    $bound = [int][math]::Round($m.Free * 0.35)
    if ($bound -lt 512) { $bound = 512 }
    $ceiling = [int][math]::Round($m.Total * 0.25)
    if ($bound -gt $ceiling) { $bound = $ceiling }
    return [pscustomobject]@{ Bound = $bound; Free = $m.Free; Total = $m.Total }
}

function Get-ActiveRunState {
    param([int]$CurrentPid = 0, [long]$CurrentBirthTicks = 0)
    # A count is actionable only for a fresh, strictly typed marker from
    # the exact owned process birth. A missing/stale/foreign marker is not zero.
    $result = [pscustomobject]@{
        Count = -1; RunIds = @(); Fresh = $false; Exists = $false
        Status = 'absent'; Unknown = $true; Stamp = 0.0; Generation = ''
        Reason = 'missing_marker'
    }
    $path = Join-Path $SupervisorDir 'active_runs.json'
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { return $result }
    $result.Exists = $true
    $invalid = {
        param($why, $status = 'invalid')
        $result.Status = $status
        $result.Unknown = $true
        $result.Fresh = $false
        $result.Count = -1
        $result.RunIds = @()
        $result.Reason = [string]$why
        return $result
    }
    $data = $null
    try { $data = Get-Content -LiteralPath $path -Raw -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop } catch { return (& $invalid 'malformed_json') }
    if (-not $data -or $data -isnot [pscustomobject]) { return (& $invalid 'not_object') }
    $stampProp = $data.PSObject.Properties['updated_at']
    if (-not $stampProp -or $null -eq $stampProp.Value) { return (& $invalid 'missing_timestamp') }
    $rawStamp = $stampProp.Value
    if ($rawStamp -isnot [double] -and $rawStamp -isnot [int] -and $rawStamp -isnot [long] -and $rawStamp -isnot [decimal]) { return (& $invalid 'bad_timestamp') }
    $stamp = [double]$rawStamp
    if ([double]::IsNaN($stamp) -or [double]::IsInfinity($stamp) -or $stamp -le 0) { return (& $invalid 'bad_timestamp') }
    $nowEpoch = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() / 1000.0
    $result.Stamp = $stamp
    if ($stamp -gt ($nowEpoch + 0.001)) { return (& $invalid 'future_timestamp') }
    $pidProp = $data.PSObject.Properties['pid']
    if (-not $pidProp -or $null -eq $pidProp.Value) { return (& $invalid 'missing_pid') }
    if ($pidProp.Value -isnot [int] -and $pidProp.Value -isnot [long]) { return (& $invalid 'bad_pid') }
    if ($pidProp.Value -le 0 -or $pidProp.Value -gt [int]::MaxValue) { return (& $invalid 'bad_pid') }
    $markerPid = [int]$pidProp.Value
    $genProp = $data.PSObject.Properties['generation']
    if (-not $genProp -or $genProp.Value -isnot [string] -or $genProp.Value -notmatch ('^' + [string]$markerPid + '-[1-9][0-9]{15,18}$')) { return (& $invalid 'bad_generation') }
    $generation = [string]$genProp.Value
    $result.Generation = $generation
    if ($CurrentPid -le 0) { return (& $invalid 'current_identity_unavailable') }
    if ($markerPid -ne $CurrentPid) { return (& $invalid 'pid_mismatch' 'foreign_generation') }
    if ($CurrentBirthTicks -le 0) {
        $current = Get-OwnedListenerIdentity $CurrentPid
        if ($null -eq $current) { return (& $invalid 'current_identity_unavailable') }
        $CurrentBirthTicks = Normalize-BirthTicks ([long]$current.birth_ticks)
    }
    $expectedGeneration = ('{0}-{1}' -f $CurrentPid, $CurrentBirthTicks)
    if ($generation -cne $expectedGeneration) { return (& $invalid 'birth_mismatch' 'foreign_generation') }
    $birthEpoch = ($CurrentBirthTicks - 116444736000000000L) / 10000000.0
    if ($birthEpoch -le 0 -or $stamp -lt $birthEpoch) { return (& $invalid 'timestamp_before_birth') }
    $countProp = $data.PSObject.Properties['count']
    if (-not $countProp -or ($countProp.Value -isnot [int] -and $countProp.Value -isnot [long]) -or $countProp.Value -lt 0 -or $countProp.Value -gt [int]::MaxValue) { return (& $invalid 'bad_count') }
    $count = [int]$countProp.Value
    $idsProp = $data.PSObject.Properties['run_ids']
    if (-not $idsProp -or $idsProp.Value -isnot [array]) { return (& $invalid 'bad_run_ids') }
    $ids = @()
    foreach ($item in @($idsProp.Value)) {
        if ($item -isnot [string] -or -not $item -or $item.Length -gt 128 -or $item -notmatch '^[A-Za-z0-9._:-]+$') { return (& $invalid 'bad_run_id') }
        $ids += $item
    }
    if ($ids.Count -ne $count) { return (& $invalid 'count_mismatch') }
    if (@($ids | Select-Object -Unique).Count -ne $ids.Count) { return (& $invalid 'duplicate_run_id') }
    if (($nowEpoch - $stamp) -gt 30) { return (& $invalid 'heartbeat_stale' 'stale') }
    $result.Status = 'fresh'
    $result.Fresh = $true
    $result.Unknown = $false
    $result.Count = $count
    $result.RunIds = @($ids)
    $result.Reason = ''
    return $result
}

function Get-ActiveRunCount {
    param([int]$CurrentPid = 0)
    return [int](Get-ActiveRunState -CurrentPid $CurrentPid).Count
}

function Get-ActiveRunIds {
    param([int]$CurrentPid = 0)
    return @((Get-ActiveRunState -CurrentPid $CurrentPid).RunIds)
}

function Test-TcpPort {
    # Kept as a short compatibility probe for tray paint and snapshots. Health
    # decisions use the nonblocking state machine below, never this helper.
    param([int]$TargetPort, [int]$TimeoutMs = 0)
    if ($TimeoutMs -le 0) { $TimeoutMs = $ProbeTimeoutMs }
    if ($TimeoutMs -gt 60) { $TimeoutMs = 60 }
    $client = $null
    try {
        $client = New-Object Net.Sockets.TcpClient
        $task = $client.ConnectAsync('127.0.0.1', $TargetPort)
        if (-not $task.Wait($TimeoutMs)) { return $false }
        return [bool]$client.Connected
    } catch {
        return $false
    } finally {
        if ($client) {
            try { $client.Close() } catch { }
        }
    }
}

function Test-GuiPort {
    param([int]$TimeoutMs = 0)
    if ($TimeoutMs -le 0) { $TimeoutMs = $ProbeTimeoutMs }
    return (Test-TcpPort -TargetPort $Port -TimeoutMs $TimeoutMs)
}

function Get-GuiPid {
    # Native TCP table lookup: no child process spawn in the health path.
    if (Initialize-HarnessNative) {
        $nativeErr = 0
        $nativePid = [HarnessNativeStop]::ListenerPid($Port, [ref]$nativeErr)
        if ($nativeErr -eq 0) { return [int]$nativePid }
    }
    try {
        $lines = & netstat.exe -ano -p tcp 2>$null
        foreach ($line in $lines) {
            if ($line -match '^\s*TCP\s+(?:127\.0\.0\.1|0\.0\.0\.0|\[::1\]|\[::\]):' + $Port + '\s+\S+\s+LISTENING\s+(\d+)\s*$') {
                return [int]$Matches[1]
            }
        }
        return 0
    } catch { }
    $conn = Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($conn) { return [int]$conn.OwningProcess }
    return 0
}

function Test-GuiAlive {
    # #1200: one 400 ms TCP miss is not proof the GUI is down. Confirm with
    # the listener PID and a second probe so a transient miss never reports
    # running=False while 8765 is up or launches a duplicate server.
    if (Test-GuiPort -TimeoutMs 400) { return $true }
    if ((Get-GuiPid) -gt 0) { return $true }
    if (Test-GuiPort -TimeoutMs 800) { return $true }
    return $false
}

function Normalize-BirthTicks([long]$Ticks) {
    # Canonical birth is FILETIME (100ns since 1601). Older fallback code stored
    # .NET ticks (since 0001); convert that offset once so a legacy cached
    # identity still names the exact same process.
    if ($Ticks -ge 504911232000000000L) { return ($Ticks - 504911232000000000L) }
    return $Ticks
}

function Test-BirthTicksMatch([long]$ActualFileTime, [long]$StoredTicks) {
    if ($ActualFileTime -le 0 -or $StoredTicks -le 0) { return $false }
    if ($ActualFileTime -eq $StoredTicks) { return $true }
    return ($ActualFileTime -eq (Normalize-BirthTicks $StoredTicks))
}

function Test-SharedSystemHost([string]$ImagePath) {
    # A shared system host such as conhost or OpenConsole is not owned by the
    # supervisor even when its parent link points into an owned tree. Never
    # signal it; still walk through it to end the tree it hosts.
    if (-not $ImagePath) { return $false }
    $name = $ImagePath
    try { $name = [System.IO.Path]::GetFileName($ImagePath) } catch { $name = $ImagePath }
    return ($name -ieq 'conhost.exe' -or $name -ieq 'openconsole.exe')
}

function Get-CachedProcessIdentityState([int]$ProcessId, $Cached) {
    # Invalid cache or failed OS query is uncertainty, not proof of replacement.
    if ($ProcessId -le 0 -or $null -eq $Cached) { return 'query_failed' }
    try {
        $cachedPid = [int]$Cached.pid
        $cachedBirth = [long]$Cached.birth_ticks
        $cachedImage = [string]$Cached.image_path
        if ($cachedPid -le 0 -or $cachedBirth -le 0 -or -not $cachedImage) { return 'query_failed' }
        if ($cachedPid -ne $ProcessId) { return 'query_failed' }
        if (Initialize-HarnessNative) {
            $birth = 0L
            $image = ''
            $status = [HarnessNativeStop]::InspectIdentity($ProcessId, [ref]$birth, [ref]$image)
            if ($status -eq 0) { return 'gone' }
            if ($status -ne 1 -or $birth -le 0 -or -not $image) { return 'query_failed' }
            if (-not (Test-BirthTicksMatch $birth $cachedBirth)) { return 'mismatch' }
            if (-not [string]::Equals([string]$image, $cachedImage, [System.StringComparison]::OrdinalIgnoreCase)) { return 'mismatch' }
            return 'match'
        }
        $now = Get-ProcessIdentity $ProcessId
        if (-not $now -or [long]$now.birth_ticks -le 0 -or -not $now.image_path -or [int]$now.pid -ne $ProcessId) { return 'query_failed' }
        if (-not (Test-BirthTicksMatch ([long]$now.birth_ticks) $cachedBirth)) { return 'mismatch' }
        if (-not [string]::Equals([string]$now.image_path, $cachedImage, [System.StringComparison]::OrdinalIgnoreCase)) { return 'mismatch' }
        return 'match'
    } catch {
        return 'query_failed'
    }
}

function Test-CachedProcessIdentity([int]$ProcessId, $Cached) {
    return ((Get-CachedProcessIdentityState $ProcessId $Cached) -eq 'match')
}

function Test-ProcessDescendsFrom([int]$ProcessId, [int]$AncestorPid, $AncestorIdentity) {
    if ($ProcessId -le 0 -or $AncestorPid -le 0) { return $false }
    if ($ProcessId -eq $AncestorPid) { return $true }
    if ($null -eq $AncestorIdentity) { return $false }
    if (-not (Initialize-HarnessNative)) { return $false }
    $birth = Normalize-BirthTicks ([long]$AncestorIdentity.birth_ticks)
    $status = [HarnessNativeStop]::DescendsFrom($ProcessId, $AncestorPid, $birth, [string]$AncestorIdentity.image_path)
    return ($status -eq 1)
}

function Get-ProcessIdentity([int]$ProcessId) {
    # Identity of one PID: process birth FILETIME (100ns since 1601) plus image
    # path. The fallback also returns FILETIME so it can never disagree with the
    # native comparison (old .NET ticks differ by 504911232000000000).
    if ($ProcessId -le 0) { return $null }
    if (Initialize-HarnessNative) {
        $birth = 0L
        $image = ''
        $status = [HarnessNativeStop]::InspectIdentity($ProcessId, [ref]$birth, [ref]$image)
        if ($status -eq 1 -and $birth -gt 0 -and $image) {
            return [pscustomobject]@{ pid = $ProcessId; birth_ticks = [long]$birth; image_path = [string]$image }
        }
        return $null
    }
    try {
        $p = Get-Process -Id $ProcessId -ErrorAction Stop
        $path = ''
        try { $path = [string]$p.Path } catch { }
        if (-not $path) {
            try { $path = [string]$p.MainModule.FileName } catch { }
        }
        $birth = 0L
        try { $birth = [long]$p.StartTime.ToUniversalTime().ToFileTimeUtc() } catch { }
        if ($birth -gt 0 -and $path) {
            return [pscustomobject]@{ pid = $ProcessId; birth_ticks = [long]$birth; image_path = $path }
        }
    } catch { }
    return $null
}

function Stop-OwnedProcessSafe([int]$ProcessId, $Identity, [int]$TimeoutMs = 1500) {
    # Every signal goes through one native handle opened, identity-verified and
    # terminated on the same process object. A PID alone never authorises a kill.
    if (-not (Initialize-HarnessNative)) { return 'native_unavailable' }
    if ($null -eq $Identity) { return 'refused_identity' }
    $status = 'query_failed'
    $birth = 0L
    $image = ''
    $expectedBirth = Normalize-BirthTicks ([long]$Identity.birth_ticks)
    $handle = [HarnessNativeStop]::OpenVerified($ProcessId, $expectedBirth, [string]$Identity.image_path, [ref]$status, [ref]$birth, [ref]$image)
    if ($status -eq 'ok' -and $handle -ne [IntPtr]::Zero) {
        try { return [HarnessNativeStop]::Kill($handle, $TimeoutMs) } finally { [HarnessNativeStop]::Close($handle) }
    }
    return $status
}

function Test-PidOwnedBySupervisor([int]$ProcessId) {
    # Every kill/stop action is bound to a PID this supervisor launched and
    # recorded, plus its cached birth time and image path. A listener found
    # only by port, or a reused PID, is never assumed to be ours.
    if ($ProcessId -le 0) { return $false }
    if ($script:ownedLaunchPid -gt 0) {
        if ($null -eq $script:ownedLaunchIdentity) { return $false }
        if (-not (Test-CachedProcessIdentity $script:ownedLaunchPid $script:ownedLaunchIdentity)) { return $false }
    }
    if ($script:ownedGuiPid -eq $ProcessId) { return $true }
    if ($script:ownedLaunchPid -eq $ProcessId) { return $true }
    if ($script:ownedLaunchPid -gt 0 -and (Test-ProcessDescendsFrom $ProcessId $script:ownedLaunchPid $script:ownedLaunchIdentity)) { return $true }
    return $false
}

function Get-OwnedListenerIdentity([int]$ProcessId) {
    if ($ProcessId -le 0) { return $null }
    $current = Get-ProcessIdentity $ProcessId
    if (-not $current) { return $null }
    $hadCache = ($null -ne $script:ownedListenIdentity)
    if ($hadCache) {
        if (-not (Test-CachedProcessIdentity $ProcessId $script:ownedListenIdentity)) { return $null }
    }
    if (-not (Test-PidOwnedBySupervisor $ProcessId)) { return $null }
    if (-not $hadCache) { $script:ownedListenIdentity = $current }
    return $current
}

function Get-ExpectedServedCommit {
    if ($ExpectedCommit) { return $ExpectedCommit.Trim() }
    if ($script:expectedCommitCache) { return $script:expectedCommitCache }
    try {
        $git = Get-Command git -CommandType Application -ErrorAction SilentlyContinue
        if ($git -and (Test-Path -LiteralPath (Join-Path $Repo '.git'))) {
            # Match the server identity exactly: git describe --always --dirty.
            $out = & git -C $Repo describe --always --dirty 2>$null
            if ($LASTEXITCODE -eq 0 -and $out) {
                $script:expectedCommitCache = ([string]$out).Trim()
                return $script:expectedCommitCache
            }
        }
    } catch { }
    return ''
}

function Get-OwnerToken {
    try {
        $path = Join-Path $ConfigDir 'desktop_token'
        if (Test-Path -LiteralPath $path -PathType Leaf) {
            return (Get-Content -LiteralPath $path -Raw -ErrorAction Stop).Trim()
        }
    } catch { }
    return ''
}

function Get-HardRssLimit([int]$Bound) {
    # Absolute RSS ceiling with a hard safety floor. Overrides can raise the
    # ceiling but cannot drop it below 1536 MB or below the soft bound.
    $configured = if ($HardRssMb -gt 0) { $HardRssMb } else { [math]::Max($Bound * 2, 1536) }
    return [int][math]::Max([math]::Max($configured, 1536), $Bound)
}

function Get-CriticalFreeLimit {
    # Critical free-memory threshold with a hard floor of 256 MB.
    $configured = if ($CriticalFreeMb -gt 0) { $CriticalFreeMb } else { 256 }
    return [int][math]::Max($configured, 256)
}

function Write-AtomicJsonFile([string]$Path, $Value, [int]$Depth = 6) {
    $json = $null
    try { $json = $Value | ConvertTo-Json -Depth $Depth -ErrorAction Stop } catch {
        return [pscustomobject]@{ ok = $false; error = $_.Exception.Message }
    }
    $bytes = [Text.Encoding]::UTF8.GetBytes($json)
    $errorText = ''
    for ($attempt = 0; $attempt -lt 4; $attempt++) {
        $tmp = $Path + '.' + [guid]::NewGuid().ToString('N') + '.tmp'
        $stream = $null
        try {
            if ([IO.Directory]::Exists($Path)) { throw 'destination is directory' }
            $stream = New-Object IO.FileStream($tmp, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None, 4096, [IO.FileOptions]::WriteThrough)
            $stream.Write($bytes, 0, $bytes.Length)
            $stream.Flush($true)
            $stream.Dispose()
            $stream = $null
            if ([IO.File]::Exists($Path)) { [IO.File]::Replace($tmp, $Path, [NullString]::Value) }
            else { [IO.File]::Move($tmp, $Path) }
            # Test that this exact snapshot, not a moved-into-directory temp or
            # stale prior generation, is readable at the canonical filename.
            $actual = [IO.File]::ReadAllText($Path, [Text.Encoding]::UTF8)
            if (-not [string]::Equals($actual, $json, [System.StringComparison]::Ordinal)) { throw 'snapshot readback mismatch' }
            return [pscustomobject]@{ ok = $true; error = '' }
        } catch {
            $errorText = $_.Exception.Message
        } finally {
            if ($null -ne $stream) { $stream.Dispose() }
            try { [IO.File]::Delete($tmp) } catch { }
        }
        if ($attempt -lt 3) { Start-Sleep -Milliseconds 25 }
    }
    return [pscustomobject]@{ ok = $false; error = $errorText }
}

function Write-DrainAudit([string]$Event, [string]$Reason, $Hold = $null, [int]$SuccessorPid = 0, [string]$SuccessorGeneration = '', [string]$Detail = '') {
    try {
        $targetPid = 0
        $birth = 0L
        $image = ''
        $generation = ''
        $requested = ''
        $deadline = ''
        $holdReason = ''
        if ($null -ne $Hold) {
            if ($Hold.PSObject.Properties['target_pid']) { try { $targetPid = [int]$Hold.target_pid } catch { } }
            if ($Hold.PSObject.Properties['target_birth_ticks']) { try { $birth = [long]$Hold.target_birth_ticks } catch { } }
            if ($Hold.PSObject.Properties['target_image_path']) { $image = [string]$Hold.target_image_path }
            if ($Hold.PSObject.Properties['generation']) { $generation = [string]$Hold.generation }
            if ($Hold.PSObject.Properties['requested_at']) { $requested = [string]$Hold.requested_at }
            if ($Hold.PSObject.Properties['deadline_at']) { $deadline = [string]$Hold.deadline_at }
            if ($Hold.PSObject.Properties['reason']) { $holdReason = [string]$Hold.reason }
        }
        $entry = [pscustomobject]@{
            at = (Get-Date).ToUniversalTime().ToString('o')
            event = $Event
            reason = $Reason
            hold_reason = $holdReason
            target_pid = $targetPid
            target_birth_ticks = $birth
            target_image_path = $image
            generation = $generation
            requested_at = $requested
            deadline_at = $deadline
            successor_pid = $SuccessorPid
            successor_generation = $SuccessorGeneration
            detail = $Detail
        }
        $line = $entry | ConvertTo-Json -Compress -Depth 4
        [IO.File]::AppendAllText($DrainAudit, $line + "`n", (New-Object Text.UTF8Encoding($false)))
        Write-ServiceLog ('DRAINHOLD event={0} reason={1} pid={2} generation={3} successor={4} detail={5}' -f $Event, $Reason, $targetPid, $generation, $SuccessorPid, $Detail)
    } catch {
        Write-ServiceLog ('DRAINHOLD audit_write_failed event={0} reason={1} error={2}' -f $Event, $Reason, $_.Exception.Message)
    }
}

function Read-DrainHoldReading {
    # Distinguish confirmed absence from an unreadable or malformed hold.
    # Clearing a drain hold is only safe when the path is confirmed absent.
    # Get-Item classifies the path without Test-Path: Test-Path returns $false
    # for some unreadable paths, which would misread a present hold as absent.
    $path = Join-Path $SupervisorDir 'drain.json'
    $item = $null
    try {
        $item = Get-Item -LiteralPath $path -Force -ErrorAction Stop
    } catch [System.Management.Automation.ItemNotFoundException] {
        return [pscustomobject]@{ state = 'absent'; hold = $null }
    } catch {
        return [pscustomobject]@{ state = 'unknown'; hold = $null }
    }
    if ($item -is [System.IO.DirectoryInfo]) {
        # A directory at drain.json is not a request file and not an
        # unreadable hold: it must not turn startup into a drain.
        return [pscustomobject]@{ state = 'not_file'; hold = $null }
    }
    if (-not ($item -is [System.IO.FileInfo])) {
        return [pscustomobject]@{ state = 'unknown'; hold = $null }
    }
    try {
        $data = Get-Content -LiteralPath $path -Raw -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop
    } catch {
        return [pscustomobject]@{ state = 'unknown'; hold = $null }
    }
    if ($null -eq $data -or $data -isnot [pscustomobject]) {
        return [pscustomobject]@{ state = 'unknown'; hold = $null }
    }
    $target = 0
    if ($data.target_pid -isnot [int] -and $data.target_pid -isnot [long] -and
        ($data.target_pid -isnot [string] -or $data.target_pid -cnotmatch '^[0-9]+$')) {
        return [pscustomobject]@{ state = 'unknown'; hold = $null }
    }
    try { $target = [int]$data.target_pid } catch {
        return [pscustomobject]@{ state = 'unknown'; hold = $null }
    }
    if ($target -le 0) {
        return [pscustomobject]@{ state = 'unknown'; hold = $null }
    }
    return [pscustomobject]@{ state = 'valid'; hold = $data }
}

function Read-DrainHold {
    $reading = Read-DrainHoldReading
    if ($reading.state -ne 'valid') { return $null }
    return $reading.hold
}

function Get-DrainHoldIdentity($Hold) {
    if ($null -eq $Hold) { return $null }
    if (-not $Hold.PSObject.Properties['target_birth_ticks'] -or -not $Hold.PSObject.Properties['target_image_path']) { return $null }
    $birth = 0L
    try { $birth = [long]$Hold.target_birth_ticks } catch { return $null }
    $image = [string]$Hold.target_image_path
    if ($birth -le 0 -or -not $image) { return $null }
    return [pscustomobject]@{ pid = [int]$Hold.target_pid; birth_ticks = $birth; image_path = $image }
}

function Test-DrainHoldIdentityMalformed($Hold) {
    if ($null -eq $Hold) { return $false }
    $hasBirth = [bool]$Hold.PSObject.Properties['target_birth_ticks']
    $hasImage = [bool]$Hold.PSObject.Properties['target_image_path']
    $birth = 0L
    if ($hasBirth -or $hasImage) {
        if (-not $hasBirth -or -not $hasImage) { return $true }
        if ($Hold.target_birth_ticks -isnot [int] -and $Hold.target_birth_ticks -isnot [long] -and
            ($Hold.target_birth_ticks -isnot [string] -or $Hold.target_birth_ticks -cnotmatch '^[0-9]+$')) { return $true }
        try { $birth = [long]$Hold.target_birth_ticks } catch { return $true }
        if ($birth -le 0 -or $Hold.target_image_path -isnot [string] -or -not $Hold.target_image_path) { return $true }
    }
    # A generation is the same identity, not an independent conflicting proof.
    $generation = $Hold.generation
    if ($null -ne $generation -and $generation -ne '') {
        if ($generation -isnot [string] -or $generation -cnotmatch '^([0-9]+)-([0-9]+)$') { return $true }
        try {
            $genPid = [int]$Matches[1]
            $genBirth = [long]$Matches[2]
            if ($genPid -le 0 -or $genBirth -le 0 -or $genPid -ne [int]$Hold.target_pid) { return $true }
            if ($birth -gt 0 -and $genBirth -ne $birth) { return $true }
        } catch { return $true }
    }
    return $false
}

function Get-DrainHoldTargetState($Hold) {
    if ($null -eq $Hold) { return 'absent' }
    # Validate both identity forms before using even a positive mismatch.
    if (Test-DrainHoldIdentityMalformed $Hold) { return 'uncertain' }
    $identity = Get-DrainHoldIdentity $Hold
    if ($null -eq $identity) {
        # Legacy holds without an identity remain uncertain while the PID may
        # still exist; a successful query that the PID is gone resolves it.
        try {
            $targetPid = [int]$Hold.target_pid
            if ($targetPid -le 0) { return 'uncertain' }
            if (Initialize-HarnessNative) {
                $birth = 0L
                $image = ''
                $status = [HarnessNativeStop]::InspectIdentity($targetPid, [ref]$birth, [ref]$image)
                if ($status -eq 0) { return 'gone' }
            }
        } catch { }
        return 'uncertain'
    }
    return (Get-CachedProcessIdentityState ([int]$identity.pid) $identity)
}

function Set-DrainHoldRuntime($Hold) {
    if ($null -eq $Hold) { return }
    $script:draining = $true
    $script:drainPid = [int]$Hold.target_pid
    $script:drainGeneration = ''
    if ($Hold.PSObject.Properties['generation']) { $script:drainGeneration = [string]$Hold.generation }
    $script:drainReason = ''
    if ($Hold.PSObject.Properties['reason']) { $script:drainReason = [string]$Hold.reason }
    $script:drainTargetIdentity = Get-DrainHoldIdentity $Hold
    $requested = 0.0
    if ($Hold.PSObject.Properties['requested_at']) { try { $requested = [double]$Hold.requested_at } catch { $requested = 0.0 } }
    if ($requested -gt 0) {
        try {
            $dt = [DateTimeOffset]::FromUnixTimeSeconds([long][math]::Floor($requested)).LocalDateTime
            $script:boundDrainSince = $dt
            $script:lastDrainAt = $dt.ToUniversalTime().ToString('o')
        } catch {
            if ($script:boundDrainSince -eq [DateTime]::MinValue) { $script:boundDrainSince = Get-Date }
        }
    } elseif ($script:boundDrainSince -eq [DateTime]::MinValue) {
        $script:boundDrainSince = Get-Date
    }
    if ($script:drainReason) { $script:lastBoundReason = $script:drainReason }
    $script:drainLastCarryKey = ''
}

function Restore-DrainHold([string]$Source = 'startup_restore') {
    $reading = Read-DrainHoldReading
    if ($reading.state -eq 'absent' -or $reading.state -eq 'not_file') { return $false }
    if ($reading.state -ne 'valid') {
        $script:draining = $true
        if ($script:boundDrainSince -eq [DateTime]::MinValue) { $script:boundDrainSince = Get-Date }
        Write-ServiceLog ('DRAINHOLD carry reason={0} detail=hold_unreadable' -f $Source)
        return $true
    }
    $hold = $reading.hold
    Set-DrainHoldRuntime $hold
    Write-DrainAudit 'carry' $Source $hold 0 '' 'restored_hold'
    return $true
}

function Write-DrainSignal([int]$TargetPid, [string]$Reason, $TargetIdentity = $null, [string]$Generation = '') {
    try {
        if ($TargetPid -le 0) { $script:drainSignalError = 'target_pid_invalid'; return $false }
        if ($null -eq $TargetIdentity) { $TargetIdentity = $script:ownedListenIdentity }
        if ($null -eq $TargetIdentity -and $script:ownedLaunchPid -eq $TargetPid) { $TargetIdentity = $script:ownedLaunchIdentity }
        if ($null -eq $TargetIdentity -and $script:ownedGuiPid -eq $TargetPid) { $TargetIdentity = $script:ownedListenIdentity }
        if ($null -eq $TargetIdentity) {
            $script:drainSignalError = 'drain target identity unavailable'
            return $false
        }
        $targetBirth = [long]$TargetIdentity.birth_ticks
        $targetImage = [string]$TargetIdentity.image_path
        if ($targetBirth -le 0 -or -not $targetImage) {
            $script:drainSignalError = 'drain target identity invalid'
            return $false
        }
        $existing = Read-DrainHold
        if ($null -ne $existing -and [int]$existing.target_pid -eq $TargetPid) {
            $existingIdentity = Get-DrainHoldIdentity $existing
            if ($null -ne $existingIdentity -and
                [long]$existingIdentity.birth_ticks -eq $targetBirth -and
                [string]::Equals([string]$existingIdentity.image_path, $targetImage, [System.StringComparison]::OrdinalIgnoreCase)) {
                # An already durable hold for this exact target is never reset
                # or duplicated, even when called again during stop/recovery.
                $script:drainSignalError = ''
                return $true
            }
        }
        $nowEpoch = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
        $deadline = $nowEpoch + [math]::Max(5, $script:boundDrainMaxSeconds + 5)
        $path = Join-Path $SupervisorDir 'drain.json'
        $obj = [pscustomobject]@{
            schema = 2
            hold = $true
            target_pid = $TargetPid
            target_birth_ticks = $targetBirth
            target_image_path = $targetImage
            generation = [string]$Generation
            reason = $Reason
            requested_at = $nowEpoch
            deadline_at = $deadline
        }
        $written = Write-AtomicJsonFile $path $obj
        if (-not $written.ok) { $script:drainSignalError = $written.error; return $false }
        $readback = Read-DrainHold
        if ($null -eq $readback -or
            [int]$readback.target_pid -ne $TargetPid -or
            -not $readback.PSObject.Properties['target_birth_ticks'] -or
            [long]$readback.target_birth_ticks -ne $targetBirth -or
            -not $readback.PSObject.Properties['target_image_path'] -or
            [string]$readback.target_image_path -cne $targetImage -or
            -not $readback.PSObject.Properties['generation'] -or
            [string]$readback.generation -cne [string]$Generation -or
            [string]$readback.reason -cne $Reason -or
            [long]$readback.requested_at -ne [long]$nowEpoch) {
            $script:drainSignalError = 'drain readback mismatch'
            return $false
        }
        $script:drainSignalError = ''
        Write-DrainAudit 'hold' $Reason $obj 0 '' 'persisted_and_read_back'
        return $true
    } catch {
        $script:drainSignalError = $_.Exception.Message
        return $false
    }
}

function Remove-DrainSignal {
    $path = Join-Path $SupervisorDir 'drain.json'
    try {
        $item = Get-Item -LiteralPath $path -Force -ErrorAction Stop
        if (-not ($item -is [System.IO.FileInfo])) { return $false }
        Remove-Item -LiteralPath $path -Force -ErrorAction Stop
    } catch [System.Management.Automation.ItemNotFoundException] {
        # A concurrent removal may already have removed the hold. Confirm below.
    } catch {
        return $false
    }
    try {
        $null = Get-Item -LiteralPath $path -Force -ErrorAction Stop
        return $false
    } catch [System.Management.Automation.ItemNotFoundException] {
        return $true
    } catch {
        return $false
    }
}

function Complete-DrainHold([string]$Reason, [int]$SuccessorPid = 0, [string]$SuccessorGeneration = '', [switch]$RequireSuccessor) {
    $reading = Read-DrainHoldReading
    if ($reading.state -eq 'absent') {
        $script:draining = $false
        $script:drainPid = 0
        $script:drainGeneration = ''
        $script:drainReason = ''
        $script:drainTargetIdentity = $null
        $script:boundDrainSince = [DateTime]::MinValue
        $script:drainActiveCount = 0
        $script:drainActiveIds = @()
        $script:drainLastCarryKey = ''
        return $true
    }
    if ($reading.state -ne 'valid') {
        $key = 'release_hold_unreadable'
        if ($script:drainLastCarryKey -ne $key) {
            $script:drainLastCarryKey = $key
            Write-ServiceLog ('DRAINHOLD carry reason={0} detail=hold_unreadable' -f $Reason)
        }
        $script:draining = $true
        return $false
    }
    $hold = $reading.hold
    $targetState = Get-DrainHoldTargetState $hold
    if ($targetState -notin @('gone','mismatch')) {
        $key = ('target_{0}' -f $targetState)
        if ($script:drainLastCarryKey -ne $key) {
            $script:drainLastCarryKey = $key
            Write-DrainAudit 'carry' $Reason $hold 0 '' ('target_state={0}' -f $targetState)
        }
        return $false
    }
    if ($RequireSuccessor) {
        $successorOk = $false
        $successorIdentity = $null
        if ($SuccessorPid -gt 0) {
            $successorIdentity = Get-OwnedListenerIdentity $SuccessorPid
            if ($null -ne $successorIdentity) {
                $holdIdentity = Get-DrainHoldIdentity $hold
                $sameAsOld = $false
                if ($null -ne $holdIdentity -and [int]$holdIdentity.pid -eq $SuccessorPid) {
                    $sameAsOld = ((Test-BirthTicksMatch ([long]$successorIdentity.birth_ticks) ([long]$holdIdentity.birth_ticks)) -and
                        [string]::Equals([string]$successorIdentity.image_path, [string]$holdIdentity.image_path, [System.StringComparison]::OrdinalIgnoreCase))
                }
                if (-not $sameAsOld) { $successorOk = $true }
            }
        }
        if (-not $successorOk) {
            $key = ('awaiting_successor_{0}' -f $SuccessorPid)
            if ($script:drainLastCarryKey -ne $key) {
                $script:drainLastCarryKey = $key
                Write-DrainAudit 'carry' $Reason $hold $SuccessorPid $SuccessorGeneration 'successor_not_verified'
            }
            return $false
        }
    }
    $removed = Remove-DrainSignal
    if (-not $removed) {
        $key = 'release_remove_failed'
        if ($script:drainLastCarryKey -ne $key) {
            $script:drainLastCarryKey = $key
            Write-DrainAudit 'carry' $Reason $hold $SuccessorPid $SuccessorGeneration 'remove_failed'
        }
        return $false
    }
    Write-DrainAudit 'release' $Reason $hold $SuccessorPid $SuccessorGeneration ('target_state={0}' -f $targetState)
    $script:draining = $false
    $script:drainPid = 0
    $script:drainGeneration = ''
    $script:drainReason = ''
    $script:drainTargetIdentity = $null
    $script:boundDrainSince = [DateTime]::MinValue
    $script:drainActiveCount = 0
    $script:drainActiveIds = @()
    $script:drainLastCarryKey = ''
    return $true
}

function Resolve-DrainHold([bool]$Healthy, [int]$VerifiedPid = 0, [string]$SuccessorGeneration = '') {
    if (-not $script:draining) { return }
    $reading = Read-DrainHoldReading
    if ($reading.state -eq 'absent') {
        # The hold file is confirmed absent; clear stale in-memory state
        # instead of creating a lockout from an untracked flag.
        $script:draining = $false
        $script:drainPid = 0
        $script:drainGeneration = ''
        $script:drainReason = ''
        $script:drainTargetIdentity = $null
        $script:boundDrainSince = [DateTime]::MinValue
        $script:drainActiveCount = 0
        $script:drainActiveIds = @()
        $script:drainLastCarryKey = ''
        return
    }
    if ($reading.state -ne 'valid') {
        # An unreadable or malformed hold keeps admissions closed until the
        # file is confirmed absent or a valid hold resolves.
        $script:draining = $true
        $key = 'carry_hold_unreadable'
        if ($script:drainLastCarryKey -ne $key) {
            $script:drainLastCarryKey = $key
            Write-ServiceLog 'DRAINHOLD carry reason=target_unresolved detail=hold_unreadable'
        }
        return
    }
    $hold = $reading.hold
    $state = Get-DrainHoldTargetState $hold
    if ($state -notin @('gone','mismatch')) {
        $key = ('carry_target_{0}' -f $state)
        if ($script:drainLastCarryKey -ne $key) {
            $script:drainLastCarryKey = $key
            Write-DrainAudit 'carry' 'target_unresolved' $hold 0 '' ('target_state={0}' -f $state)
        }
        return
    }
    if ($script:desiredRunning) {
        if ($Healthy -and $VerifiedPid -gt 0) {
            $released = Complete-DrainHold 'successor_verified' $VerifiedPid $SuccessorGeneration -RequireSuccessor
            if ($released) {
                Write-ServiceLog ('DRAINHOLD release reason=successor_verified pid={0} successor={1}' -f [int]$hold.target_pid, $VerifiedPid)
            }
        } else {
            $key = 'carry_awaiting_successor'
            if ($script:drainLastCarryKey -ne $key) {
                $script:drainLastCarryKey = $key
                Write-DrainAudit 'carry' 'awaiting_successor_verified' $hold 0 '' 'old_target_gone'
            }
        }
    } else {
        $released = Complete-DrainHold 'old_gone_no_successor' 0 ''
        if ($released) {
            Write-ServiceLog ('DRAINHOLD release reason=old_gone_no_successor pid={0}' -f [int]$hold.target_pid)
        }
    }
}

function Write-DrainTimeoutRecord([int]$TargetPid, [int]$Count, [string[]]$RunIds, [string]$Reason) {
    try {
        $path = Join-Path $SupervisorDir 'drain_timeout.json'
        $obj = [pscustomobject]@{
            target_pid = $TargetPid
            count = $Count
            run_ids = @($RunIds)
            reason = $Reason
            durable = $true
            recorded_at = (Get-Date).ToUniversalTime().ToString('o')
        }
        $written = Write-AtomicJsonFile $path $obj 4
        $script:drainRecordError = $written.error
        return [bool]$written.ok
    } catch {
        $script:drainRecordError = $_.Exception.Message
        return $false
    }
}

function Complete-HttpProbe {
    param($Probe, [string]$ErrorText = '')
    if ($null -eq $Probe -or $Probe.Done) { return $Probe }
    $Probe.Error = $ErrorText
    try { if ($Probe.Client) { $Probe.Client.Close() } } catch { }
    try { if ($Probe.Sock) { $Probe.Sock.Close() } } catch { }
    try {
        $text = [Text.Encoding]::ASCII.GetString($Probe.Response.ToArray())
        $sep = $text.IndexOf("`r`n`r`n")
        if ($sep -ge 0) {
            $head = $text.Substring(0, $sep)
            $body = $text.Substring($sep + 4)
            $lines = $head -split "`r`n"
            if ($lines.Count -gt 0 -and $lines[0] -match '^HTTP/1\.[01]\s+(\d{3})') {
                $Probe.StatusCode = [int]$Matches[1]
            }
            for ($i = 1; $i -lt $lines.Count; $i++) {
                if ($lines[$i] -match '^([^:]+):\s*(.*)$') {
                    $Probe.Headers[$Matches[1].Trim()] = $Matches[2].Trim()
                }
            }
            $Probe.Body = $body
            if ($Probe.StatusCode -eq 200 -and -not $Probe.Error) { $Probe.Ok = $true }
        } elseif (-not $Probe.Error) {
            $Probe.Error = 'incomplete_response'
        }
    } catch { $Probe.Error = $_.Exception.Message }
    $Probe.Done = $true
    return $Probe
}

function New-HttpProbe {
    param([string]$Path = '/', [hashtable]$Headers = @{}, [int]$TimeoutMs = 1500,
          [scriptblock]$Gate = $null, $GateArg = $null)
    $p = [pscustomobject]@{
        Client = $null
        ConnectTask = $null
        Sock = $null
        Phase = 'connecting'
        Start = [System.Diagnostics.Stopwatch]::StartNew()
        TimeoutMs = [int]$TimeoutMs
        Request = $null
        Sent = 0
        Buffer = (New-Object byte[] 8192)
        Response = (New-Object System.IO.MemoryStream)
        Done = $false
        Ok = $false
        StatusCode = 0
        Headers = @{}
        Body = ''
        Error = ''
        Gate = $Gate
        GateArg = $GateArg
        Gated = $false
    }
    try {
        $client = New-Object Net.Sockets.TcpClient
        $client.NoDelay = $true
        $p.Client = $client
        $p.ConnectTask = $client.ConnectAsync('127.0.0.1', $Port)
        $lines = @("GET $Path HTTP/1.1", "Host: 127.0.0.1:$Port", 'Connection: close')
        foreach ($k in $Headers.Keys) { $lines += ("{0}: {1}" -f $k, $Headers[$k]) }
        $raw = ($lines -join "`r`n") + "`r`n`r`n"
        $p.Request = [Text.Encoding]::ASCII.GetBytes($raw)
    } catch {
        $p.Error = $_.Exception.Message
        $p.Done = $true
    }
    return $p
}

function Step-HttpProbe {
    param($Probe, [switch]$Drain)
    if ($null -eq $Probe -or $Probe.Done) { return $Probe }
    if (-not $Drain -and $Probe.Start.ElapsedMilliseconds -ge $Probe.TimeoutMs) {
        return (Complete-HttpProbe $Probe 'timeout')
    }
    try {
        if ($Probe.Phase -eq 'connecting') {
            if ($Probe.ConnectTask -and $Probe.ConnectTask.IsCompleted) {
                if ($Probe.ConnectTask.IsFaulted -or $Probe.ConnectTask.IsCanceled) {
                    return (Complete-HttpProbe $Probe 'connect_failed')
                }
                $Probe.Sock = $Probe.Client.Client
                $Probe.Sock.Blocking = $false
                $Probe.Phase = 'sending'
            }
        }
        if ($Probe.Phase -eq 'sending' -and -not $Probe.Gated) {
            # Gate runs after TCP connect and before any request byte is sent,
            # so a credential can never reach a listener whose identity is not
            # the exact cached process proved for this probe.
            if ($Probe.Gate) {
                $gateOk = $false
                try { $gateOk = [bool](& $Probe.Gate $Probe.GateArg) } catch { $gateOk = $false }
                if (-not $gateOk) {
                    return (Complete-HttpProbe $Probe 'identity_gate_failed')
                }
            }
            $Probe.Gated = $true
        }
        if ($Probe.Phase -eq 'sending') {
            while ($Probe.Sent -lt $Probe.Request.Length) {
                try {
                    $n = $Probe.Sock.Send($Probe.Request, $Probe.Sent, ($Probe.Request.Length - $Probe.Sent), [System.Net.Sockets.SocketFlags]::None)
                } catch [System.Net.Sockets.SocketException] {
                    $code = [string]$_.Exception.SocketErrorCode
                    if ($code -eq 'WouldBlock') { break }
                    return (Complete-HttpProbe $Probe ('send:' + $code))
                }
                if ($n -le 0) { break }
                $Probe.Sent += $n
            }
            if ($Probe.Sent -ge $Probe.Request.Length) { $Probe.Phase = 'reading' }
        }
        if ($Probe.Phase -eq 'reading') {
            while ($true) {
                try {
                    $n = $Probe.Sock.Receive($Probe.Buffer)
                } catch [System.Net.Sockets.SocketException] {
                    $code = [string]$_.Exception.SocketErrorCode
                    if ($code -eq 'WouldBlock') { break }
                    return (Complete-HttpProbe $Probe ('recv:' + $code))
                }
                if ($n -le 0) { return (Complete-HttpProbe $Probe '') }
                $Probe.Response.Write($Probe.Buffer, 0, $n)
                if ($Probe.Response.Length -gt 262144) { return (Complete-HttpProbe $Probe 'response_too_large') }
                $bytes = $Probe.Response.ToArray()
                $text = [Text.Encoding]::ASCII.GetString($bytes)
                $sep = $text.IndexOf("`r`n`r`n")
                if ($sep -ge 0) {
                    $head = $text.Substring(0, $sep)
                    $len = -1
                    foreach ($line in ($head -split "`r`n")) {
                        if ($line -match '^(?i)Content-Length:\s*(\d+)') { $len = [int]$Matches[1] }
                    }
                    if ($len -ge 0) {
                        $bodyLen = $bytes.Length - ($sep + 4)
                        if ($bodyLen -ge $len) { return (Complete-HttpProbe $Probe '') }
                    }
                }
            }
        }
    } catch {
        return (Complete-HttpProbe $Probe $_.Exception.Message)
    }
    return $Probe
}

function Test-VerifyBoundIdentity($Verify) {
    if ($null -eq $Verify -or $null -eq $Verify.Bound) { return $false }
    $bound = $Verify.Bound
    $listener = Get-GuiPid
    if ($listener -le 0 -or $listener -ne [int]$bound.pid) { return $false }
    $current = Get-OwnedListenerIdentity $listener
    if (-not $current) { return $false }
    if ([long]$current.birth_ticks -ne [long]$bound.birth_ticks) { return $false }
    if (-not [string]::Equals([string]$current.image_path, [string]$bound.image_path, [System.StringComparison]::OrdinalIgnoreCase)) { return $false }
    return $true
}

function New-VerifyProbe {
    param([int]$TimeoutMs = 0)
    if ($TimeoutMs -le 0) { $TimeoutMs = $ProbeTimeoutMs }
    # Resolve the expected identity before starting the request deadline so git
    # startup time can never turn a healthy page into a probe timeout.
    $expectedCommit = Get-ExpectedServedCommit
    $started = [System.Diagnostics.Stopwatch]::StartNew()
    return [pscustomobject]@{
        Stage = 'identity'
        Started = $started
        TimeoutMs = [int]$TimeoutMs
        Http = $null
        Bound = $null
        ExpectedCommit = $expectedCommit
        ExpectedVersion = $ExpectedVersion
        Result = [pscustomobject]@{
            done = $false
            healthy = $false
            pid = 0
            commit = ''
            version = ''
            reason = ''
            stage = ''
            time = (Get-Date).ToUniversalTime().ToString('o')
        }
    }
}

function Fail-VerifyProbe {
    param($Verify, [string]$Reason)
    if ($null -eq $Verify) { return }
    $Verify.Result.done = $true
    $Verify.Result.healthy = $false
    $Verify.Result.reason = $Reason
    $Verify.Result.stage = [string]$Verify.Stage
    $Verify.Result.time = (Get-Date).ToUniversalTime().ToString('o')
    try { if ($Verify.Http -and $Verify.Http.Sock) { $Verify.Http.Sock.Close() } } catch { }
    $listener = Get-GuiPid
    if ($listener -gt 0) { $Verify.Result.pid = $listener }
    $script:guiVerified = $false
}

function Step-VerifyProbe {
    param($Verify)
    if ($null -eq $Verify) { return $null }
    if ($Verify.Result.done) { return $Verify.Result }
    $remaining = [int]($Verify.TimeoutMs - $Verify.Started.ElapsedMilliseconds)
    if ($remaining -le 0) {
        # One short bounded grace to drain a response that already arrived while
        # the supervisor thread was delayed (for example by OS load). A delayed
        # timer tick must not turn an answered probe into a false timeout.
        if ($Verify.Http -and -not $Verify.Http.Done) {
            $grace = [System.Diagnostics.Stopwatch]::StartNew()
            while (-not $Verify.Http.Done -and $grace.ElapsedMilliseconds -lt 400) {
                Step-HttpProbe $Verify.Http -Drain | Out-Null
                if (-not $Verify.Http.Done) { Start-Sleep -Milliseconds 5 }
            }
            if (-not $Verify.Http.Done) {
                Fail-VerifyProbe $Verify 'timeout'
                return $Verify.Result
            }
        } else {
            Fail-VerifyProbe $Verify 'timeout'
            return $Verify.Result
        }
        $remaining = 0
    }
    if ($Verify.Stage -eq 'identity') {
        # Prove the listener is our cached process before any HTTP request.
        $listener = Get-GuiPid
        if ($listener -le 0) {
            Fail-VerifyProbe $Verify 'listener_missing'
            return $Verify.Result
        }
        $ident = Get-OwnedListenerIdentity $listener
        if (-not $ident) {
            Fail-VerifyProbe $Verify ('not_owned:' + $listener)
            return $Verify.Result
        }
        $Verify.Bound = $ident
        $gate = { param($v) Test-VerifyBoundIdentity $v }
        $Verify.Stage = 'page'
        $Verify.Http = New-HttpProbe -Path '/' -TimeoutMs $remaining -Gate $gate -GateArg $Verify
        return $Verify.Result
    }
    if ($Verify.Stage -eq 'page') {
        Step-HttpProbe $Verify.Http | Out-Null
        if (-not $Verify.Http.Done) { return $Verify.Result }
        if (-not $Verify.Http.Ok) {
            Fail-VerifyProbe $Verify ('page_status_' + $Verify.Http.StatusCode + '_' + $Verify.Http.Error)
            return $Verify.Result
        }
        $hc = [string]$Verify.Http.Headers['X-Harness-Commit']
        $hv = [string]$Verify.Http.Headers['X-Harness-Version']
        if ($Verify.ExpectedCommit -and $hc -ne $Verify.ExpectedCommit) {
            Fail-VerifyProbe $Verify ('commit_mismatch:' + $hc)
            return $Verify.Result
        }
        if ($Verify.ExpectedVersion -and $hv -ne $Verify.ExpectedVersion) {
            Fail-VerifyProbe $Verify ('version_mismatch:' + $hv)
            return $Verify.Result
        }
        if (-not (Test-VerifyBoundIdentity $Verify)) {
            Fail-VerifyProbe $Verify 'identity_changed_before_status'
            return $Verify.Result
        }
        $token = Get-OwnerToken
        $headers = @{ 'Accept' = 'application/json' }
        if ($token) { $headers['X-Harness-Auth'] = $token }
        $gate = { param($v) Test-VerifyBoundIdentity $v }
        $Verify.Stage = 'status'
        $Verify.Http = New-HttpProbe -Path '/api/status' -Headers $headers -TimeoutMs ([math]::Max(100, $remaining)) -Gate $gate -GateArg $Verify
        return $Verify.Result
    }
    if ($Verify.Stage -eq 'status') {
        Step-HttpProbe $Verify.Http | Out-Null
        if (-not $Verify.Http.Done) { return $Verify.Result }
        if (-not $Verify.Http.Ok) {
            Fail-VerifyProbe $Verify ('api_status_' + $Verify.Http.StatusCode + '_' + $Verify.Http.Error)
            return $Verify.Result
        }
        if (-not (Test-VerifyBoundIdentity $Verify)) {
            Fail-VerifyProbe $Verify 'identity_changed_after_status'
            return $Verify.Result
        }
        try { $payload = $Verify.Http.Body | ConvertFrom-Json } catch {
            Fail-VerifyProbe $Verify 'api_json_invalid'
            return $Verify.Result
        }
        if (-not $payload -or [string]$payload.status -ne 'ok') {
            Fail-VerifyProbe $Verify 'api_status_not_ok'
            return $Verify.Result
        }
        if ($Verify.ExpectedCommit -and [string]$payload.commit -ne $Verify.ExpectedCommit) {
            Fail-VerifyProbe $Verify ('api_commit_mismatch:' + [string]$payload.commit)
            return $Verify.Result
        }
        if ($Verify.ExpectedVersion -and [string]$payload.version -ne $Verify.ExpectedVersion) {
            Fail-VerifyProbe $Verify ('api_version_mismatch:' + [string]$payload.version)
            return $Verify.Result
        }
        $listener = Get-GuiPid
        if ($listener -le 0) {
            Fail-VerifyProbe $Verify 'listener_missing'
            return $Verify.Result
        }
        if ($listener -ne [int]$Verify.Bound.pid -or -not (Test-VerifyBoundIdentity $Verify)) {
            Fail-VerifyProbe $Verify ('not_owned:' + $listener)
            return $Verify.Result
        }
        $script:ownedGuiPid = $listener
        $Verify.Result.done = $true
        $Verify.Result.healthy = $true
        $Verify.Result.pid = $listener
        $Verify.Result.commit = [string]$payload.commit
        $Verify.Result.version = [string]$payload.version
        $Verify.Result.reason = 'verified'
        $Verify.Result.stage = 'done'
        $Verify.Result.time = (Get-Date).ToUniversalTime().ToString('o')
        $script:guiVerified = $true
        $script:verifiedCommit = [string]$payload.commit
        $script:verifiedVersion = [string]$payload.version
        $script:lastCommit = [string]$payload.commit
        return $Verify.Result
    }
    return $Verify.Result
}

function Read-State {
    # Supervisor writes state.json every few seconds. Retry a partial read
    # instead of flipping the MCP dot red on a transient parse.
    for ($i = 0; $i -lt 3; $i++) {
        try {
            if (Test-Path -LiteralPath $State) {
                $raw = Get-Content -LiteralPath $State -Raw -ErrorAction Stop
                if ($raw) { return ($raw | ConvertFrom-Json) }
            }
        } catch { }
        Start-Sleep -Milliseconds 40
    }
    return $null
}

function Get-OpenTarget {
    # Return the .url shortcut PATH, never its file text (the old implementation
    # passed the INI text to Start-Process, which silently failed).
    if (-not (Test-Path -LiteralPath $OpenUrl -PathType Leaf)) {
        throw "recovery shortcut not found: $OpenUrl"
    }
    $item = Get-Item -LiteralPath $OpenUrl -ErrorAction Stop
    if (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
        throw "refusing symlinked recovery shortcut: $OpenUrl"
    }
    $url = $null
    foreach ($line in (Get-Content -LiteralPath $OpenUrl -ErrorAction Stop)) {
        if ($line -match '^\s*URL\s*=\s*(.+?)\s*$') {
            $url = $Matches[1]
            break
        }
    }
    if (-not $url) { throw "recovery shortcut has no URL line: $OpenUrl" }
    if ($url -notmatch '^https?://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?(?:/|$)') {
        throw "recovery shortcut URL is not loopback http: $OpenUrl"
    }
    return $OpenUrl
}

function Invoke-HiddenScript([string]$scriptPath, [int]$timeoutMs = 20000, [string]$ExtraArgs = '') {
    $watch = [System.Diagnostics.Stopwatch]::StartNew()
    $result = [pscustomobject]@{
        ok = $false
        exit_code = -1
        elapsed_ms = 0
        timed_out = $false
        error = ''
    }
    try {
        if (-not (Test-Path -LiteralPath $scriptPath -PathType Leaf)) {
            $result.error = "script not found: $scriptPath"
            return $result
        }
        $psi = New-Object System.Diagnostics.ProcessStartInfo
        $psi.FileName = 'powershell.exe'
        $psi.Arguments = ('-NoProfile -ExecutionPolicy Bypass -File "{0}" {1}' -f $scriptPath, $ExtraArgs)
        $psi.UseShellExecute = $false
        $psi.CreateNoWindow = $true
        $process = New-Object System.Diagnostics.Process
        $process.StartInfo = $psi
        if (-not $process.Start()) {
            $result.error = 'process did not start'
            return $result
        }
        if (-not $process.WaitForExit($timeoutMs)) {
            $result.timed_out = $true
            $result.error = "timed out after ${timeoutMs}ms"
            try { $process.Kill() } catch { }
        } else {
            $result.exit_code = $process.ExitCode
            $result.ok = ($process.ExitCode -eq 0)
        }
    } catch {
        $result.error = $_.Exception.Message
    } finally {
        $watch.Stop()
        $result.elapsed_ms = [int]$watch.ElapsedMilliseconds
    }
    return $result
}

function Invoke-OpenGui {
    # Open Harness GUI: one handler for the tray item and the web control
    # request. It opens the recovery .url shortcut itself, never its INI text.
    param([string]$Reason = 'menu')
    $target = Get-OpenTarget
    if ($OpenScript) {
        $argLine = '"{0}"' -f $target
        $result = Invoke-HiddenScript -scriptPath $OpenScript -timeoutMs 10000 -ExtraArgs $argLine
        if (-not $result.ok) { throw ('open helper failed: ' + $result.error) }
    } else {
        Start-Process -FilePath $target
    }
    Write-TrayLog ('OPEN gui shortcut=' + (Split-Path $target -Leaf) + ' reason=' + $Reason)
}

function Get-Snapshot {
    param([int]$TimeoutMs = 0)
    if ($TimeoutMs -le 0) { $TimeoutMs = $ProbeTimeoutMs }
    $state = Read-State
    $gui = Test-GuiPort -TimeoutMs $TimeoutMs
    $stateFresh = $false
    if ($state -and $state.updated_at) {
        try {
            $stamp = [DateTime]::Parse(
                [string]$state.updated_at,
                [System.Globalization.CultureInfo]::InvariantCulture,
                [System.Globalization.DateTimeStyles]::RoundtripKind
            ).ToUniversalTime()
            $age = ((Get-Date).ToUniversalTime() - $stamp).TotalSeconds
            if ($age -ge -30 -and $age -le $StateMaxAgeSeconds) { $stateFresh = $true }
        } catch { }
    }
    # A stopped (or stale) service must not show last cycle's green MCP dot.
    $mcp = [bool]($gui -and $stateFresh -and $state -and ($state.mcp_ok -eq $true))
    $tools = 0
    if ($mcp -and $null -ne $state.mcp_tools) { $tools = [int]$state.mcp_tools }
    # Parity with the web snapshot (#1195 defects 3 and 6): CLI checks the repo
    # venv exe or the PATH, and Supervisor uses the same state freshness rule.
    $cli = (Test-Path -LiteralPath $HarnessExe -PathType Leaf) -or
        [bool](Get-Command 'harness' -CommandType Application -ErrorAction SilentlyContinue)
    $supervisor = [bool]$stateFresh
    $commit = ''
    if ($gui -and $state -and $state.served_commit) { $commit = [string]$state.served_commit }
    return [pscustomobject]@{
        running = [bool]$gui
        gui = [bool]$gui
        mcp = $mcp
        tools = $tools
        cli = [bool]$cli
        supervisor = $supervisor
        commit = $commit
        state_fresh = $stateFresh
    }
}

if ($ActiveRunStateProbe) {
    $probeState = Get-ActiveRunState -CurrentPid $ProbeCurrentPid -CurrentBirthTicks $ProbeCurrentBirthTicks
    ($probeState | ConvertTo-Json -Depth 5 -Compress)
    exit 0
}

if ($SnapshotJson) {
    (Get-Snapshot | ConvertTo-Json -Compress)
    exit 0
}

if ($OpenTargetPath) {
    try {
        $target = Get-OpenTarget
        Write-Output $target
        exit 0
    } catch {
        [Console]::Error.WriteLine($_.Exception.Message)
        exit 1
    }
}

if ($StopAction) {
    $result = Invoke-HiddenScript -scriptPath $StopScript -timeoutMs 20000
    ($result | ConvertTo-Json -Compress)
    if ($result.ok) { exit 0 } else { exit 1 }
}

if ($EmergencyStop) {
    # Exact teardown: every signal is bound to a native process handle opened
    # at the start and verified against the recorded birth time plus image path.
    # No substring search, no CIM, no PID-only kill; a query error or identity
    # mismatch fails closed and signals nothing. After stop, report port probes.
    $result = [pscustomobject]@{
        ok = $false
        supervisor = 'not_checked'
        gui = 'not_checked'
        launch = 'not_checked'
        refused = @()
        query_failed = @()
        targets = @()
        shared_hosts = @()
        not_owned = @()
        port_checks = @()
        ports_free = $false
        error = ''
    }
    $openHandles = New-Object System.Collections.ArrayList
    $checks = @{}
    $refused = New-Object System.Collections.ArrayList
    $queryFailed = New-Object System.Collections.ArrayList
    $targets = New-Object System.Collections.ArrayList
    $sharedHosts = New-Object System.Collections.ArrayList
    $notOwned = New-Object System.Collections.ArrayList
    $nodes = New-Object System.Collections.ArrayList
    try {
        if (-not (Initialize-HarnessNative)) { throw 'native_process_query_unavailable' }
        if (-not (Test-Path -LiteralPath $State -PathType Leaf)) { throw 'ownership_marker_missing' }
        $stateObj = $null
        try { $stateObj = Get-Content -LiteralPath $State -Raw -ErrorAction Stop | ConvertFrom-Json } catch { throw 'ownership_marker_unreadable' }
        if (-not $stateObj) { throw 'ownership_marker_invalid' }
        $specs = @(
            @{ label = 'supervisor'; pidKey = 'supervisor_pid'; birthKey = 'supervisor_birth_ticks'; imageKey = 'supervisor_image_path' },
            @{ label = 'gui'; pidKey = 'owned_listen_pid'; birthKey = 'owned_listen_birth_ticks'; imageKey = 'owned_listen_image_path' },
            @{ label = 'launch'; pidKey = 'owned_launch_pid'; birthKey = 'owned_launch_birth_ticks'; imageKey = 'owned_launch_image_path' }
        )
        $roots = New-Object System.Collections.ArrayList
        foreach ($spec in $specs) {
            $pidProp = $stateObj.PSObject.Properties[$spec.pidKey]
            $mPid = 0
            if ($pidProp -and $pidProp.Value) { try { $mPid = [int]$pidProp.Value } catch { $mPid = 0 } }
            if ($mPid -le 0) { $checks[$spec.label] = 'not_recorded'; continue }
            if ($mPid -eq $PID) { $checks[$spec.label] = 'self'; continue }
            $birth = 0L
            $birthProp = $stateObj.PSObject.Properties[$spec.birthKey]
            if ($birthProp -and $birthProp.Value) { try { $birth = Normalize-BirthTicks ([long]$birthProp.Value) } catch { $birth = 0L } }
            $imageProp = $stateObj.PSObject.Properties[$spec.imageKey]
            $image = if ($imageProp) { [string]$imageProp.Value } else { '' }
            $status = 'query_failed'
            $actualBirth = 0L
            $actualImage = ''
            $handle = [HarnessNativeStop]::OpenVerified($mPid, $birth, $image, [ref]$status, [ref]$actualBirth, [ref]$actualImage)
            if ($status -eq 'ok' -and $handle -ne [IntPtr]::Zero) {
                [void]$openHandles.Add($handle)
                [void]$roots.Add([pscustomobject]@{ label=$spec.label; pid=$mPid; handle=$handle; birth=$birth; image=$image; kind='root'; kill_status='not_signalled' })
                [void]$nodes.Add([pscustomobject]@{ pid=$mPid; handle=$handle; birth=[long]$birth; image=$image; kind='root'; floor_birth=[long]$birth })
                $checks[$spec.label] = 'verified'
            } elseif ($status -eq 'gone') {
                $checks[$spec.label] = 'gone'
            } elseif ($status -eq 'refused_identity') {
                $checks[$spec.label] = 'refused_identity'
                [void]$refused.Add([pscustomobject]@{
                    label=$spec.label; pid=$mPid; signalled=$false; reason='identity_mismatch'
                    expected_birth_ticks=$birth; expected_image=$image
                    actual_birth_ticks=$actualBirth; actual_image=$actualImage
                })
            } else {
                $checks[$spec.label] = $status
                [void]$queryFailed.Add([pscustomobject]@{ label=$spec.label; pid=$mPid; reason=$status; signalled=$false })
            }
        }
        if ($refused.Count -eq 0 -and $queryFailed.Count -eq 0) {
            $snapErr = 0
            $snap = [HarnessNativeStop]::Snapshot([ref]$snapErr)
            if ($null -eq $snap -or $snapErr -ne 0) { throw ('process_snapshot_failed:' + $snapErr) }
            $childMap = @{}
            foreach ($entry in $snap) {
                $pp = [int]$entry.ParentPid
                if (-not $childMap.ContainsKey($pp)) { $childMap[$pp] = New-Object System.Collections.ArrayList }
                [void]$childMap[$pp].Add([int]$entry.Pid)
            }
            $seen = @{}
            $queue = New-Object System.Collections.Generic.Queue[int]
            foreach ($root in $roots) {
                $rp = [int]$root.pid
                $seen[$rp] = $true
                [void]$targets.Add([pscustomobject]@{ label=$root.label; pid=$rp; handle=$root.handle; birth=[long]$root.birth; image=[string]$root.image; kind='root'; kill_status='not_signalled' })
                $queue.Enqueue($rp)
            }
            while ($queue.Count -gt 0) {
                $parentPid = $queue.Dequeue()
                if (-not $childMap.ContainsKey($parentPid)) { continue }
                $parentNode = $null
                foreach ($t in $nodes) { if ([int]$t.pid -eq [int]$parentPid) { $parentNode = $t; break } }
                if ($null -eq $parentNode) { continue }
                # Same-generation rule: descend only while the held parent handle
                # is still the live original process. A dead parent PID could be
                # reused, so its listed children cannot be claimed.
                if (-not [HarnessNativeStop]::Alive([IntPtr]$parentNode.handle)) { continue }
                foreach ($kid in $childMap[$parentPid]) {
                    $kidPid = [int]$kid
                    if ($kidPid -le 0 -or $kidPid -eq $PID -or $seen.ContainsKey($kidPid)) { continue }
                    $seen[$kidPid] = $true
                    $kStatus = 'query_failed'
                    $kBirth = 0L
                    $kImage = ''
                    $kHandle = [HarnessNativeStop]::OpenFresh($kidPid, [ref]$kStatus, [ref]$kBirth, [ref]$kImage)
                    if ($kStatus -eq 'ok' -and $kHandle -ne [IntPtr]::Zero) {
                        $childBirth = [long]$kBirth
                        $childImage = [string]$kImage
                        if (Test-SharedSystemHost $childImage) {
                            # Shared system host: not owned, never signalled, but
                            # its children are still walked as part of the tree.
                            # Confirm the live parent edge from a fresh snapshot
                            # while both held handles still name the originals.
                            $freshErr = 0
                            $freshSnap = [HarnessNativeStop]::Snapshot([ref]$freshErr)
                            $edgeConfirmed = $false
                            if ($freshErr -eq 0 -and
                                [HarnessNativeStop]::Alive([IntPtr]$parentNode.handle) -and
                                [HarnessNativeStop]::Alive($kHandle)) {
                                $edgeMatches = @($freshSnap | Where-Object { [int]$_.Pid -eq $kidPid })
                                if ($edgeMatches.Count -eq 1 -and [int]$edgeMatches[0].ParentPid -eq $parentPid) {
                                    $edgeConfirmed = $true
                                }
                            }
                            if ($edgeConfirmed) {
                                # A shared host is not owned, so it is never
                                # signalled and its children are not owned merely
                                # through that host or a birth timestamp. Record
                                # the omitted children as not owned instead of
                                # admitting them as targets.
                                [HarnessNativeStop]::Close($kHandle)
                                [void]$sharedHosts.Add([pscustomobject]@{ pid=$kidPid; image_path=$childImage; reason='shared_system_host'; signalled=$false })
                                if ($childMap.ContainsKey($kidPid)) {
                                    foreach ($sharedKid in $childMap[$kidPid]) {
                                        $sharedKidPid = [int]$sharedKid
                                        if ($sharedKidPid -le 0 -or $sharedKidPid -eq $PID) { continue }
                                        [void]$notOwned.Add([pscustomobject]@{ label='descendant'; pid=$sharedKidPid; signalled=$false; reason='shared_intermediary_child_unverified'; parent_pid=$kidPid; parent_kind='shared_host'; parent_image=$childImage; parent_birth_ticks=[long]$childBirth; parent_floor_birth=[long]$parentNode.floor_birth; actual_birth_ticks=0L; actual_image=''; effective_birth_ticks=0L; effective_image='' })
                                    }
                                }
                            } else {
                                [HarnessNativeStop]::Close($kHandle)
                                [void]$refused.Add([pscustomobject]@{ label='descendant'; pid=$kidPid; signalled=$false; reason='parent_edge_not_confirmed'; parent_pid=$parentPid; parent_kind=[string]$parentNode.kind; parent_image=[string]$parentNode.image; parent_birth_ticks=[long]$parentNode.birth; parent_floor_birth=[long]$parentNode.floor_birth; actual_birth_ticks=[long]$kBirth; actual_image=[string]$kImage; effective_birth_ticks=$childBirth; effective_image=$childImage })
                            }
                        } elseif ($childBirth -lt [long]$parentNode.floor_birth) {
                            [HarnessNativeStop]::Close($kHandle)
                            # A non-shared process whose creation predates this live parent cannot be its child: its recorded ParentPid is a recycled PID. It stays not_owned and is never signalled or descended through, but the omission is unresolved rather than a successful stop.
                            $reusedRecord = [pscustomobject]@{ label='descendant'; pid=$kidPid; signalled=$false; reason='parent_pid_reused'; parent_pid=$parentPid; parent_kind=[string]$parentNode.kind; parent_image=[string]$parentNode.image; parent_birth_ticks=[long]$parentNode.birth; parent_floor_birth=[long]$parentNode.floor_birth; actual_birth_ticks=[long]$kBirth; actual_image=[string]$kImage; effective_birth_ticks=$childBirth; effective_image=$childImage }
                            [void]$notOwned.Add($reusedRecord)
                            [void]$refused.Add([pscustomobject]@{ label='descendant'; pid=$kidPid; signalled=$false; reason='parent_pid_reused_unresolved'; parent_pid=$parentPid; parent_kind=[string]$parentNode.kind; parent_image=[string]$parentNode.image; parent_birth_ticks=[long]$parentNode.birth; parent_floor_birth=[long]$parentNode.floor_birth; actual_birth_ticks=[long]$kBirth; actual_image=[string]$kImage; effective_birth_ticks=$childBirth; effective_image=$childImage })
                        } else {
                            # Owned descendant candidate: confirm the live parent edge
                            # from a fresh snapshot while both held handles still
                            # name the originals, so a recycled snapshot PID is refused.
                            $freshErr = 0
                            $freshSnap = [HarnessNativeStop]::Snapshot([ref]$freshErr)
                            $edgeConfirmed = $false
                            if ($freshErr -eq 0 -and
                                [HarnessNativeStop]::Alive([IntPtr]$parentNode.handle) -and
                                [HarnessNativeStop]::Alive($kHandle)) {
                                $edgeMatches = @($freshSnap | Where-Object { [int]$_.Pid -eq $kidPid })
                                if ($edgeMatches.Count -eq 1 -and [int]$edgeMatches[0].ParentPid -eq $parentPid) {
                                    $edgeConfirmed = $true
                                }
                            }
                            if ($edgeConfirmed) {
                                [void]$openHandles.Add($kHandle)
                                [void]$targets.Add([pscustomobject]@{ label='descendant'; pid=$kidPid; handle=$kHandle; birth=$childBirth; image=$childImage; kind='descendant'; kill_status='not_signalled' })
                                [void]$nodes.Add([pscustomobject]@{ pid=$kidPid; handle=$kHandle; birth=$childBirth; image=$childImage; kind='descendant'; floor_birth=$childBirth })
                                $queue.Enqueue($kidPid)
                            } else {
                                [HarnessNativeStop]::Close($kHandle)
                                [void]$refused.Add([pscustomobject]@{ label='descendant'; pid=$kidPid; signalled=$false; reason='parent_edge_not_confirmed'; parent_pid=$parentPid; parent_kind=[string]$parentNode.kind; parent_image=[string]$parentNode.image; parent_birth_ticks=[long]$parentNode.birth; parent_floor_birth=[long]$parentNode.floor_birth; actual_birth_ticks=[long]$kBirth; actual_image=[string]$kImage; effective_birth_ticks=$childBirth; effective_image=$childImage })
                            }
                        }
                    } elseif ($kStatus -eq 'gone') {
                        continue
                    } else {
                        [void]$queryFailed.Add([pscustomobject]@{ label='descendant'; pid=$kidPid; reason=$kStatus; signalled=$false })
                    }
                }
            }
            if ($refused.Count -eq 0 -and $queryFailed.Count -eq 0) {
                foreach ($target in $targets) {
                    if ($target.kind -eq 'descendant') {
                        $killStatus = [HarnessNativeStop]::Kill($target.handle, 3000)
                        $target | Add-Member -NotePropertyName kill_status -NotePropertyValue $killStatus -Force
                    }
                }
                foreach ($target in $targets) {
                    if ($target.kind -eq 'root') {
                        $killStatus = [HarnessNativeStop]::Kill($target.handle, 3000)
                        $target | Add-Member -NotePropertyName kill_status -NotePropertyValue $killStatus -Force
                    }
                }
                foreach ($target in $targets) {
                    $killStatus = [string]$target.kill_status
                    if ($killStatus -eq 'terminated' -or $killStatus -eq 'gone') {
                        if ($target.kind -eq 'root') { $checks[[string]$target.label] = $killStatus }
                    } else {
                        [void]$queryFailed.Add([pscustomobject]@{ label=$target.label; pid=$target.pid; reason=$killStatus; signalled=$true })
                    }
                }
            }
        }
        $portsToCheck = @($Port)
        if ($ControlPort -gt 0 -and $ControlPort -ne $Port) { $portsToCheck += $ControlPort }
        $portChecks = New-Object System.Collections.ArrayList
        $allFree = $true
        foreach ($cp in $portsToCheck) {
            $up = $true
            try { $up = Test-TcpPort -TargetPort ([int]$cp) -TimeoutMs 300 } catch { $up = $true }
            $isFree = -not $up
            if (-not $isFree) { $allFree = $false }
            [void]$portChecks.Add([pscustomobject]@{ port=[int]$cp; free=$isFree; checked_by='tcp_connect' })
        }
        $result.port_checks = @($portChecks)
        $result.ports_free = $allFree
    } catch {
        $result.error = [string]$_.Exception.Message
    } finally {
        foreach ($h in $openHandles) { try { [HarnessNativeStop]::Close([IntPtr]$h) } catch { } }
    }
    $result.supervisor = if ($checks.ContainsKey('supervisor')) { [string]$checks['supervisor'] } else { 'not_checked' }
    $result.gui = if ($checks.ContainsKey('gui')) { [string]$checks['gui'] } else { 'not_checked' }
    $result.launch = if ($checks.ContainsKey('launch')) { [string]$checks['launch'] } else { 'not_checked' }
    $result.refused = @($refused)
    $result.query_failed = @($queryFailed)
    $result.shared_hosts = @($sharedHosts)
    $result.not_owned = @($notOwned)
    $result.targets = @($targets | ForEach-Object { [pscustomobject]@{ label=[string]$_.label; pid=[int]$_.pid; kind=[string]$_.kind; birth_ticks=[long]$_.birth; image_path=[string]$_.image; kill_status=[string]$_.kill_status } })
    if (-not $result.error) {
        if ($refused.Count -gt 0) { $result.error = 'refused_identity' }
        elseif ($queryFailed.Count -gt 0) { $result.error = ('teardown_failed:' + [string]$queryFailed[0].reason) }
        else {
            foreach ($role in @('supervisor', 'gui', 'launch')) {
                $st = [string]$result.$role
                if ($st -ne 'gone' -and $st -ne 'terminated') {
                    $result.error = ('role_not_gone:' + $role + ':' + $st)
                    break
                }
            }
            if (-not $result.error -and -not $result.ports_free) { $result.error = 'ports_not_free' }
        }
    }
    $result.ok = (-not $result.error)
    ($result | ConvertTo-Json -Depth 6 -Compress)
    if ($result.ok) { exit 0 } else { exit 1 }
}

# --- Unified supervisor and tray runtime ---------------------------------

$created = $false
$mutex = New-Object System.Threading.Mutex($true, ('Local\HarnessGuiSupervisor_{0}' -f $Port), [ref]$created)
if (-not $created) { exit 0 }

$script:desiredRunning = $true
$script:serverProcess = $null
$script:pendingStartAt = $null
$script:pendingStartReason = ''
$script:launchPid = 0
$script:lastAutoStartAttempt = [DateTime]::MinValue
$script:cycle = 0
$script:lastSupervisorCycle = [DateTime]::MinValue
$script:lastStateSave = [DateTime]::MinValue
$script:lastStateAttempt = [DateTime]::MinValue
$script:starts = 0
$script:boundBreaches = 0
$script:lastCommit = ''
$script:codeFirstSeen = ''
$script:codeChangedAt = ''
$script:mcpOk = $null
$script:mcpTools = $null
$script:mcpAt = ''
$script:lastMcpProbeAt = [DateTime]::MinValue
$script:boundDrainSince = [DateTime]::MinValue
$script:boundDrainMaxSeconds = 120
if ($DrainTimeoutSeconds -gt 0) { $script:boundDrainMaxSeconds = $DrainTimeoutSeconds }
$script:overruns = 0
$script:lastOverrunAt = ''
$script:lastOverrunWsMb = 0
$script:lastOverrunBoundMb = 0
$script:lastBoundAction = ''
$script:overrunStreak = 0
$script:lastBoundReason = ''
$script:hardRssLimitMb = 0
$script:criticalFreeLimitMb = 0
$script:draining = $false
$script:drainPid = 0
$script:lastDrainAt = ''
$script:lastDrainMs = 0
$script:lastDrainRecorded = 0
$script:drainActiveCount = 0
$script:drainGeneration = ''
$script:drainActiveIds = @()
$script:drainReason = ''
$script:drainTargetIdentity = $null
$script:drainLastCarryKey = ''
$script:drainSignalError = ''
$script:drainRecordError = ''
$script:lastStopResult = ''
$script:ownedGuiPid = 0
$script:ownedLaunchPid = 0
$script:ownedListenIdentity = $null
$script:ownedLaunchIdentity = $null
$script:guiVerified = $false
$script:verifiedCommit = ''
$script:verifiedVersion = ''
$script:verifyProbe = $null
$script:lastVerifyResult = $null
$script:expectedCommitCache = ''
$script:lastHealthCheckAt = [DateTime]::MinValue
$script:lastVerifyReason = ''
$script:lastVerifyHealthy = $null
$script:verifyFailureStreak = 0
$script:supervisorIdentity = $null
$script:recycle = $null
$script:mcpProc = $null
$script:mcpProcStartedAt = $null
$script:simulateStallDone = $false

if (Test-Path -LiteralPath $State) {
    try {
        $prev = Get-Content -LiteralPath $State -Raw | ConvertFrom-Json
        if ($prev.starts_total) { $script:starts = [int]$prev.starts_total }
        if ($prev.bound_breaches_total) { $script:boundBreaches = [int]$prev.bound_breaches_total }
        if ($prev.overruns_total) { $script:overruns = [int]$prev.overruns_total }
        if ($prev.last_overrun_at) { $script:lastOverrunAt = [string]$prev.last_overrun_at }
        if ($prev.last_overrun_ws_mb) { $script:lastOverrunWsMb = [int]$prev.last_overrun_ws_mb }
        if ($prev.last_overrun_bound_mb) { $script:lastOverrunBoundMb = [int]$prev.last_overrun_bound_mb }
        if ($prev.last_bound_action) { $script:lastBoundAction = [string]$prev.last_bound_action }
        if ($prev.overrun_streak) { $script:overrunStreak = [int]$prev.overrun_streak }
        if ($prev.bound_reason) { $script:lastBoundReason = [string]$prev.bound_reason }
        if ($prev.last_drain_at) { $script:lastDrainAt = [string]$prev.last_drain_at }
        if ($prev.last_drain_ms) { $script:lastDrainMs = [int]$prev.last_drain_ms }
        if ($prev.last_drain_recorded) { $script:lastDrainRecorded = [int]$prev.last_drain_recorded }
        if ($prev.draining) { $script:draining = [bool]$prev.draining }
        if ($prev.drain_pid) { $script:drainPid = [int]$prev.drain_pid }
        if ($prev.drain_generation) { $script:drainGeneration = [string]$prev.drain_generation }
        if ($prev.drain_reason) { $script:drainReason = [string]$prev.drain_reason }
        if ($prev.drain_active_runs) { $script:drainActiveCount = [int]$prev.drain_active_runs }
        if ($prev.drain_active_ids) { $script:drainActiveIds = @($prev.drain_active_ids) }
        if ($prev.last_stop_result) { $script:lastStopResult = [string]$prev.last_stop_result }
        if ($prev.served_commit) { $script:lastCommit = [string]$prev.served_commit }
        # Restore cached PID identities from state. A PID alone is never trusted:
        # both cached birth time and image path must still match the live process.
        if ($prev.owned_launch_pid -and $prev.owned_launch_birth_ticks -and $prev.owned_launch_image_path) {
            $cachedLaunch = [pscustomobject]@{
                pid = [int]$prev.owned_launch_pid
                birth_ticks = [long]$prev.owned_launch_birth_ticks
                image_path = [string]$prev.owned_launch_image_path
            }
            if (Test-CachedProcessIdentity ([int]$prev.owned_launch_pid) $cachedLaunch) {
                $script:ownedLaunchPid = [int]$prev.owned_launch_pid
                $script:ownedLaunchIdentity = $cachedLaunch
            }
        }
        if ($prev.owned_listen_pid -and $prev.owned_listen_birth_ticks -and $prev.owned_listen_image_path) {
            $cachedListen = [pscustomobject]@{
                pid = [int]$prev.owned_listen_pid
                birth_ticks = [long]$prev.owned_listen_birth_ticks
                image_path = [string]$prev.owned_listen_image_path
            }
            if (Test-CachedProcessIdentity ([int]$prev.owned_listen_pid) $cachedListen) {
                $script:ownedGuiPid = [int]$prev.owned_listen_pid
                $script:ownedListenIdentity = $cachedListen
            }
        }
        if ($prev.code_first_seen) { $script:codeFirstSeen = [string]$prev.code_first_seen }
        if ($prev.code_changed_at) { $script:codeChangedAt = [string]$prev.code_changed_at }
    } catch { }
}

$startupReading = Read-DrainHoldReading
$startupHold = $startupReading.hold
if ($startupReading.state -eq 'valid') {
    $stateDrainPid = $script:drainPid
    Set-DrainHoldRuntime $startupHold
    if ($stateDrainPid -ne [int]$startupHold.target_pid) {
        $script:drainActiveCount = 0
        $script:drainActiveIds = @()
    }
    Write-DrainAudit 'carry' 'startup_restore' $startupHold 0 '' 'restored_last_action_ownership_and_hold'
    Write-ServiceLog ('DRAINHOLD carry reason=startup_restore pid={0} generation={1} target_state={2}' -f [int]$startupHold.target_pid, [string]$script:drainGeneration, (Get-DrainHoldTargetState $startupHold))
} elseif ($startupReading.state -eq 'unknown') {
    # An unreadable or malformed hold file still means a hold exists: keep
    # admissions closed until the file is confirmed absent or valid.
    $script:draining = $true
    if ($script:boundDrainSince -eq [DateTime]::MinValue) { $script:boundDrainSince = Get-Date }
    Write-ServiceLog ('DRAINHOLD carry reason=startup_restore pid={0} generation={1} target_state=hold_unreadable' -f [int]$script:drainPid, [string]$script:drainGeneration)
} elseif ($script:draining) {
    $script:draining = $false
    $script:drainPid = 0
    $script:drainGeneration = ''
    $script:drainReason = ''
    $script:drainTargetIdentity = $null
    $script:boundDrainSince = [DateTime]::MinValue
    $script:drainActiveCount = 0
    $script:drainActiveIds = @()
    $script:drainLastCarryKey = ''
}

# Web GUI control channel (#1192): the local server writes control.json with
# action start|stop|restart; the supervisor consumes each seq once and runs the
# same handlers the tray menu runs. Seed the seq from the existing file so a
# request from a previous supervisor lifetime is never replayed on startup.
$ControlFile = Join-Path $SupervisorDir 'control.json'
$script:lastControlSeq = 0
$script:controlBusy = $false
$script:controlProc = $null
$script:controlLaunchIdentity = $null
$script:controlListenIdentity = $null
$script:controlEndpointUp = $false
$script:lastControlStartAttempt = [DateTime]::MinValue
$script:exitRequested = $false
$script:exitReason = ''
$script:tray = $null
if (Test-Path -LiteralPath $ControlFile) {
    try {
        $existingCtl = Get-Content -LiteralPath $ControlFile -Raw -ErrorAction Stop | ConvertFrom-Json
        if ($existingCtl -and $existingCtl.seq) { $script:lastControlSeq = [int]$existingCtl.seq }
    } catch { }
}

function Save-UnifiedState {
    $portUp = Test-GuiAlive
    $pidNow = Get-GuiPid
    $ownedNow = 0
    if ($pidNow -gt 0 -and (Get-OwnedListenerIdentity $pidNow)) {
        $ownedNow = $pidNow
        $script:ownedGuiPid = $pidNow
    }
    $wsNow = 0
    if ($pidNow -gt 0) {
        $wsNow = Get-WorkingSetMb $pidNow
    }
    $b = Get-BoundMb
    $diskFree = Get-FreeDiskMb $Repo
    $hardRss = Get-HardRssLimit $b.Bound
    $critFree = Get-CriticalFreeLimit
    $script:hardRssLimitMb = $hardRss
    $script:criticalFreeLimitMb = $critFree
    $healthy = [bool]($script:guiVerified -and $script:lastVerifyResult -and $script:lastVerifyResult.done -and $script:lastVerifyResult.healthy -and $ownedNow -gt 0)
    $mcpOut = $false
    $toolsOut = 0
    if ($portUp -and $healthy -and ($script:mcpOk -eq $true)) {
        $mcpOut = $true
        if ($null -ne $script:mcpTools) { $toolsOut = [int]$script:mcpTools }
    }
    $controlPortOut = $null
    $controlOwner = Get-ControlOwnership
    $controlUp = ($controlOwner.State -eq 'owned' -and (Test-TcpPort -TargetPort $ControlPort -TimeoutMs 100))
    $script:controlEndpointUp = $controlUp
    if ($controlUp) { $controlPortOut = $ControlPort }
    $servedCommit = ''
    if ($healthy) { $servedCommit = [string]$script:verifiedCommit }
    if ($null -eq $script:supervisorIdentity) { $script:supervisorIdentity = Get-ProcessIdentity $PID }
    $obj = [pscustomobject]@{
        supervisor_pid = $PID
        supervisor_birth_ticks = if ($null -ne $script:supervisorIdentity) { [long]$script:supervisorIdentity.birth_ticks } else { 0 }
        supervisor_image_path = if ($null -ne $script:supervisorIdentity) { [string]$script:supervisorIdentity.image_path } else { '' }
        service_pid = $PID
        unified = $true
        desired_running = [bool]$script:desiredRunning
        updated_at = (Get-Date).ToUniversalTime().ToString('o')
        cycle = $script:cycle
        gui_pid = $pidNow
        owned_listen_pid = $ownedNow
        owned_listen_birth_ticks = if ($null -ne $script:ownedListenIdentity) { [long]$script:ownedListenIdentity.birth_ticks } else { 0 }
        owned_listen_image_path = if ($null -ne $script:ownedListenIdentity) { [string]$script:ownedListenIdentity.image_path } else { '' }
        owned_launch_pid = $script:ownedLaunchPid
        owned_launch_birth_ticks = if ($null -ne $script:ownedLaunchIdentity) { [long]$script:ownedLaunchIdentity.birth_ticks } else { 0 }
        owned_launch_image_path = if ($null -ne $script:ownedLaunchIdentity) { [string]$script:ownedLaunchIdentity.image_path } else { '' }
        gui_verified = $healthy
        verified_commit = [string]$script:verifiedCommit
        verified_version = [string]$script:verifiedVersion
        gui_ws_mb = $wsNow
        bound_mb = $b.Bound
        hard_rss_mb = $hardRss
        critical_free_ram_mb = $critFree
        sustained_overrun_cycles = $SustainedOverrunCycles
        free_ram_mb = $b.Free
        total_ram_mb = $b.Total
        free_disk_mb = $diskFree
        starts_total = $script:starts
        restarts_total = [math]::Max(0, $script:starts - 1)
        bound_breaches_total = $script:boundBreaches
        overruns_total = $script:overruns
        overrun_streak = $script:overrunStreak
        bound_reason = $script:lastBoundReason
        last_overrun_at = $script:lastOverrunAt
        last_overrun_ws_mb = $script:lastOverrunWsMb
        last_overrun_bound_mb = $script:lastOverrunBoundMb
        last_bound_action = $script:lastBoundAction
        draining = [bool]$script:draining
        drain_pid = $script:drainPid
        last_drain_at = $script:lastDrainAt
        last_drain_ms = $script:lastDrainMs
        last_drain_recorded = $script:lastDrainRecorded
        drain_active_runs = $script:drainActiveCount
        drain_active_ids = @($script:drainActiveIds)
        drain_generation = [string]$script:drainGeneration
        drain_reason = [string]$script:drainReason
        drain_target_birth_ticks = if ($null -ne $script:drainTargetIdentity) { [long]$script:drainTargetIdentity.birth_ticks } else { 0 }
        drain_target_image_path = if ($null -ne $script:drainTargetIdentity) { [string]$script:drainTargetIdentity.image_path } else { '' }
        drain_signal_error = $script:drainSignalError
        drain_record_error = $script:drainRecordError
        last_stop_result = $script:lastStopResult
        served_commit = $servedCommit
        code_first_seen = $script:codeFirstSeen
        code_changed_at = $script:codeChangedAt
        mcp_ok = $mcpOut
        mcp_tools = $toolsOut
        mcp_checked_at = $script:mcpAt
        control_seq = $script:lastControlSeq
        control_port = $controlPortOut
        control_listener_pid = if ($controlUp) { [int]$controlOwner.Pid } else { 0 }
        control_listener_birth_ticks = if ($controlUp) { [long]$controlOwner.Identity.birth_ticks } else { 0L }
        control_status = if ($controlUp) { 'owned' } elseif ($controlOwner.State -eq 'owned') { 'owned_unreachable' } else { $controlOwner.State }
        port = $Port
        canonical_path = $Repo
        task = $TaskName
    }
    $script:lastStateAttempt = Get-Date
    $written = Write-AtomicJsonFile $State $obj
    if ($written.ok) {
        $script:lastStateSave = Get-Date
        return $true
    }
    Write-ServiceLog ('STATE write_failed error={0} last_success={1}' -f $written.error, $script:lastStateSave.ToUniversalTime().ToString('o'))
    return $false
}

function Start-HarnessServer([string]$reason) {
    if ($script:pendingStartAt) { return $false }
    # #1200: never launch a second server while the port is already owned.
    if ((Get-GuiPid) -gt 0 -or (Test-GuiPort -TimeoutMs 400)) {
        Write-ServiceLog ('LAUNCH skip reason={0} note=port_{1}_already_listening' -f $reason, $Port)
        return $false
    }
    try {
        # Start-Process -WindowStyle Hidden is not enough on Adam: with Windows
        # Terminal as the default terminal, a hidden console app still gets a
        # Terminal pane. CreateNoWindow asks Windows for a console with no
        # window, so no pane exists and no window close can stop the service.
        $psi = New-Object System.Diagnostics.ProcessStartInfo
        $psi.FileName = $ServerExe
        $psi.Arguments = $ServerArgumentsTemplate.Replace('{port}', [string]$Port).Replace('{log}', $ServeLog).Replace('{repo}', $Repo)
        $psi.WorkingDirectory = $Repo
        $psi.UseShellExecute = $false
        $psi.CreateNoWindow = $true
        $p = New-Object System.Diagnostics.Process
        $p.StartInfo = $psi
        if (-not $p.Start()) { throw 'process did not start' }
        $launchIdentity = Get-ProcessIdentity $p.Id
        if (-not $launchIdentity) {
            try { $p.Kill() } catch { }
            throw 'launch process identity unavailable'
        }
        $script:serverProcess = $p
        $script:launchPid = $p.Id
        $script:ownedLaunchPid = $p.Id
        $script:ownedLaunchIdentity = $launchIdentity
        $script:ownedGuiPid = 0
        $script:ownedListenIdentity = $null
        $script:guiVerified = $false
        $script:verifiedCommit = ''
        $script:verifiedVersion = ''
        $script:verifyProbe = $null
        $script:lastVerifyResult = $null
        $script:pendingStartAt = Get-Date
        $script:pendingStartReason = $reason
        $script:lastAutoStartAttempt = Get-Date
        Write-ServiceLog ('LAUNCH gui pid={0} reason={1} port={2}' -f $p.Id, $reason, $Port)
        return $true
    } catch {
        Write-ServiceLog ('FAIL start pid=none reason={0} error={1}' -f $reason, $_.Exception.Message)
        $script:serverProcess = $null
        $script:pendingStartAt = $null
        $script:pendingStartReason = ''
        $script:lastAutoStartAttempt = Get-Date
        return $false
    }
}

function Stop-HarnessServer([string]$reason, [switch]$DeferDrainRelease) {
    $watch = [System.Diagnostics.Stopwatch]::StartNew()
    $listenerPid = Get-GuiPid
    if ($SimulateQueryFailure) {
        # Test-only: simulate an OS query failure. Must fail closed and stay
        # unresolved, never read the process as gone.
        $script:lastStopResult = 'query_failed'
        $script:guiVerified = $false
        $script:mcpOk = $false
        $script:mcpTools = 0
        Write-ServiceLog ('STOP-REFUSED gui pid={0} reason={1} error=query_failed owned_pid={2}' -f $listenerPid, $reason, $script:ownedGuiPid)
        return $false
    }
    $ownedListener = 0
    if ($listenerPid -gt 0 -and (Get-OwnedListenerIdentity $listenerPid)) { $ownedListener = $listenerPid }
    if ($listenerPid -gt 0 -and $ownedListener -eq 0) {
        # Never terminate a process that is only guessed from the port.
        $script:lastStopResult = 'refused_not_owned'
        Write-ServiceLog ('STOP-REFUSED gui pid={0} reason={1} error=not_owned_by_supervisor owned_pid={2}' -f $listenerPid, $reason, $script:ownedGuiPid)
        return $false
    }
    if ($ownedListener -eq 0 -and $script:ownedLaunchPid -le 0 -and -not $script:serverProcess) {
        $script:lastStopResult = 'not_running'
        Write-ServiceLog ('STOP gui pid=0 reason={0} port_up=False result=not_running' -f $reason)
        return $true
    }
    if ($ownedListener -eq 0 -and $script:ownedLaunchPid -gt 0) {
        $launchState = Get-CachedProcessIdentityState $script:ownedLaunchPid $script:ownedLaunchIdentity
        if ($launchState -eq 'query_failed') {
            $script:lastStopResult = 'query_failed'
            Write-ServiceLog ('STOP-REFUSED gui pid={0} reason={1} error=query_failed owned_pid={2}' -f $script:ownedLaunchPid, $reason, $script:ownedGuiPid)
            return $false
        }
        if ($launchState -eq 'mismatch') {
            $script:lastStopResult = 'refused_identity'
            Write-ServiceLog ('STOP-REFUSED gui pid={0} reason={1} error=pid_identity_mismatch owned_pid={2}' -f $script:ownedLaunchPid, $reason, $script:ownedGuiPid)
            return $false
        }
    }
    if ($SimulateStopFailure) {
        $script:lastStopResult = 'stop_failed'
        $script:guiVerified = $false
        $script:mcpOk = $false
        $script:mcpTools = 0
        Write-ServiceLog ('STOP-REFUSED gui pid={0} reason={1} error=simulated_stop_failure owned_pid={2}' -f $listenerPid, $reason, $script:ownedGuiPid)
        return $false
    }
    $drainPid = if ($ownedListener -gt 0) { $ownedListener } else { $script:ownedGuiPid }
    if ($drainPid -gt 0) {
        $holdIdentity = $null
        if ($ownedListener -gt 0) { $holdIdentity = $script:ownedListenIdentity }
        if ($null -eq $holdIdentity -and $drainPid -eq $script:ownedLaunchPid) { $holdIdentity = $script:ownedLaunchIdentity }
        if ($null -eq $holdIdentity -and $drainPid -eq $script:ownedGuiPid) { $holdIdentity = $script:ownedListenIdentity }
        if ($null -eq $holdIdentity) { $holdIdentity = Get-OwnedListenerIdentity $drainPid }
        $holdGeneration = ''
        $drainRunState = Get-ActiveRunState -CurrentPid $drainPid
        if ($drainRunState -and $drainRunState.Generation) { $holdGeneration = [string]$drainRunState.Generation }
        $signalOk = Write-DrainSignal $drainPid $reason $holdIdentity $holdGeneration
        if (-not $signalOk) {
            $script:lastStopResult = 'drain_write_failed'
            Write-ServiceLog ('STOP-REFUSED gui pid={0} reason={1} error=drain_write_failed detail={2}' -f $drainPid, $reason, [string]$script:drainSignalError)
            return $false
        }
        if (-not $script:draining) {
            $activeHold = Read-DrainHold
            if ($null -ne $activeHold) { Set-DrainHoldRuntime $activeHold }
        }
    }
    $targets = @()
    if ($ownedListener -gt 0) { $targets += $ownedListener }
    if ($script:ownedLaunchPid -gt 0 -and (Test-CachedProcessIdentity $script:ownedLaunchPid $script:ownedLaunchIdentity) -and ($targets -notcontains $script:ownedLaunchPid)) { $targets += $script:ownedLaunchPid }
    if ($script:serverProcess -and $script:serverProcess.Id -gt 0 -and ($targets -notcontains $script:serverProcess.Id)) {
        if (Test-CachedProcessIdentity $script:serverProcess.Id $script:ownedLaunchIdentity) { $targets += $script:serverProcess.Id }
    }
    $targetIdentity = @{}
    if ($ownedListener -gt 0) { $targetIdentity[[int]$ownedListener] = $script:ownedListenIdentity }
    if ($script:ownedLaunchPid -gt 0) { $targetIdentity[[int]$script:ownedLaunchPid] = $script:ownedLaunchIdentity }
    if ($script:serverProcess -and $script:serverProcess.Id -gt 0) { $targetIdentity[[int]$script:serverProcess.Id] = $script:ownedLaunchIdentity }
    foreach ($target in $targets) {
        $ident = $targetIdentity[[int]$target]
        $killStatus = Stop-OwnedProcessSafe $target $ident
        if ($killStatus -ne 'terminated' -and $killStatus -ne 'gone') {
            Write-ServiceLog ('STOP-REFUSED gui pid={0} reason={1} error={2}' -f $target, $reason, $killStatus)
        }
    }
    # Nonblocking bounded wait: poll process exit, never sleep in a serial loop.
    # A failed OS query is never proof the process is gone.
    $queryFailedTargets = $false
    while ($watch.ElapsedMilliseconds -lt $StopDeadlineMs) {
        $alive = $false
        foreach ($target in $targets) {
            $ident = $targetIdentity[[int]$target]
            $state = Get-CachedProcessIdentityState $target $ident
            if ($state -eq 'query_failed') { $queryFailedTargets = $true; $alive = $true; break }
            if ($state -eq 'match') { $alive = $true; break }
        }
        if (-not $alive) { break }
        Start-Sleep -Milliseconds 30
    }
    $nowListener = Get-GuiPid
    $portUp = ($nowListener -gt 0)
    $targetsAlive = $false
    foreach ($target in $targets) {
        $state = Get-CachedProcessIdentityState $target $targetIdentity[[int]$target]
        if ($state -eq 'query_failed') { $queryFailedTargets = $true; $targetsAlive = $true; break }
        if ($state -eq 'match') { $targetsAlive = $true; break }
    }
    if ($queryFailedTargets) {
        $script:lastStopResult = 'query_failed'
        $stopOk = $false
    } else {
        $stopOk = (-not $targetsAlive) -and (-not $portUp)
    }
    if ($stopOk) {
        $script:lastStopResult = 'stopped'
        if ($DeferDrainRelease) {
            $held = Read-DrainHold
            Write-DrainAudit 'carry' 'restart_deferred' $held 0 '' 'old_stop_verified_successor_pending'
        } else {
            $released = Complete-DrainHold 'stop_verified_gone' 0 ''
            if (-not $released) {
                Write-ServiceLog ('DRAINHOLD carry reason=stop_verified_gone pid={0} detail=release_not_confirmed' -f $script:drainPid)
            }
        }
        $script:ownedGuiPid = 0
        $script:ownedLaunchPid = 0
        $script:ownedListenIdentity = $null
        $script:ownedLaunchIdentity = $null
        if (-not $script:draining) {
            $script:drainActiveCount = 0
            $script:drainActiveIds = @()
        }
        $script:serverProcess = $null
        $script:pendingStartAt = $null
        $script:pendingStartReason = ''
        $script:launchPid = 0
        $script:guiVerified = $false
        $script:verifiedCommit = ''
        $script:verifiedVersion = ''
        $script:verifyProbe = $null
        $script:lastVerifyResult = $null
        $script:mcpOk = $false
        $script:mcpTools = 0
    } else {
        if (-not $queryFailedTargets) { $script:lastStopResult = 'stop_failed' }
        $script:guiVerified = $false
        $script:mcpOk = $false
        $script:mcpTools = 0
    }
    $watch.Stop()
    Write-ServiceLog ('STOP gui pid={0} reason={1} port_up={2} result={3} ms={4}' -f $listenerPid, $reason, $portUp, $script:lastStopResult, [int]$watch.ElapsedMilliseconds)
    return $stopOk
}

function Invoke-ControlRequest {
    # Web GUI parity (#1192): consume one control.json request written by the
    # local server (POST /api/service/start|stop|restart) and run the same
    # action as the tray menu item. Requests are consumed once by seq.
    if ($script:controlBusy -or $script:busy) { return }
    if (-not (Test-Path -LiteralPath $ControlFile -PathType Leaf)) { return }
    try {
        $req = Get-Content -LiteralPath $ControlFile -Raw -ErrorAction Stop | ConvertFrom-Json
    } catch { return }
    if (-not $req -or $null -eq $req.seq) { return }
    $seq = 0
    try { $seq = [int]$req.seq } catch { return }
    if ($seq -le $script:lastControlSeq) { return }
    $action = [string]$req.action
    $source = [string]$req.source
    $script:controlBusy = $true
    try {
        $script:lastControlSeq = $seq
        Write-ServiceLog ('CONTROL action={0} seq={1} source={2}' -f $action, $seq, $source)
        switch ($action) {
            'start' {
                $script:desiredRunning = $true
                $script:lastAutoStartAttempt = [DateTime]::MinValue
                if (-not (Test-GuiPort -TimeoutMs 400) -and -not $script:pendingStartAt) {
                    Start-HarnessServer 'web_start' | Out-Null
                }
                Write-ServiceLog 'CONTROL start handled'
            }
            'stop' {
                $script:desiredRunning = $false
                $sw = [System.Diagnostics.Stopwatch]::StartNew()
                $ok = Stop-HarnessServer 'web_stop'
                $sw.Stop()
                Write-TrayLog ('STOP action ok={0} ms={1} reason=web_stop result={2}' -f [bool]$ok, [int]$sw.ElapsedMilliseconds, $script:lastStopResult)
            }
            'restart' {
                $script:desiredRunning = $true
                $ok = Stop-HarnessServer 'web_restart' -DeferDrainRelease
                $script:lastAutoStartAttempt = [DateTime]::MinValue
                if ($ok) { Start-HarnessServer 'web_restart' | Out-Null }
                Write-TrayLog ('RESTART action ok={0} reason=web_restart result={1}' -f [bool]$ok, $script:lastStopResult)
            }
            'open' {
                try {
                    Invoke-OpenGui 'web_open'
                    Write-ServiceLog 'CONTROL open handled'
                } catch {
                    Write-TrayLog ('OPEN failed: ' + $_.Exception.Message)
                    Write-ServiceLog ('CONTROL open failed: ' + $_.Exception.Message)
                }
            }
            'exit' {
                Invoke-ExitHarness 'web_exit'
                Write-ServiceLog 'CONTROL exit handled'
            }
            default {
                Write-ServiceLog ('CONTROL ignored action={0}' -f $action)
            }
        }
        $null = Save-UnifiedState
    } finally {
        $script:controlBusy = $false
        $script:lastKey = ''
    }
}

function Get-ControlListenerPid {
    # -1 = query failed; 0 = a successful query found no listener.
    if (Initialize-HarnessNative) {
        $nativeErr = 0
        $nativePid = [HarnessNativeStop]::LoopbackListenerPid($ControlPort, [ref]$nativeErr)
        if ($nativeErr -eq 0) { return [int]$nativePid }
        if ($nativeErr -eq -2) { return -1 }
    }
    try {
        $lines = & netstat.exe -ano -p tcp 2>$null
        if ($LASTEXITCODE -ne 0) { return -1 }
        $found = @()
        foreach ($line in $lines) {
            if ($line -match '^\s*TCP\s+(?:127\.0\.0\.1|0\.0\.0\.0|\[::1\]|\[::\]):' + $ControlPort + '\s+\S+\s+LISTENING\s+(\d+)\s*$') {
                $found += [int]$Matches[1]
            }
        }
        $unique = @($found | Sort-Object -Unique)
        if ($unique.Count -eq 0) { return 0 }
        if ($unique.Count -eq 1) { return [int]$unique[0] }
    } catch { }
    return -1
}

function Get-ControlOwnership {
    $listenPid = Get-ControlListenerPid
    if ($listenPid -lt 0) { return [pscustomobject]@{ State='unknown'; Pid=0; Identity=$null } }
    if ($listenPid -eq 0) { return [pscustomobject]@{ State='absent'; Pid=0; Identity=$null } }
    $identity = Get-ProcessIdentity $listenPid
    if (-not $identity) { return [pscustomobject]@{ State='unknown'; Pid=$listenPid; Identity=$null } }
    if ($null -ne $script:controlListenIdentity) {
        # Once ownership is proved, a surviving listener can outlive its
        # launcher; never require the old launcher PID to stay alive.
        $match = Get-CachedProcessIdentityState $listenPid $script:controlListenIdentity
        if ($match -eq 'match') {
            return [pscustomobject]@{ State='owned'; Pid=$listenPid; Identity=$identity }
        }
        if ($match -eq 'query_failed') { return [pscustomobject]@{ State='unknown'; Pid=$listenPid; Identity=$null } }
        return [pscustomobject]@{ State='foreign'; Pid=$listenPid; Identity=$null }
    }
    $launch = $script:controlLaunchIdentity
    if ($null -ne $launch -and (Test-CachedProcessIdentity ([int]$launch.pid) $launch)) {
        if ($listenPid -eq [int]$launch.pid -or (Test-ProcessDescendsFrom $listenPid ([int]$launch.pid) $launch)) {
            $script:controlListenIdentity = $identity
            return [pscustomobject]@{ State='owned'; Pid=$listenPid; Identity=$identity }
        }
    }
    return [pscustomobject]@{ State='foreign'; Pid=$listenPid; Identity=$null }
}

function Test-ControlRetainedLive {
    $hasHandle = $false
    $live = $false
    if ($script:controlProc) {
        $hasHandle = $true
        try { $live = -not [bool]$script:controlProc.HasExited } catch { $live = $true }
    }
    return [pscustomobject]@{ HasHandle = $hasHandle; Live = $live }
}

function Start-ControlEndpoint {
    $owner = Get-ControlOwnership
    if ($owner.State -eq 'owned') {
        $script:controlEndpointUp = (Test-TcpPort -TargetPort $ControlPort -TimeoutMs 200)
        if ($script:controlEndpointUp) { Write-ServiceLog ('CONTROL endpoint already owned listener={0}' -f $owner.Pid) }
        return $script:controlEndpointUp
    }
    $retained = Test-ControlRetainedLive
    if ($retained.HasHandle -and $retained.Live) {
        $identityState = 'unavailable'
        if ($script:controlLaunchIdentity) {
            $identityState = Get-CachedProcessIdentityState ([int]$script:controlLaunchIdentity.pid) $script:controlLaunchIdentity
        }
        $script:lastControlStartAttempt = Get-Date
        $script:controlEndpointUp = $false
        Write-ServiceLog ('CONTROL endpoint retained launch live; duplicate refused; awaiting owned launch; identity={0} ownership={1}' -f $identityState, $owner.State)
        return $false
    }
    if ($retained.HasHandle -and -not $retained.Live) {
        # The retained handle is exact proof that our launch exited.
        $script:controlLaunchIdentity = $null
        try { $script:controlProc.Dispose() } catch { }
        $script:controlProc = $null
    }
    if ($owner.State -ne 'absent') {
        $script:controlEndpointUp = $false
        $script:lastControlStartAttempt = Get-Date
        Write-ServiceLog ('CONTROL endpoint start refused: listener={0} ownership={1}' -f $owner.Pid, $owner.State)
        return $false
    }
    # An old launch could still bind later. Do not launch a second process
    # while the original identity is alive or cannot be queried.
    if ($script:controlLaunchIdentity) {
        $launchState = Get-CachedProcessIdentityState ([int]$script:controlLaunchIdentity.pid) $script:controlLaunchIdentity
        if ($launchState -in @('match','query_failed')) {
            $script:lastControlStartAttempt = Get-Date
            $script:controlEndpointUp = $false
            Write-ServiceLog ('CONTROL endpoint awaiting owned launch; identity={0}' -f $launchState)
            return $false
        }
    }
    $retained = Test-ControlRetainedLive
    if ($retained.HasHandle -and $retained.Live) {
        # The launch succeeded but we could not prove its identity. Preserve
        # the process object and don't start another while it may be alive.
        $script:lastControlStartAttempt = Get-Date
        $script:controlEndpointUp = $false
        Write-ServiceLog 'CONTROL endpoint launch identity unresolved; duplicate refused'
        return $false
    }
    $exe = $ControlExe
    if (-not $exe) { $exe = $PyExe }
    # #1195 defect 4: a broken control endpoint is retried exactly three
    # times and state.json never advertises control_port unless it is up.
    # Launch ownership is held until that launch is conclusively exited or
    # recovered: never start a second process while the previous one is alive
    # or cannot be queried.
    $script:lastControlStartAttempt = Get-Date
    $lastError = ''
    for ($attempt = 1; $attempt -le 3; $attempt++) {
        $owner = Get-ControlOwnership
        if ($owner.State -eq 'owned' -and (Test-TcpPort -TargetPort $ControlPort -TimeoutMs 200)) {
            $script:controlEndpointUp = $true
            return $true
        }
        $retained = Test-ControlRetainedLive
        if ($retained.HasHandle -and $retained.Live) {
            $identityState = 'unavailable'
            if ($script:controlLaunchIdentity) {
                $identityState = Get-CachedProcessIdentityState ([int]$script:controlLaunchIdentity.pid) $script:controlLaunchIdentity
            }
            $script:lastControlStartAttempt = Get-Date
            $script:controlEndpointUp = $false
            Write-ServiceLog ('CONTROL endpoint retained launch live; duplicate refused; awaiting owned launch; identity={0} ownership={1}' -f $identityState, $owner.State)
            return $false
        }
        if ($retained.HasHandle -and -not $retained.Live) {
            $script:controlLaunchIdentity = $null
            try { $script:controlProc.Dispose() } catch { }
            $script:controlProc = $null
        }
        if ($script:controlLaunchIdentity) {
            $launchState = Get-CachedProcessIdentityState ([int]$script:controlLaunchIdentity.pid) $script:controlLaunchIdentity
            if ($launchState -in @('match','query_failed')) {
                $script:lastControlStartAttempt = Get-Date
                $script:controlEndpointUp = $false
                Write-ServiceLog ('CONTROL endpoint awaiting owned launch; identity={0}' -f $launchState)
                return $false
            }
            # Conclusively exited or PID reused: release ownership only now.
            $script:controlLaunchIdentity = $null
            if ($script:controlProc) {
                try { $script:controlProc.Dispose() } catch { }
                $script:controlProc = $null
            }
        } elseif ($script:controlProc) {
            $gone = $false
            try { $gone = $script:controlProc.HasExited } catch { }
            if (-not $gone) {
                $script:lastControlStartAttempt = Get-Date
                $script:controlEndpointUp = $false
                Write-ServiceLog 'CONTROL endpoint launch identity unresolved; duplicate refused'
                return $false
            }
            try { $script:controlProc.Dispose() } catch { }
            $script:controlProc = $null
        }
        if ($owner.State -eq 'absent') { $script:controlListenIdentity = $null }
        $p = $null
        if ($owner.State -ne 'absent') {
            $lastError = ('ownership={0}' -f $owner.State)
        } elseif (-not (Test-Path -LiteralPath $exe -PathType Leaf)) {
            $lastError = ('missing exe: {0}' -f $exe)
        } else {
            try {
                $psi = New-Object System.Diagnostics.ProcessStartInfo
                $psi.FileName = $exe
                $psi.Arguments = ('-m harness.service_control --serve-control --host 127.0.0.1 --port {0} --managed-port {1} --supervisor-dir "{2}" --config-dir "{3}"' -f $ControlPort, $Port, $SupervisorDir, $ConfigDir)
                $psi.WorkingDirectory = $ControlRepo
                $psi.UseShellExecute = $false
                $psi.CreateNoWindow = $true
                $psi.EnvironmentVariables['PYTHONPATH'] = $ControlRepo
                $psi.EnvironmentVariables['HARNESS_SUPERVISOR_DIR'] = $SupervisorDir
                $psi.EnvironmentVariables['HARNESS_CONFIG_DIR'] = $ConfigDir
                $p = New-Object System.Diagnostics.Process
                $p.StartInfo = $psi
                if (-not $p.Start()) { throw 'process did not start' }
                $script:controlProc = $p
                $birth = [long]$p.StartTime.ToUniversalTime().ToFileTimeUtc()
                $launch = Get-ProcessIdentity $p.Id
                if (-not $launch -or -not (Test-BirthTicksMatch ([long]$launch.birth_ticks) $birth)) {
                    throw 'new control launch identity unavailable'
                }
                $script:controlLaunchIdentity = $launch
                for ($i = 0; $i -lt 30; $i++) {
                    $owner = Get-ControlOwnership
                    if ($owner.State -eq 'owned' -and (Test-TcpPort -TargetPort $ControlPort -TimeoutMs 200)) {
                        $script:controlEndpointUp = $true
                        Write-ServiceLog ('CONTROL endpoint up launcher={0} listener={1} birth={2} port={3}' -f $p.Id, $owner.Pid, $owner.Identity.birth_ticks, $ControlPort)
                        return $true
                    }
                    if ($owner.State -eq 'foreign' -or $p.HasExited) { break }
                    Start-Sleep -Milliseconds 100
                }
                Write-ServiceLog ('CONTROL endpoint unverified; ownership={0}; no foreign stop' -f $owner.State)
                # Stop only the exact launch if a foreign listener is present, not
                # the listener. For absent/unknown leave the launch discoverable.
                if ($owner.State -eq 'foreign' -and $script:controlLaunchIdentity) {
                    $result = Stop-OwnedProcessSafe ([int]$launch.pid) $launch
                    Write-ServiceLog ('CONTROL launch stop result={0}' -f $result)
                }
                $lastError = ('unverified; ownership={0}' -f $owner.State)
            } catch {
                $lastError = $_.Exception.Message
                # Identity acquisition or another observation can fail after
                # Start succeeds. Retain the launched handle; never signal an
                # unverified process or start a duplicate while it may live.
                if ($p -and -not $script:controlProc) {
                    try {
                        if ([int]$p.Id -gt 0) { $script:controlProc = $p }
                    } catch { }
                }
            }
        }
        Write-ServiceLog ('CONTROL endpoint attempt={0} failed: {1}' -f $attempt, $lastError)
        if ($attempt -lt 3) { Start-Sleep -Milliseconds 100 }
    }
    Write-ServiceLog 'CONTROL endpoint unavailable after 3 attempts'
    $script:controlEndpointUp = $false
    return $false
}

function Ensure-ControlEndpoint {
    $owner = Get-ControlOwnership
    if ($owner.State -eq 'owned') {
        $script:controlEndpointUp = (Test-TcpPort -TargetPort $ControlPort -TimeoutMs 200)
        return $script:controlEndpointUp
    }
    $script:controlEndpointUp = $false
    if (((Get-Date) - $script:lastControlStartAttempt).TotalSeconds -lt 30) { return $false }
    return (Start-ControlEndpoint)
}

function Stop-ControlEndpoint {
    $script:controlEndpointUp = $false
    $owner = Get-ControlOwnership
    $launch = $script:controlLaunchIdentity
    if ($owner.State -eq 'owned') {
        $result = Stop-OwnedProcessSafe $owner.Pid $owner.Identity
        Write-ServiceLog ('CONTROL listener stop pid={0} result={1}' -f $owner.Pid, $result)
    } elseif ($owner.State -ne 'absent') {
        Write-ServiceLog ('CONTROL listener stop refused ownership={0} pid={1}' -f $owner.State, $owner.Pid)
    }
    if ($launch -and ($owner.State -ne 'owned' -or $owner.Pid -ne [int]$launch.pid)) {
        if (Test-CachedProcessIdentity ([int]$launch.pid) $launch) {
            $result = Stop-OwnedProcessSafe ([int]$launch.pid) $launch
            Write-ServiceLog ('CONTROL launcher stop pid={0} result={1}' -f $launch.pid, $result)
        }
    }
    $after = Get-ControlOwnership
    Write-ServiceLog ('CONTROL listener after stop: ownership={0} pid={1}' -f $after.State, $after.Pid)
    $retained = Test-ControlRetainedLive
    if ($after.State -eq 'absent' -and -not $retained.Live) { $script:controlListenIdentity = $null }
    $launchGone = $false
    if ($retained.HasHandle) {
        # The exact retained handle wins over cached identity state.
        $launchGone = -not $retained.Live
        if (-not $launchGone -and $launch) {
            $cachedState = Get-CachedProcessIdentityState ([int]$launch.pid) $launch
            Write-ServiceLog ('CONTROL retained launch live; identity={0} ownership={1}; keeping handle' -f $cachedState, $after.State)
        }
    } elseif ($launch) {
        $launchGone = ((Get-CachedProcessIdentityState ([int]$launch.pid) $launch) -in @('gone','mismatch'))
    } else { $launchGone = $true }
    if ($launchGone) {
        $script:controlLaunchIdentity = $null
        if ($script:controlProc) {
            try { $script:controlProc.Dispose() } catch { }
            $script:controlProc = $null
        }
    }
}

function Invoke-ExitHarness {
    # Exit Harness: one handler for the tray item and the web control request.
    # It stops the managed server, disposes the tray and ends the supervisor.
    param([string]$Reason = 'menu_exit')
    $script:desiredRunning = $false
    $script:exitReason = $Reason
    $script:exitRequested = $true
    try { Stop-HarnessServer $Reason } catch { }
    try { $null = Save-UnifiedState } catch { }
    if ($script:tray) {
        try { $script:tray.Visible = $false } catch { }
        try { $script:tray.Dispose() } catch { }
    }
    Write-TrayLog ('EXIT by ' + $Reason)
    $appType = 'System.Windows.Forms.Application' -as [type]
    if ($appType) {
        try { [System.Windows.Forms.Application]::Exit() } catch { }
    }
}

function Start-McpProbeIfDue {
    if ($script:mcpProc) { return }
    $now = Get-Date
    if (($now - $script:lastMcpProbeAt).TotalSeconds -lt $McpProbeSeconds) { return }
    $script:lastMcpProbeAt = $now
    if (-not (Test-Path -LiteralPath $Probe -PathType Leaf)) {
        Write-ServiceLog 'MCP probe missing'
        return
    }
    if (-not (Test-Path -LiteralPath $PyExe -PathType Leaf)) {
        Write-ServiceLog ('MCP probe python missing: {0}' -f $PyExe)
        return
    }
    try {
        $psi = New-Object System.Diagnostics.ProcessStartInfo
        $psi.FileName = $PyExe
        $psi.Arguments = ('"{0}"' -f $Probe)
        $psi.WorkingDirectory = $Repo
        $psi.UseShellExecute = $false
        $psi.CreateNoWindow = $true
        $psi.RedirectStandardOutput = $true
        $psi.RedirectStandardError = $true
        $p = New-Object System.Diagnostics.Process
        $p.StartInfo = $psi
        if (-not $p.Start()) {
            Write-ServiceLog 'MCP probe error=process did not start'
            return
        }
        $script:mcpProc = $p
        $script:mcpProcStartedAt = $now
    } catch {
        Write-ServiceLog ('MCP probe error={0}' -f $_.Exception.Message)
    }
}

function Complete-McpProbeIfDone {
    if (-not $script:mcpProc) { return }
    $p = $script:mcpProc
    if (-not $p.HasExited) {
        if ($script:mcpProcStartedAt -and (((Get-Date) - $script:mcpProcStartedAt).TotalSeconds -gt 60)) {
            try { $p.Kill() } catch { }
            try { $p.Dispose() } catch { }
            $script:mcpProc = $null
            $script:mcpOk = $false
            $script:mcpTools = 0
            $script:mcpAt = (Get-Date).ToUniversalTime().ToString('o')
            Write-ServiceLog 'MCP probe FAIL timeout=60s'
        }
        return
    }
    try {
        $raw = $p.StandardOutput.ReadToEnd()
        $err = $p.StandardError.ReadToEnd()
        $line = ($raw -split "`n" | Where-Object { $_.Trim().StartsWith('{') } | Select-Object -Last 1)
        if (-not $line) {
            $script:mcpOk = $false
            $script:mcpTools = 0
            Write-ServiceLog ('MCP probe no-json output={0}' -f (($raw + ' ' + $err).Trim()))
        } else {
            $res = $line | ConvertFrom-Json
            if ($res -and $res.ok) {
                $script:mcpOk = $true
                $script:mcpTools = [int]$res.tools
                Write-ServiceLog ('MCP probe ok version={0} tools={1} ms={2}' -f $res.version, $res.tools, $res.ms)
            } else {
                $script:mcpOk = $false
                $script:mcpTools = 0
                Write-ServiceLog 'MCP probe FAIL (client spawns its own server; no daemon to restart)'
            }
        }
    } catch {
        Write-ServiceLog ('MCP probe error={0}' -f $_.Exception.Message)
        $script:mcpOk = $false
        $script:mcpTools = 0
    } finally {
        $script:mcpAt = (Get-Date).ToUniversalTime().ToString('o')
        try { $p.Dispose() } catch { }
        $script:mcpProc = $null
    }
}

function Update-GuiHealth {
    param([int]$TimeoutMs = 0)
    $now = Get-Date
    if (-not $script:verifyProbe) {
        $due = (-not $script:guiVerified) -or (($now - $script:lastHealthCheckAt).TotalSeconds -ge 5)
        if ($due) {
            $script:verifyProbe = New-VerifyProbe -TimeoutMs $TimeoutMs
            $script:lastHealthCheckAt = $now
        }
    }
    if (-not $script:verifyProbe) {
        return $script:lastVerifyResult
    }
    $wasVerified = [bool]$script:guiVerified
    $res = Step-VerifyProbe $script:verifyProbe
    if ($res -and $res.done) {
        $elapsedMs = [int]$script:verifyProbe.Started.ElapsedMilliseconds
        $script:verifyProbe = $null
        if ($res.healthy) {
            $script:verifyFailureStreak = 0
            $script:lastVerifyResult = $res
            if ($res.reason -ne $script:lastVerifyReason -or $res.healthy -ne $script:lastVerifyHealthy) {
                Write-ServiceLog ('VERIFY healthy={0} pid={1} reason={2} commit={3} version={4} ms={5}' -f $res.healthy, $res.pid, $res.reason, $res.commit, $res.version, $elapsedMs)
                $script:lastVerifyReason = $res.reason
                $script:lastVerifyHealthy = $res.healthy
            }
            return $res
        }
        $script:verifyFailureStreak++
        $threshold = [math]::Max(1, $HealthFailureThreshold)
        $transient = ($res.reason -eq 'timeout' -or $res.reason -eq 'api_status_not_ok' -or $res.reason -eq 'incomplete_response' -or $res.reason -like 'api_status_5*' -or $res.reason -like '*timeout*')
        if ($wasVerified -and $transient -and $script:verifyFailureStreak -lt $threshold) {
            # A single slow/5xx probe under load is not a health transition.
            $script:guiVerified = $true
            Write-ServiceLog ('VERIFY transient_failure pid={0} reason={1} streak={2} threshold={3} action=keep_verified ms={4} stage={5}' -f $res.pid, $res.reason, $script:verifyFailureStreak, $threshold, $elapsedMs, [string]$res.stage)
            if ($script:lastVerifyResult) { return $script:lastVerifyResult }
            return $res
        }
        $script:lastVerifyResult = $res
        if ($res.reason -ne $script:lastVerifyReason -or $res.healthy -ne $script:lastVerifyHealthy) {
            Write-ServiceLog ('VERIFY healthy={0} pid={1} reason={2} commit={3} version={4} stage={5} ms={6}' -f $res.healthy, $res.pid, $res.reason, $res.commit, $res.version, [string]$res.stage, $elapsedMs)
            $script:lastVerifyReason = $res.reason
            $script:lastVerifyHealthy = $res.healthy
        }
        return $res
    }
    if ($script:lastVerifyResult) { return $script:lastVerifyResult }
    return $res
}

function Invoke-SupervisorCycle {
    $now = Get-Date
    $null = Ensure-ControlEndpoint
    $portUp = Test-GuiAlive
    $vr = Update-GuiHealth -TimeoutMs $ProbeTimeoutMs
    if ($SimulateStallMs -gt 0 -and -not $script:simulateStallDone) {
        # Test-only: simulate a delayed timer tick while a probe is in flight.
        $script:simulateStallDone = $true
        Start-Sleep -Milliseconds $SimulateStallMs
    }
    $healthy = [bool]($vr -and $vr.done -and $vr.healthy -and $script:guiVerified)
    $verifiedPid = 0
    if ($healthy) { $verifiedPid = [int]$vr.pid }
    $successorGeneration = ''
    if ($healthy -and $verifiedPid -gt 0) {
        $successorState = Get-ActiveRunState -CurrentPid $verifiedPid
        if ($successorState -and $successorState.Generation) { $successorGeneration = [string]$successorState.Generation }
    }
    Resolve-DrainHold -Healthy $healthy -VerifiedPid $verifiedPid -SuccessorGeneration $successorGeneration

    if ($script:recycle) {
        if ($healthy -and $verifiedPid -gt 0 -and $verifiedPid -ne $script:recycle.OldPid) {
            $script:recycle.Watch.Stop()
            $ms = [int]$script:recycle.Watch.ElapsedMilliseconds
            Write-ServiceLog ('BOUND recycle pid={0} listen_pid={1} port={2} ms={3} page=verified commit={4} version={5} api=ok action=recovered' -f $script:recycle.OldPid, $verifiedPid, $Port, $ms, $vr.commit, $vr.version)
            $script:lastBoundAction = 'recycled'
            $script:lastBoundReason = 'recovered'
            $script:lastDrainMs = $ms
            $script:recycle = $null
            $released = Complete-DrainHold 'recycle_verified' $verifiedPid ([string]$successorGeneration) -RequireSuccessor
            if (-not $released) {
                Write-ServiceLog ('DRAINHOLD carry reason=recycle_verified pid={0} successor={1} detail=release_not_confirmed' -f $script:drainPid, $verifiedPid)
            }
            $null = Save-UnifiedState
        } elseif ($script:recycle.Watch.ElapsedMilliseconds -ge $script:recycle.DeadlineMs) {
            $script:recycle.Watch.Stop()
            Write-ServiceLog ('BOUND recycle pid={0} listen_pid={1} port={2} ms={3} page=unverified reason={4} action=recovery_timeout' -f $script:recycle.OldPid, $verifiedPid, $Port, [int]$script:recycle.Watch.ElapsedMilliseconds, [string]$vr.reason)
            $script:lastBoundAction = 'recycle_pending'
            $script:recycle = $null
            $hold = Read-DrainHold
            if ($null -ne $hold) {
                Write-DrainAudit 'carry' 'recycle_deadline_unresolved' $hold $verifiedPid ([string]$successorGeneration) 'admission_remains_held'
            } else {
                Write-ServiceLog ('DRAINHOLD carry reason=recycle_deadline_unresolved pid={0} detail=hold_missing' -f $script:drainPid)
            }
        }
    }

    if ($script:pendingStartAt) {
        if ($healthy -and $verifiedPid -gt 0) {
            $script:starts++
            $listenPid = $verifiedPid
            $wsMb = Get-WorkingSetMb $listenPid
            Write-ServiceLog ('START gui launch_pid={0} listen_pid={1} port={2} ws={3}MB reason={4} log={5} window=none verified=true commit={6} version={7}' -f $script:launchPid, $listenPid, $Port, $wsMb, $script:pendingStartReason, (Split-Path $ServeLog -Leaf), $vr.commit, $vr.version)
            $script:pendingStartAt = $null
            $script:pendingStartReason = ''
            $script:lastAutoStartAttempt = Get-Date
            $script:lastMcpProbeAt = [DateTime]::MinValue
            $script:lastSupervisorCycle = [DateTime]::MinValue
            $null = Save-UnifiedState
        } else {
            $elapsed = ($now - $script:pendingStartAt).TotalSeconds
            $exited = $false
            if ($script:serverProcess) {
                try { $exited = $script:serverProcess.HasExited } catch { $exited = $true }
            }
            if ($exited -and $elapsed -gt 1.0) {
                $code = 'unknown'
                try { $code = $script:serverProcess.ExitCode } catch { }
                Write-ServiceLog ('FAIL start pid={0} exited={1} reason={2} log={3}' -f $script:launchPid, $code, $script:pendingStartReason, (Split-Path $ServeLog -Leaf))
                $script:serverProcess = $null
                $script:ownedLaunchPid = 0
                $script:ownedLaunchIdentity = $null
                $script:ownedGuiPid = 0
                $script:ownedListenIdentity = $null
                $script:pendingStartAt = $null
                $script:pendingStartReason = ''
                $script:lastAutoStartAttempt = Get-Date
            } elseif ($elapsed -gt 30) {
                Write-ServiceLog ('FAIL start pid={0} port={1} not up after 30s reason={2}' -f $script:launchPid, $Port, $script:pendingStartReason)
                try { if ($script:serverProcess -and -not $script:serverProcess.HasExited) { Stop-Process -Id $script:serverProcess.Id -Force -ErrorAction SilentlyContinue } } catch { }
                $script:serverProcess = $null
                $script:ownedLaunchPid = 0
                $script:ownedLaunchIdentity = $null
                $script:ownedGuiPid = 0
                $script:ownedListenIdentity = $null
                $script:pendingStartAt = $null
                $script:pendingStartReason = ''
                $script:lastAutoStartAttempt = Get-Date
            }
        }
    } elseif (-not $portUp) {
        if ($script:desiredRunning -and (($now - $script:lastAutoStartAttempt).TotalSeconds -ge 5)) {
            Start-HarnessServer 'gui_down' | Out-Null
        }
    }

    if (($now - $script:lastSupervisorCycle).TotalSeconds -ge $CycleSeconds -and ($vr -and $vr.done)) {
        $script:lastSupervisorCycle = $now
        $script:cycle++
        $guiPid = Get-GuiPid
        $ownedNow = ($guiPid -gt 0 -and $null -ne (Get-OwnedListenerIdentity $guiPid))
        if ($guiPid -gt 0 -and -not $ownedNow) {
            $script:guiVerified = $false
            $script:mcpOk = $false
            $script:mcpTools = 0
            Write-ServiceLog ('BOUND foreign pid={0} port={1} owned=false action=none healthy=false' -f $guiPid, $Port)
        } elseif ($guiPid -gt 0 -and $ownedNow) {
            $wsMb = Get-WorkingSetMb $guiPid
            $b = Get-BoundMb
            $hardRss = Get-HardRssLimit $b.Bound
            $critFree = Get-CriticalFreeLimit
            $script:hardRssLimitMb = $hardRss
            $script:criticalFreeLimitMb = $critFree
            $softOverrun = ($wsMb -gt $b.Bound)
            $criticalFree = ($b.Free -lt $critFree)
            if ($softOverrun -or $criticalFree) {
                if ($softOverrun) { $script:overrunStreak++ }
                $runState = Get-ActiveRunState -CurrentPid $guiPid
                $activeRuns = [int]$runState.Count
                $activeIds = @($runState.RunIds)
                if ($runState.Unknown) { $activeRuns = 0; $activeIds = @() }
                if ($script:draining -and $script:drainPid -eq $guiPid -and $script:drainActiveCount -gt 0 -and $runState.Status -eq 'stale' -and $runState.Generation -ceq $script:drainGeneration) {
                    # Once a drain has seen active runs, a stale heartbeat must not
                    # end the bounded wait early; use the remembered run IDs to the deadline.
                    $activeRuns = [int]$script:drainActiveCount
                    $activeIds = @($script:drainActiveIds)
                    $runState.Unknown = $false
                }
                $hardReasons = @()
                if ($wsMb -ge $hardRss) { $hardReasons += 'rss_ceiling' }
                if ($criticalFree) { $hardReasons += 'critical_free' }
                if ($softOverrun -and $SustainedOverrunCycles -gt 0 -and $script:overrunStreak -ge $SustainedOverrunCycles) { $hardReasons += 'sustained_overrun' }
                $pageOk = [bool]$healthy
                $forced = ($hardReasons.Count -gt 0 -or -not $pageOk)
                if ($forced) {
                    if ($hardReasons.Count -gt 0) { $why = ($hardReasons -join '+') } else { $why = 'page_unverified' }
                    $script:lastBoundReason = $why
                    if (-not $script:draining) {
                        $drainIdentity = $script:ownedListenIdentity
                        if ($null -eq $drainIdentity) { $drainIdentity = Get-OwnedListenerIdentity $guiPid }
                        $signalOk = Write-DrainSignal $guiPid $why $drainIdentity ([string]$runState.Generation)
                        if (-not $signalOk) {
                            # Fail closed: never kill runs when admissions could not be frozen.
                            $script:lastBoundAction = 'drain_write_failed'
                            Write-ServiceLog ('BOUND drain_write_failed pid={0} ws={1}MB bound={2}MB reason={3} error={4} action=keep_server' -f $guiPid, $wsMb, $b.Bound, $why, [string]$script:drainSignalError)
                        } else {
                            $activeHold = Read-DrainHold
                            if ($null -ne $activeHold) { Set-DrainHoldRuntime $activeHold }
                            $script:drainGeneration = [string]$runState.Generation
                            $script:lastDrainAt = $now.ToUniversalTime().ToString('o')
                            $script:drainActiveCount = $activeRuns
                            $script:drainActiveIds = @($activeIds)
                            Write-ServiceLog ('BOUND drain pid={0} ws={1}MB bound={2}MB active_runs={3} action=freeze_admissions reason={4}' -f $guiPid, $wsMb, $b.Bound, $activeRuns, $why)
                        }
                    }
                    if ($script:draining) {
                        $drainEpoch = ([DateTimeOffset]$script:boundDrainSince).ToUnixTimeMilliseconds() / 1000.0
                        if ($runState.Fresh -and $activeRuns -eq 0 -and $runState.Stamp -le $drainEpoch) {
                            # A zero printed before admissions froze is not proof.
                            $runState.Unknown = $true
                            $runState.Reason = 'awaiting_post_drain_marker'
                        }
                        if ($runState.Unknown) {
                            # Unknown active-run state is never read as zero: keep
                            # the server and stay unresolved (fail closed). A failed
                            # stop remains the recorded bound action until a retry
                            # stop reaches a new outcome.
                            if ($script:lastBoundAction -ne 'stop_failed') {
                                $script:lastBoundAction = 'active_runs_unknown'
                            }
                            $script:lastBoundReason = 'active_runs_unknown'
                            Write-ServiceLog ('BOUND active_runs_unknown pid={0} ws={1}MB bound={2}MB status={3} reason={4} action=keep_server' -f $guiPid, $wsMb, $b.Bound, $runState.Status, $why)
                            $doRecycle = $false
                        } else {
                        if ($runState.Fresh -and $activeRuns -gt 0) {
                            $script:drainGeneration = $runState.Generation
                            $script:drainActiveCount = $activeRuns
                            $script:drainActiveIds = @($activeIds)
                        }
                        $doRecycle = $false
                        if ($script:boundDrainSince -eq [DateTime]::MinValue -or (($now - $script:boundDrainSince).TotalSeconds -lt $script:boundDrainMaxSeconds)) {
                            if ($activeRuns -gt 0) {
                                # #1199: let an in-flight run finish; the wait is bounded.
                                Write-ServiceLog ('BOUND drain pid={0} ws={1}MB bound={2}MB active_runs={3} action=wait' -f $guiPid, $wsMb, $b.Bound, $activeRuns)
                            } else {
                                $doRecycle = $true
                            }
                        } else {
                            $runIds = if ($activeIds.Count -gt 0) { $activeIds } else { Get-ActiveRunIds -CurrentPid $guiPid }
                            if ($activeRuns -gt 0) {
                                $recordedOk = Write-DrainTimeoutRecord $guiPid $activeRuns $runIds $why
                                if (-not $recordedOk) {
                                    # Durable record failed: keep the page and active runs,
                                    # then retry on the next cycle instead of claiming a record.
                                    $script:lastBoundAction = 'drain_timeout_write_failed'
                                    Write-ServiceLog ('BOUND drain_timeout_write_failed pid={0} ws={1}MB bound={2}MB active_runs={3} elapsed={4}s error={5} action=retry' -f $guiPid, $wsMb, $b.Bound, $activeRuns, [int](($now - $script:boundDrainSince).TotalSeconds), [string]$script:drainRecordError)
                                    $doRecycle = $false
                                } else {
                                    $script:lastDrainRecorded = $activeRuns
                                    Write-ServiceLog ('BOUND drain pid={0} ws={1}MB bound={2}MB active_runs={3} elapsed={4}s action=restart_timeout recorded={5}' -f $guiPid, $wsMb, $b.Bound, $activeRuns, [int](($now - $script:boundDrainSince).TotalSeconds), $script:lastDrainRecorded)
                                    $doRecycle = $true
                                }
                            } else {
                                Write-ServiceLog ('BOUND drain pid={0} ws={1}MB bound={2}MB active_runs={3} elapsed={4}s action=restart_timeout recorded={5}' -f $guiPid, $wsMb, $b.Bound, $activeRuns, [int](($now - $script:boundDrainSince).TotalSeconds), $script:lastDrainRecorded)
                                $doRecycle = $true
                            }
                        }
                        }
                    }
                    if ($doRecycle) {
                        $stopReason = ('memory_bound ws={0}MB bound={1}MB reason={2}' -f $wsMb, $b.Bound, $why)
                        $deferRelease = [bool]$script:desiredRunning
                        $stopOk = Stop-HarnessServer $stopReason -DeferDrainRelease:$deferRelease
                        if (-not $stopOk) {
                            $script:lastBoundAction = 'stop_failed'
                            # Keep the drain signal and the drain state until the
                            # failed stop is resolved: admission stays explicitly
                            # closed across the unresolved failure and any restart.
                            Write-ServiceLog ('BOUND stop_failed pid={0} ws={1}MB bound={2}MB action=stop_failed healthy={3} result={4}' -f $guiPid, $wsMb, $b.Bound, $script:guiVerified, $script:lastStopResult)
                            $null = Save-UnifiedState
                        } else {
                            # A forced stop can be refused (for example when the
                            # drain hold cannot be written). Record and log the
                            # recycle only after the stop actually acted.
                            $script:lastOverrunAt = (Get-Date).ToUniversalTime().ToString('o')
                            $script:lastOverrunWsMb = $wsMb
                            $script:lastOverrunBoundMb = $b.Bound
                            $script:boundBreaches++
                            $script:lastBoundAction = 'recycle'
                            if ($script:boundDrainSince -ne [DateTime]::MinValue) {
                                $script:lastDrainMs = [int](($now - $script:boundDrainSince).TotalSeconds * 1000)
                            }
                            Write-ServiceLog ('BOUND hard pid={0} ws={1}MB bound={2}MB hard_rss={3}MB free={4}MB critical_free={5}MB streak={6} reason={7} page_verified={8} action=recycle' -f $guiPid, $wsMb, $b.Bound, $hardRss, $b.Free, $critFree, $script:overrunStreak, $why, $pageOk)
                            $script:overrunStreak = 0
                            if ($script:desiredRunning) {
                                $launched = Start-HarnessServer 'memory_bound'
                                if ($launched) {
                                    $script:recycle = [pscustomobject]@{
                                        OldPid = $guiPid
                                        Watch = [System.Diagnostics.Stopwatch]::StartNew()
                                        DeadlineMs = ([math]::Max(1, $RecycleDeadlineSeconds) * 1000)
                                    }
                                    $script:lastBoundAction = 'recycle_pending'
                                    Write-ServiceLog ('BOUND recycle pid={0} launched_pid={1} port={2} action=waiting_verified deadline_ms={3}' -f $guiPid, $script:launchPid, $Port, $script:recycle.DeadlineMs)
                                } else {
                                    $script:lastBoundAction = 'recycle_pending'
                                    Write-ServiceLog ('BOUND recycle pid={0} listen_pid={1} port={2} action=launch_skipped' -f $guiPid, (Get-GuiPid), $Port)
                                }
                            } else {
                                $script:lastBoundAction = 'recycled'
                            }
                        }
                    }
                } else {
                    # Soft healthy cap: a verified page keeps serving and records
                    # the overrun. Stricter limits above still force a recycle.
                    $script:overruns++
                    $script:lastOverrunAt = (Get-Date).ToUniversalTime().ToString('o')
                    $script:lastOverrunWsMb = $wsMb
                    $script:lastOverrunBoundMb = $b.Bound
                    $script:lastBoundReason = 'soft_bound'
                    $script:lastBoundAction = 'keep_serving'
                    Write-ServiceLog ('BOUND overrun pid={0} ws={1}MB bound={2}MB free={3}MB total={4}MB page=200 action=keep_serving overruns={5} streak={6}' -f $guiPid, $wsMb, $b.Bound, $b.Free, $b.Total, $script:overruns, $script:overrunStreak)
                    $null = Save-UnifiedState
                }
            } else {
                $script:overrunStreak = 0
            }
        } elseif ($guiPid -eq 0) {
            $script:overrunStreak = 0
        }
        if ($healthy -and $verifiedPid -gt 0) {
            $commit = [string]$vr.commit
            if ($commit) {
                if (-not $script:lastCommit) {
                    $script:lastCommit = $commit
                    $script:codeFirstSeen = (Get-Date).ToUniversalTime().ToString('o')
                    Write-ServiceLog ('CODE served={0} first_observation' -f $commit)
                } elseif ($commit -ne $script:lastCommit) {
                    Write-ServiceLog ('CODE served={0} previous={1} changed=true note=restart-after-checkout-change' -f $commit, $script:lastCommit)
                    $script:codeChangedAt = (Get-Date).ToUniversalTime().ToString('o')
                    $script:lastCommit = $commit
                    $script:codeFirstSeen = $script:codeChangedAt
                }
            }
        }
        if ($healthy -and $script:desiredRunning) { Start-McpProbeIfDue }
    }

    Complete-McpProbeIfDone

    $lastSave = $script:lastStateSave
    if (($now - $lastSave).TotalSeconds -ge 5 -and ($now - $script:lastStateAttempt).TotalSeconds -ge 1) {
        $null = Save-UnifiedState
    }
}

Write-ServiceLog ('SUPERVISOR up pid={0} repo={1} port={2} unified=true' -f $PID, $Repo, $Port)

if ($RunForSeconds -gt 0) {
    # Headless supervisor exercise for tests: start the server, run cycles, stop
    # it cleanly. The real service adds the tray message loop below.
    Start-ControlEndpoint | Out-Null
    Start-HarnessServer 'startup' | Out-Null
    $deadline = (Get-Date).AddSeconds($RunForSeconds)
    while (((Get-Date) -lt $deadline) -and (-not $script:exitRequested)) {
        Invoke-ControlRequest
        if ($script:exitRequested) { break }
        Invoke-SupervisorCycle
        Start-Sleep -Milliseconds 200
    }
    $exitReason = 'test_end'
    if ($script:exitReason) { $exitReason = $script:exitReason }
    $script:desiredRunning = $false
    if ($script:exitRequested) { Start-Sleep -Milliseconds 200 }
    Stop-ControlEndpoint
    if (-not $script:exitRequested) {
        Stop-HarnessServer $exitReason
        $null = Save-UnifiedState
    }
    Write-ServiceLog ('SUPERVISOR exit pid={0} reason={1}' -f $PID, $exitReason)
    exit 0
}

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

function New-Icon([bool]$gui, [bool]$mcp, [bool]$cli) {
    $bitmap = New-Object System.Drawing.Bitmap 32, 32
    $graphics = [System.Drawing.Graphics]::FromImage($bitmap)
    $graphics.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
    $graphics.Clear([System.Drawing.Color]::Transparent)
    $green = [System.Drawing.Color]::FromArgb(46, 160, 67)
    $red = [System.Drawing.Color]::FromArgb(200, 40, 40)
    $brushGreen = New-Object System.Drawing.SolidBrush $green
    $brushRed = New-Object System.Drawing.SolidBrush $red
    $pairs = @(@(2, $gui), @(12, $mcp), @(22, $cli))
    foreach ($pair in $pairs) {
        $brush = if ($pair[1]) { $brushGreen } else { $brushRed }
        $graphics.FillEllipse($brush, [int]$pair[0], 6, 9, 20)
    }
    $graphics.Dispose()
    $handle = $bitmap.GetHicon()
    $icon = [System.Drawing.Icon]::FromHandle($handle)
    $bitmap.Dispose()
    return $icon
}

$menu = New-Object System.Windows.Forms.ContextMenuStrip
$itemState = $menu.Items.Add('Harness: unknown')
$itemAddr = $menu.Items.Add("Address: 127.0.0.1:$Port")
$itemGui = $menu.Items.Add('GUI: unknown')
$itemMcp = $menu.Items.Add('MCP: unknown')
$itemCli = $menu.Items.Add('CLI: unknown')
$itemSupervisor = $menu.Items.Add('Supervisor: unknown')
$itemCommit = $menu.Items.Add('Commit: -')
foreach ($item in @($itemState, $itemAddr, $itemGui, $itemMcp, $itemCli, $itemSupervisor, $itemCommit)) {
    $item.Enabled = $false
}
$menu.Items.Add('-') | Out-Null
$itemOpen = $menu.Items.Add('Open Harness GUI')
$itemStart = $menu.Items.Add('Start Harness')
$itemStop = $menu.Items.Add('Stop Harness')
$itemRestart = $menu.Items.Add('Restart Harness')
$menu.Items.Add('-') | Out-Null
$itemExit = $menu.Items.Add('Exit Harness')

$tray = New-Object System.Windows.Forms.NotifyIcon
$script:tray = $tray
$tray.ContextMenuStrip = $menu
$tray.Icon = New-Icon $false $false $false

$script:busy = $false
$script:lastKey = ''
$script:paint = {
    $snapshot = Get-Snapshot -TimeoutMs 400
    $key = '{0}|{1}|{2}|{3}|{4}|{5}|{6}' -f $snapshot.gui, $snapshot.mcp, $snapshot.cli,
        $snapshot.supervisor, $snapshot.commit, $snapshot.state_fresh, $script:busy
    if ($key -eq $script:lastKey) { return }
    $script:lastKey = $key
    $stateText = if ($snapshot.running) { 'running' } else { 'stopped' }
    $plain = { param($ok) if ($ok) { 'on (green)' } else { 'off (red)' } }
    $itemState.Text = 'Harness: ' + $stateText
    $itemGui.Text = 'GUI: ' + (& $plain $snapshot.gui)
    $itemMcp.Text = 'MCP: ' + (& $plain $snapshot.mcp) + ' - ' + $snapshot.tools + ' tools'
    $itemCli.Text = 'CLI: ' + (& $plain $snapshot.cli)
    $itemSupervisor.Text = 'Supervisor: ' + (& $plain $snapshot.supervisor)
    $commitText = if ($snapshot.commit) { $snapshot.commit } else { '-' }
    $itemCommit.Text = 'Commit: ' + $commitText
    $itemStart.Enabled = (-not $script:busy) -and (-not $snapshot.running)
    $itemStop.Enabled = (-not $script:busy) -and [bool]$snapshot.running
    $itemRestart.Enabled = (-not $script:busy) -and [bool]$snapshot.running
    $itemOpen.Enabled = -not $script:busy
    $itemExit.Enabled = -not $script:busy
    $tray.Text = ('Harness {0} | 127.0.0.1:{1} | GUI {2} MCP {3} CLI {4}' -f `
        $stateText,
        $Port,
        (& { param($ok) if ($ok) { 'on' } else { 'off' } } $snapshot.gui),
        (& { param($ok) if ($ok) { 'on' } else { 'off' } } $snapshot.mcp),
        (& { param($ok) if ($ok) { 'on' } else { 'off' } } $snapshot.cli))
    $tray.Icon = New-Icon $snapshot.gui $snapshot.mcp $snapshot.cli
    Write-TrayLog ('STATE running={0} gui={1} mcp={2} cli={3} tools={4} supervisor={5} commit={6} fresh={7}' -f `
        $snapshot.running, $snapshot.gui, $snapshot.mcp, $snapshot.cli,
        $snapshot.tools, $snapshot.supervisor, $snapshot.commit, $snapshot.state_fresh)
}

$openAction = {
    try {
        Invoke-OpenGui 'menu'
    } catch {
        Write-TrayLog ('OPEN failed: ' + $_.Exception.Message)
    }
}
$itemOpen.add_Click($openAction)
$tray.add_DoubleClick($openAction)

$itemStart.add_Click({
    if ($script:busy) { return }
    $script:busy = $true
    try {
        $itemStart.Text = 'Starting Harness...'
        [System.Windows.Forms.Application]::DoEvents()
        $script:desiredRunning = $true
        $script:lastAutoStartAttempt = [DateTime]::MinValue
        $started = $false
        if (-not (Test-GuiPort -TimeoutMs 400) -and -not $script:pendingStartAt) {
            $started = Start-HarnessServer 'menu_start'
        }
        $null = Save-UnifiedState
        Write-TrayLog ('START action ok=true requested=menu_start launched={0}' -f [bool]$started)
    } finally {
        $itemStart.Text = 'Start Harness'
        $script:busy = $false
        $script:lastKey = ''
        try { & $script:paint } catch { }
    }
})

$itemStop.add_Click({
    if ($script:busy) { return }
    $script:busy = $true
    try {
        $itemStop.Text = 'Stopping Harness...'
        [System.Windows.Forms.Application]::DoEvents()
        $script:desiredRunning = $false
        $watch = [System.Diagnostics.Stopwatch]::StartNew()
        $ok = Stop-HarnessServer 'menu_stop'
        $null = Save-UnifiedState
        $watch.Stop()
        Write-TrayLog ('STOP action ok={0} ms={1} reason=menu_stop result={2}' -f [bool]$ok, [int]$watch.ElapsedMilliseconds, $script:lastStopResult)
    } finally {
        $itemStop.Text = 'Stop Harness'
        $script:busy = $false
        $script:lastKey = ''
        try { & $script:paint } catch { }
    }
})

$itemRestart.add_Click({
    if ($script:busy) { return }
    $script:busy = $true
    try {
        $itemRestart.Text = 'Restarting Harness...'
        [System.Windows.Forms.Application]::DoEvents()
        $script:desiredRunning = $true
        $watch = [System.Diagnostics.Stopwatch]::StartNew()
        $ok = Stop-HarnessServer 'menu_restart' -DeferDrainRelease
        $script:lastAutoStartAttempt = [DateTime]::MinValue
        if ($ok) { Start-HarnessServer 'menu_restart' | Out-Null }
        $null = Save-UnifiedState
        $watch.Stop()
        Write-TrayLog ('RESTART action ok={0} ms={1} reason=menu_restart result={2}' -f [bool]$ok, [int]$watch.ElapsedMilliseconds, $script:lastStopResult)
    } finally {
        $itemRestart.Text = 'Restart Harness'
        $script:busy = $false
        $script:lastKey = ''
        try { & $script:paint } catch { }
    }
})

$itemExit.add_Click({
    Invoke-ExitHarness 'menu_exit'
})

$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = 250
$script:lastPaintAt = [DateTime]::MinValue
$timer.add_Tick({
    try {
        Invoke-ControlRequest
        if ($script:exitRequested) { return }
        Invoke-SupervisorCycle
        $now = Get-Date
        if (($now - $script:lastPaintAt).TotalSeconds -ge 2) {
            $script:lastPaintAt = $now
            & $script:paint
        }
    } catch {
        Write-TrayLog ('tick error: ' + $_.Exception.Message)
    }
})
$timer.Start()

Start-ControlEndpoint | Out-Null
Start-HarnessServer 'startup' | Out-Null
Invoke-SupervisorCycle
$null = Save-UnifiedState
Write-TrayLog ('TRAY up pid={0} port={1} repo={2} unified=true' -f $PID, $Port, $Repo)
$tray.Text = 'Harness: starting'
$tray.Visible = $true
& $script:paint
[System.Windows.Forms.Application]::Run()
if ($script:exitRequested) { Start-Sleep -Milliseconds 200 }
Stop-ControlEndpoint
if ($script:exitRequested) {
    Write-ServiceLog ('SUPERVISOR exit pid={0} reason={1}' -f $PID, $script:exitReason)
    try { Stop-HarnessServer $script:exitReason } catch { }
    try { $null = Save-UnifiedState } catch { }
}
