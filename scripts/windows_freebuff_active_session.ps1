param([Parameter(Mandatory)][long]$Window, [string]$Project,
      [long]$ComposerRenderer, [int]$ScreenX, [int]$ScreenY)

$ErrorActionPreference = 'Stop'

if ($ComposerRenderer) {
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
    Add-Type -AssemblyName Accessibility
    Add-Type -ReferencedAssemblies Accessibility -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
using Accessibility;

public static class FreeBuffComposer
{
    private const uint ObjectIdClient = unchecked((uint)-4);
    private const int Self = 0;
    private const int TextRole = 0x2A;
    private const int Focusable = 0x100000;
    private const int Focused = 0x4;
    private const int Unavailable = 0x1 | 0x40 | 0x8000 | 0x10000;
    private const int Editable = 0x8;
    private const int QueryServiceSlot = 3;
    // Slots defined by IAccessible2's IDL after the inherited IAccessible methods.
    private const int StatesSlot = 35;
    private const int UniqueIdSlot = 41;
    private const int WindowHandleSlot = 42;

    [DllImport("oleacc.dll")]
    private static extern int AccessibleObjectFromWindow(IntPtr window, uint objectId,
        ref Guid iid, [MarshalAs(UnmanagedType.Interface)] out IAccessible accessible);

    [DllImport("user32.dll")]
    private static extern IntPtr SetThreadDpiAwarenessContext(IntPtr context);

    [DllImport("user32.dll")]
    private static extern IntPtr GetAncestor(IntPtr window, uint flags);

    [UnmanagedFunctionPointer(CallingConvention.StdCall)]
    private delegate int QueryService(IntPtr self, ref Guid service, ref Guid iid, out IntPtr result);

    [UnmanagedFunctionPointer(CallingConvention.StdCall)]
    private delegate int GetInt(IntPtr self, out int value);

    [UnmanagedFunctionPointer(CallingConvention.StdCall)]
    private delegate int GetHandle(IntPtr self, out IntPtr value);

    private static T Method<T>(IntPtr handle, int slot) where T : class
    {
        IntPtr table = Marshal.ReadIntPtr(handle);
        IntPtr function = Marshal.ReadIntPtr(table, slot * IntPtr.Size);
        return Marshal.GetDelegateForFunctionPointer(function, typeof(T)) as T;
    }

    private static int EditorId(IAccessible element, IntPtr renderer)
    {
        Guid serviceProvider = new Guid("6D5140C1-7436-11CE-8034-00AA006009FA");
        Guid accessible2 = new Guid("E89F726E-C4F4-4C19-BB19-B647D7FA8478");
        Guid service = typeof(IAccessible).GUID;
        IntPtr unknown = Marshal.GetIUnknownForObject(element);
        IntPtr provider;
        try {
            if (Marshal.QueryInterface(unknown, ref serviceProvider, out provider) != 0)
                return 0;
        } finally {
            Marshal.Release(unknown);
        }

        IntPtr advanced;
        try {
            if (Method<QueryService>(provider, QueryServiceSlot)(
                    provider, ref service, ref accessible2, out advanced) != 0)
                return 0;
        } finally {
            Marshal.Release(provider);
        }

        try {
            int state, id;
            IntPtr window;
            if (Method<GetInt>(advanced, StatesSlot)(advanced, out state) != 0 ||
                    (state & Editable) == 0 ||
                    Method<GetHandle>(advanced, WindowHandleSlot)(advanced, out window) != 0 ||
                    window != renderer ||
                    Method<GetInt>(advanced, UniqueIdSlot)(advanced, out id) != 0)
                return 0;
            return id;
        } finally {
            Marshal.Release(advanced);
        }
    }

    public sealed class Reading
    {
        public string value;
        public string editor;
        public bool focused;
    }

    public static Reading Read(IntPtr window, IntPtr renderer, int x, int y)
    {
        SetThreadDpiAwarenessContext(new IntPtr(-4));
        if (GetAncestor(renderer, 2) != window)
            return null;

        Guid iid = typeof(IAccessible).GUID;
        IAccessible root;
        if (AccessibleObjectFromWindow(renderer, ObjectIdClient, ref iid, out root) != 0 || root == null)
            return null;

        IAccessible hit = root;
        for (int depth = 0; depth < 32; depth++) {
            IAccessible next = hit.accHitTest(x, y) as IAccessible;
            if (next == null || Object.ReferenceEquals(hit, next))
                break;
            hit = next;
        }

        Reading reading = null;
        int ancestors = 0;
        for (IAccessible element = hit; element != null && ancestors < 32;
                element = element.accParent as IAccessible, ancestors++) {
            if (Object.ReferenceEquals(element, root))
                return reading;
            if (Convert.ToInt32(element.get_accRole(Self)) != TextRole)
                continue;
            int state = Convert.ToInt32(element.get_accState(Self));
            if ((state & Focusable) == 0 || (state & Unavailable) != 0)
                continue;
            int left, top, width, height;
            element.accLocation(out left, out top, out width, out height, Self);
            if (x < left || y < top || x >= left + width || y >= top + height)
                continue;
            int id = EditorId(element, renderer);
            if (id == 0)
                continue;
            string value = element.get_accValue(Self);
            if (reading != null || value == null)
                return null;
            reading = new Reading {value = value, editor = id.ToString(), focused = (state & Focused) != 0};
        }
        return ancestors < 32 ? reading : null;
    }
}
"@
    $reading = [FreeBuffComposer]::Read([IntPtr]$Window, [IntPtr]$ComposerRenderer, $ScreenX, $ScreenY)
    if ($null -eq $reading) { throw 'The composer has no scoped exact accessibility value at this point' }
    ConvertTo-Json -InputObject $reading -Compress
    exit 0
}

Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$root = [Windows.Automation.AutomationElement]::FromHandle([IntPtr]$Window)
$scope = [Windows.Automation.TreeScope]::Descendants
$walker = [Windows.Automation.TreeWalker]::ControlViewWalker

if ($Project) {
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
    $query = [Windows.Automation.PropertyCondition]::new(
        [Windows.Automation.AutomationElement]::NameProperty, $Project)
    $anchors = @($root.FindAll($scope, $query))
    $groups = @()
    foreach ($anchor in $anchors) {
        $parent = $anchor
        for ($depth = 0; $parent -and $depth -lt 5; $depth++) {
            $item = $parent.Current
            $children = @()
            for ($child = $walker.GetFirstChild($parent); $child; $child = $walker.GetNextSibling($child)) {
                $c = $child.Current
                $bounds = $c.BoundingRectangle
                $children += @{
                    name = $c.Name; kind = $c.ControlType.ProgrammaticName; hidden = $c.IsOffscreen
                    bounds = if ($bounds.IsEmpty) { @() } else { @($bounds.X, $bounds.Y, $bounds.Width, $bounds.Height) }
                }
                if ($children.Count -ge 100) { break }
            }
            $scroll = $null
            $scrolled = $parent.TryGetCurrentPattern(
                [Windows.Automation.ScrollPattern]::Pattern, [ref]$scroll)
            $groups += @{
                name = $item.Name; kind = $item.ControlType.ProgrammaticName; children = $children
                partial = ($children.Count -ge 100 -or ($scrolled -and $scroll.Current.VerticallyScrollable))
            }
            if ($item.ControlType -eq [Windows.Automation.ControlType]::Document) { break }
            $parent = $walker.GetParent($parent)
        }
        if ($groups.Count -ge 20) { break }
    }
    ConvertTo-Json -InputObject @{ anchors = $anchors.Count; groups = $groups } -Depth 5 -Compress
    exit 0
}
$document = [Windows.Automation.PropertyCondition]::new(
    [Windows.Automation.AutomationElement]::ControlTypeProperty,
    [Windows.Automation.ControlType]::Document)
$active = @()
foreach ($element in $root.FindAll($scope, $document)) {
    if ($element.Current.IsOffscreen) { continue }
    $pattern = $null
    if (!$element.TryGetCurrentPattern([Windows.Automation.ValuePattern]::Pattern, [ref]$pattern)) { continue }
    $url = $null
    if (![Uri]::TryCreate($pattern.Current.Value, [UriKind]::Absolute, [ref]$url)) { continue }
    if ($url.Scheme -ne 'https' -or $url.Host -notin @('freebuff.com', 'www.freebuff.com', 'app.freebuff.com')) {
        continue
    }
    # Only expose a session identifier from the active document's own route.
    # Do not read the text of links or unrelated elements. The route has two
    # declared shapes: the path form (/c/<uuid>, /chat/<uuid>,
    # /session/<uuid>) and the query form the app now publishes
    # (/?thread=<uuid>) -- the thread parameter, alone in the query, carrying
    # the same full-UUID class. No other parameter is a route.
    if ($url.AbsolutePath -match '/(?:c|chats?|sessions?)/([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})/?$') {
        $active += $Matches[1].ToLowerInvariant()
    } elseif ($url.Query -match '^\?thread=([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$') {
        $active += $Matches[1].ToLowerInvariant()
    }
}
ConvertTo-Json -InputObject @($active | Sort-Object -Unique) -Compress
