using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Net;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Windows.Automation;
using System.Windows.Forms;

internal static class ClashClickProgram
{
    [DllImport("user32.dll")] private static extern bool SetProcessDpiAwarenessContext(IntPtr value);

    [STAThread]
    private static void Main(string[] args)
    {
        int port, parentId, clashId;
        string token;
        if (args.Length != 1 || !int.TryParse(args[0], out parentId)
            || !int.TryParse(Console.ReadLine(), out port) || port < 1 || port > 65535
            || string.IsNullOrEmpty(token = Console.ReadLine())
            || !int.TryParse(Console.ReadLine(), out clashId)) return;
        try { SetProcessDpiAwarenessContext(new IntPtr(-4)); }
        catch (EntryPointNotFoundException) { }
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        using (var context = new ApplicationContext())
        using (var owner = Process.GetProcessById(parentId))
        using (var overlay = new ClickSurface(owner, port, token, context, clashId))
        {
            string installed = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "Programs", "ClashBandwidth", "ClashBandwidth.exe");
            bool installedParent = false;
            try
            {
                // Retain a handle for the life of this instance, even after the
                // OS removes the parent's PID from the process list.
                installedParent = owner.Handle != IntPtr.Zero &&
                    string.Equals(owner.MainModule.FileName, installed, StringComparison.OrdinalIgnoreCase);
            }
            catch (InvalidOperationException) { }
            catch (System.ComponentModel.Win32Exception) { }
            var uptime = Stopwatch.StartNew();
            Application.Run(context);
            // A normal quit shuts down this surface before the parent. Recover a
            // crashed parent only for the same live Clash session. Never replay a test.
            if (installedParent && owner.HasExited &&
                (uptime.Elapsed.TotalSeconds > 45 || Environment.GetEnvironmentVariable("CVR_SPEED_RECOVERY") != "1"))
            {
                try
                {
                    using (var clash = Process.GetProcessById(clashId))
                    {
                        if (clash.HasExited || !ClickSurface.IsOfficialClash(clash)) return;
                        var start = new ProcessStartInfo(installed, "background --recover-pid " + clashId) {
                            UseShellExecute = false, CreateNoWindow = true, WindowStyle = ProcessWindowStyle.Hidden,
                            WorkingDirectory = Path.GetDirectoryName(installed)
                        };
                        start.EnvironmentVariables["PYINSTALLER_RESET_ENVIRONMENT"] = "1";
                        start.EnvironmentVariables["CVR_SPEED_RECOVERY"] = "1";
                        using (Process.Start(start)) { }
                    }
                }
                catch (ArgumentException) { }
                catch (InvalidOperationException) { }
                catch (System.ComponentModel.Win32Exception) { }
            }
        }
    }
}

internal sealed class Anchor
{
    public readonly string Name;
    public readonly Rectangle Bounds;

    public Anchor(string name, Rectangle bounds) { Name = name; Bounds = bounds; }
    public bool IsGroup { get { return Name == "CVRSpeed:group"; } }
}

internal sealed class SpeedBadge
{
    public readonly string Text;
    public readonly Color Fill;
    public readonly Color Ink;
    public readonly string Detail;

    public SpeedBadge(string text, Color fill, Color ink, string detail)
    { Text = text; Fill = fill; Ink = ink; Detail = detail; }
}

internal sealed class Scan
{
    public readonly IntPtr Owner;
    public readonly List<Anchor> Anchors;
    public readonly bool Running;
    public readonly string Scope;
    public readonly string Progress;
    public readonly Dictionary<string, SpeedBadge> Badges;
    public readonly string Presentation;
    public readonly string LastUsage;
    public readonly DateTime ReadAt;

    public Scan(IntPtr owner, List<Anchor> anchors, bool running, string scope, string progress = "",
                Dictionary<string, SpeedBadge> badges = null, string presentation = "", string lastUsage = "")
    {
        Owner = owner; Anchors = anchors; Running = running; Scope = scope; Progress = progress;
        Badges = badges ?? new Dictionary<string, SpeedBadge>();
        Presentation = presentation;
        LastUsage = lastUsage;
        ReadAt = DateTime.UtcNow;
    }
}

internal sealed class ClickSurface : Form
{
    [DllImport("user32.dll")] private static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr window, out int process);
    [DllImport("user32.dll")] private static extern bool IsIconic(IntPtr window);
    [DllImport("user32.dll")] private static extern bool IsWindowVisible(IntPtr window);
    [DllImport("user32.dll")] private static extern IntPtr GetWindow(IntPtr window, uint command);
    [DllImport("user32.dll")] private static extern bool SetForegroundWindow(IntPtr window);
    [DllImport("user32.dll")] private static extern bool SetWindowPos(IntPtr window, IntPtr after,
        int x, int y, int width, int height, uint flags);
    [DllImport("user32.dll")] private static extern uint GetDpiForWindow(IntPtr window);

    private const string BadgePrefix = "CVRBadge:";
    private const int BadgeWidth = 91;
    private const int BadgeHeight = 23;
    private const int BadgeOffset = 156;
    private readonly Process parent;
    private readonly string origin;
    private readonly string token;
    private readonly ApplicationContext context;
    private readonly System.Windows.Forms.Timer timer;
    private readonly int clashId;
    private IntPtr clash;
    private long nextLookup;
    private volatile Scan latest;
    private Scan shown;
    private int scanning;
    private long scanStarted;
    private Anchor pressed;
    private Rectangle placement;
    private readonly Font label = new Font("Microsoft YaHei UI", 14, FontStyle.Regular, GraphicsUnit.Pixel);
    private readonly HoverHint hint = new HoverHint();
    private Anchor hovered;
    private long hoverStarted;
    private string hintText;

    public ClickSurface(Process parent, int port, string token, ApplicationContext context, int clashId = 0)
    {
        this.parent = parent;
        this.clashId = clashId;
        this.origin = "http://127.0.0.1:" + port;
        this.token = token;
        this.context = context;
        Text = "Clash 代理页测速按钮";
        ShowInTaskbar = false;
        AutoScaleMode = AutoScaleMode.None;
        FormBorderStyle = FormBorderStyle.None;
        StartPosition = FormStartPosition.Manual;
        DoubleBuffered = true;
        SetStyle(ControlStyles.Selectable, false);
        Cursor = Cursors.Hand;
        timer = new System.Windows.Forms.Timer { Interval = 125 };
        timer.Tick += Tick;
        timer.Start();
    }

    protected override bool ShowWithoutActivation { get { return true; } }

    protected override CreateParams CreateParams
    {
        get
        {
            var value = base.CreateParams;
            value.ExStyle |= 0x08000000 | 0x00000080; // WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
            return value;
        }
    }

    protected override void WndProc(ref Message message)
    {
        if (message.Msg == 0x0021)
        {
            message.Result = new IntPtr(3); // MA_NOACTIVATE
            return;
        }
        base.WndProc(ref message);
    }

    private void Tick(object sender, EventArgs e)
    {
        if (parent.HasExited) { context.ExitThread(); return; }
        var window = GetForegroundWindow();
        int frontPid;
        GetWindowThreadProcessId(window, out frontPid);
        bool active = frontPid == clashId;
        if (active && window != clash)
        {
            HideButtons();
            clash = IsClash(window) ? window : IntPtr.Zero;
            latest = null;
        }
        if (clash == IntPtr.Zero && Stopwatch.GetTimestamp() >= nextLookup)
        {
            nextLookup = Stopwatch.GetTimestamp() + Stopwatch.Frequency;
            try
            {
                using (var app = Process.GetProcessById(clashId))
                    if (IsOfficialClash(app)) clash = app.MainWindowHandle;
            }
            catch (ArgumentException) { }
            catch (InvalidOperationException) { }
            catch (System.ComponentModel.Win32Exception) { }
        }
        int pid;
        if (clash == IntPtr.Zero || !IsWindowVisible(clash) || IsIconic(clash)
            || GetWindowThreadProcessId(clash, out pid) == 0 || pid != clashId)
        {
            HideButtons();
            latest = null;
            clash = IntPtr.Zero;
            return;
        }
        // A stopped WebView image stream can keep its last frame. Keep the
        // owned badges fresh when Clash is visible beside another application.
        if (!active) HideHint();
        var scan = latest;
        double age = scan == null ? double.MaxValue : (DateTime.UtcNow - scan.ReadAt).TotalMilliseconds;
        bool due = scan == null || scan.Owner != clash || age < 0 ||
            age >= (active ? 115 : scan.Running ? 240 : 1000);
        if (due && Interlocked.CompareExchange(ref scanning, 1, 0) == 0)
        {
            scanStarted = Stopwatch.GetTimestamp();
            var owner = clash;
            ThreadPool.QueueUserWorkItem(delegate {
                try { latest = Read(owner); }
                finally { Interlocked.Exchange(ref scanning, 0); }
            });
        }
        else if (due && Stopwatch.GetTimestamp() - scanStarted > 20 * Stopwatch.Frequency)
        {
            // A blocked WebView2 accessibility call cannot be cancelled reliably.
            // The parent replaces only this surface, leaving any download alone.
            context.ExitThread();
            return;
        }
        if (scan == null || scan.Owner != clash || scan.Anchors.Count == 0 || age > (active ? 850 : 2200))
        {
            HideButtons();
            return;
        }
        if (!ReferenceEquals(scan, shown)) UpdateButtons(scan);
        if (active) UpdateHint(scan, System.Windows.Forms.Cursor.Position, Stopwatch.GetTimestamp());
    }

    private static bool IsClash(IntPtr window)
    {
        if (window == IntPtr.Zero) return false;
        int pid;
        GetWindowThreadProcessId(window, out pid);
        try
        {
            using (var process = Process.GetProcessById(pid)) return IsOfficialClash(process);
        }
        catch (System.ComponentModel.Win32Exception) { return false; }
        catch (InvalidOperationException) { return false; }
        catch (ArgumentException) { return false; }
    }

    internal static bool IsOfficialClash(Process process)
    {
        string path = process.MainModule.FileName;
        var roots = new[] { Environment.GetEnvironmentVariable("ProgramFiles"),
            Environment.GetEnvironmentVariable("ProgramW6432"),
            Environment.GetEnvironmentVariable("LOCALAPPDATA") };
        return roots.Where(s => !string.IsNullOrEmpty(s)).Any(root =>
            string.Equals(path, Path.Combine(root, "Clash Verge", "clash-verge.exe"), StringComparison.OrdinalIgnoreCase)
            || string.Equals(path, Path.Combine(root, "Programs", "Clash Verge", "clash-verge.exe"), StringComparison.OrdinalIgnoreCase));
    }

    private Scan Read(IntPtr owner)
    {
        var anchors = new List<Anchor>();
        try
        {
            var root = AutomationElement.FromHandle(owner);
            var document = root.FindFirst(TreeScope.Descendants,
                new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.Document));
            if (document == null || !IsProxyPage(document)) return Empty(owner);
            if (document.FindFirst(TreeScope.Descendants, new AndCondition(
                new PropertyCondition(AutomationElement.IsOffscreenProperty, false),
                new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.Window))) != null) return Empty(owner);

            var page = Rectangle.Intersect(ToRectangle(root.Current.BoundingRectangle), ToRectangle(document.Current.BoundingRectangle));
            double scale = 1;
            try { scale = Math.Max(96, (int)GetDpiForWindow(owner)) / 96.0; }
            catch (EntryPointNotFoundException) { }
            var cache = new CacheRequest { AutomationElementMode = AutomationElementMode.None };
            cache.Add(AutomationElement.NameProperty);
            cache.Add(AutomationElement.HelpTextProperty);
            cache.Add(AutomationElement.BoundingRectangleProperty);
            cache.Add(AutomationElement.ControlTypeProperty);
            AutomationElementCollection texts;
            using (cache.Activate())
            {
                texts = document.FindAll(TreeScope.Descendants, new AndCondition(
                    new PropertyCondition(AutomationElement.IsOffscreenProperty, false),
                    new OrCondition(new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.Text),
                                    new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.Group),
                                    new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.Button))));
            }
            // WebView2 can keep the original stylesheet after the helper restarts.
            // The title of the name element belongs to the card, unlike a CSS slot.
            var titles = new Dictionary<Rectangle,string>();
            foreach (AutomationElement text in texts)
            {
                if (text.Cached.ControlType == ControlType.Group && !string.IsNullOrEmpty(text.Cached.HelpText))
                    titles[ToRectangle(text.Cached.BoundingRectangle)] = text.Cached.HelpText;
            }
            string presentation = Request("/card-state", false);
            string[] state = presentation.Split('\n');
            if (state.Length < 3 || state[0].Length != 64) return Empty(owner);
            var badges = new Dictionary<string, SpeedBadge>();
            var names = new Dictionary<string,string>(StringComparer.Ordinal);
            string lastUsage = "";
            foreach (string row in state.Skip(3))
            {
                string[] fields = row.Split('\t');
                if (fields.Length == 2 && fields[0] == "usage") lastUsage = fields[1];
                if (fields.Length != 6) continue;
                names[Encoding.UTF8.GetString(Convert.FromBase64String(fields[5]))] = fields[0];
                badges[fields[0]] = new SpeedBadge(fields[3], ColorTranslator.FromHtml(fields[1]),
                    ColorTranslator.FromHtml(fields[2]), fields[4]);
            }
            foreach (AutomationElement text in texts)
            {
                string name = text.Cached.Name;
                bool group = name == "CVRSpeed:group";
                var bounds = ToRectangle(text.Cached.BoundingRectangle);
                if (group)
                {
                    if (text.Cached.ControlType != ControlType.Text || bounds.Width < 40) continue;
                    bounds = Centered(bounds.Left, bounds, 118, 27, scale);
                }
                else
                {
                    if (text.Cached.ControlType != ControlType.Button) continue;
                    int cardHeight;
                    name = NodeAnchor(name, out cardHeight);
                    if (name == null) continue;
                    name = ResolveCard(text.Cached.Name, name, bounds, titles, names);
                    if (name == null) continue;
                    double zoom = (double)bounds.Height / cardHeight;
                    if (zoom < 0.6 || zoom > 4 || bounds.Width < BadgeOffset * zoom) continue;
                    bounds = Centered(bounds.Right - (int)Math.Round(BadgeOffset * zoom), bounds, BadgeWidth, BadgeHeight, zoom);
                }
                if (!page.Contains(bounds)) continue;
                if (!anchors.Any(a => a.Bounds == bounds && a.Name == name)) anchors.Add(new Anchor(name, bounds));
            }
            int headerBottom = anchors.Where(a => a.IsGroup).Select(a => a.Bounds.Bottom).DefaultIfEmpty(page.Top).Max();
            anchors.RemoveAll(a => !a.IsGroup && a.Bounds.Top < headerBottom);
            if (anchors.Count == 0) return Empty(owner);
            return new Scan(owner, anchors, state[1] == "running", state[0], state[2], badges, presentation, lastUsage);
        }
        catch (ElementNotAvailableException) { return Empty(owner); }
        catch (WebException) { return Empty(owner); }
        catch (InvalidOperationException) { return Empty(owner); }
        catch (COMException) { return Empty(owner); }
        catch (ArgumentException) { return Empty(owner); }
        catch (IOException) { return Empty(owner); }
        catch (FormatException) { return Empty(owner); }
    }

    internal static string ResolveCard(string text, string slot, Rectangle card,
        Dictionary<Rectangle,string> titles, Dictionary<string,string> names)
    {
        string actual;
        foreach (var item in titles)
        {
            if (!card.Contains(item.Key) || item.Key.Width < 1 || item.Key.Height < 1) continue;
            var title = item.Value.TrimEnd('\r', '\n');
            if (!text.StartsWith(title + " ", StringComparison.Ordinal)) continue;
            return names.TryGetValue(title, out actual) ? actual : null;
        }
        // Some WebView2 builds omit title. Only consider complete name tokens.
        int marker = text.LastIndexOf(BadgePrefix, StringComparison.Ordinal);
        if (marker <= 0) return null;
        string prefix = text.Substring(0, marker).TrimEnd();
        if (names.TryGetValue(prefix, out actual)) return actual;
        var matches = names.Keys.Where(n => prefix.StartsWith(n + " ", StringComparison.Ordinal))
            .OrderByDescending(n => n.Length);
        foreach (string name in matches)
        {
            var info = prefix.Substring(name.Length + 1).Split(' ');
            if (!info.Skip(1).All(t => t == "UDP" || t == "XUDP" || t == "TFO" || t == "MPTCP" || t == "SMUX"))
                continue;
            // A partial numeric name is not proof of identity.
            if (names[name] == slot || (info[0].Length > 0 && char.IsLetter(info[0][0])))
                return names[name];
        }
        return null;
    }

    private static bool IsProxyPage(AutomationElement document)
    {
        object value;
        Uri url;
        return document.TryGetCurrentPattern(ValuePattern.Pattern, out value)
            && Uri.TryCreate(((ValuePattern)value).Current.Value, UriKind.Absolute, out url)
            && ((url.Scheme == "http" && url.Host == "tauri.localhost") || (url.Scheme == "tauri" && url.Host == "localhost"))
            && url.AbsolutePath.TrimEnd('/') == "/proxies";
    }

    private static Scan Empty(IntPtr owner) { return new Scan(owner, new List<Anchor>(), false, ""); }

    private static string NodeAnchor(string name, out int cardHeight)
    {
        cardHeight = 0;
        int start = name.LastIndexOf(BadgePrefix, StringComparison.Ordinal);
        if (start < 0 || name.IndexOf(BadgePrefix, StringComparison.Ordinal) != start) return null;
        string tail = name.Substring(start + BadgePrefix.Length);
        int length = 0;
        while (length < tail.Length && tail[length] >= '0' && tail[length] <= '9') length++;
        int slot;
        if (length == 0 || length == tail.Length
            || !int.TryParse(tail.Substring(0, length), NumberStyles.None, CultureInfo.InvariantCulture, out slot)) return null;
        if (tail[length] == 'm') cardHeight = 56;
        if (tail[length] == 'r') cardHeight = 40;
        return cardHeight > 0 ? slot.ToString(CultureInfo.InvariantCulture) : null;
    }

    private static Rectangle Centered(int left, Rectangle around, int width, int height, double scale)
    {
        int h = (int)Math.Round(height * scale);
        return new Rectangle(left, around.Top + (around.Height - h) / 2, (int)Math.Round(width * scale), h);
    }

    private static Rectangle ToRectangle(System.Windows.Rect rect)
    {
        if (rect.IsEmpty || double.IsInfinity(rect.Width) || double.IsNaN(rect.X)) return Rectangle.Empty;
        return new Rectangle((int)Math.Ceiling(rect.X), (int)Math.Ceiling(rect.Y),
                             (int)Math.Floor(rect.Width), (int)Math.Floor(rect.Height));
    }

    private void UpdateButtons(Scan scan)
    {
        bool sameArea = shown != null && shown.Anchors.Count == scan.Anchors.Count
            && scan.Anchors.Zip(shown.Anchors, (a, b) => a.Name == b.Name && a.Bounds == b.Bounds).All(isSame => isSame);
        bool sameContent = shown != null && shown.Presentation == scan.Presentation;
        shown = scan;
        if (!sameArea)
        {
            placement = scan.Anchors.Select(a => a.Bounds).Aggregate(Rectangle.Union);
            Bounds = placement;
            var region = new Region();
            region.MakeEmpty();
            foreach (var anchor in scan.Anchors)
            {
                using (var path = Rounded(Relative(anchor.Bounds))) region.Union(path);
            }
            var previous = Region;
            Region = region;
            if (previous != null) previous.Dispose();
        }
        if (!Visible)
        {
            IntPtr previousWindow = GetWindow(scan.Owner, 3); // GW_HWNDPREV
            Show(new WindowRef(scan.Owner));
            if (previousWindow != IntPtr.Zero && previousWindow != Handle && GetForegroundWindow() != scan.Owner)
                SetWindowPos(Handle, previousWindow, 0, 0, 0, 0, 0x0013); // retain owner's z-order
        }
        if (!sameContent || !sameArea) Invalidate();
    }

    private void HideButtons()
    {
        if (Visible) Hide();
        shown = null;
        pressed = null;
        HideHint();
    }

    private Rectangle Relative(Rectangle rect)
    {
        rect.Offset(-placement.X, -placement.Y);
        return rect;
    }

    private static GraphicsPath Rounded(Rectangle rect)
    {
        int corner = Math.Min(8, Math.Min(rect.Width, rect.Height));
        var path = new GraphicsPath();
        path.AddArc(rect.X, rect.Y, corner, corner, 180, 90);
        path.AddArc(rect.Right - corner, rect.Y, corner, corner, 270, 90);
        path.AddArc(rect.Right - corner, rect.Bottom - corner, corner, corner, 0, 90);
        path.AddArc(rect.X, rect.Bottom - corner, corner, corner, 90, 90);
        path.CloseFigure();
        return path;
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        base.OnPaint(e);
        var scan = shown;
        if (scan == null) return;
        e.Graphics.SmoothingMode = SmoothingMode.AntiAlias;
        foreach (var anchor in scan.Anchors)
        {
            var rect = Relative(anchor.Bounds);
            bool down = pressed != null && pressed.Name == anchor.Name && pressed.Bounds == anchor.Bounds;
            string text;
            Color background, foreground;
            if (anchor.IsGroup)
            {
                text = scan.Running ? "■ " + scan.Progress.Trim() : "一键测速";
                background = Color.FromArgb(15, 98, 88);
                foreground = Color.White;
            }
            else
            {
                var badge = scan.Badges[anchor.Name];
                text = badge.Text;
                background = badge.Fill;
                foreground = badge.Ink;
            }
            using (var path = Rounded(rect))
            using (var brush = new SolidBrush(down ? ControlPaint.Dark(background, 0.15f) : background))
                e.Graphics.FillPath(brush, path);
            using (var font = new Font(label.FontFamily, Math.Max(13, rect.Height * (scan.Running && anchor.IsGroup ? 0.53f : 0.65f)), FontStyle.Regular, GraphicsUnit.Pixel))
                TextRenderer.DrawText(e.Graphics, text, font, rect, foreground,
                    TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter | TextFormatFlags.NoPadding | TextFormatFlags.SingleLine);
        }
    }

    protected override void OnMouseMove(MouseEventArgs e)
    {
        base.OnMouseMove(e);
        UpdateHint(shown, PointToScreen(e.Location), Stopwatch.GetTimestamp());
    }

    protected override void OnMouseLeave(EventArgs e)
    {
        base.OnMouseLeave(e);
        HideHint();
    }

    private void HideHint()
    {
        hovered = null;
        hintText = null;
        if (hint.Visible) hint.Hide();
    }

    private void UpdateHint(Scan scan, Point cursor, long now)
    {
        var anchor = scan == null || !Visible || pressed != null || Region == null
            || !Region.IsVisible(PointToClient(cursor))
            ? null : scan.Anchors.Find(a => a.Bounds.Contains(cursor));
        if (anchor == null)
        {
            HideHint();
            return;
        }
        Cursor = scan.Running && !anchor.IsGroup ? Cursors.Default : Cursors.Hand;
        if (hovered == null || hovered.Name != anchor.Name || hovered.Bounds != anchor.Bounds)
        {
            HideHint();
            hovered = anchor;
            hoverStarted = now;
            return;
        }
        if (now - hoverStarted < Stopwatch.Frequency * 450 / 1000) return;

        string title = anchor.IsGroup
            ? (scan.Running ? "点击停止，保留已完成的结果" : "测速当前订阅的全部节点")
            : (scan.Running ? "等待当前测速结束" : "点击复测此节点的下载速度");
        if (anchor.IsGroup && !scan.Running && scan.LastUsage.Length != 0)
            title += "\n" + scan.LastUsage;
        if (!anchor.IsGroup && scan.Badges[anchor.Name].Detail.Length != 0)
            title += "\n" + scan.Badges[anchor.Name].Detail;
        if (title == hintText) return;
        hintText = title;
        hint.Present(this, anchor, title);
    }

    protected override void OnMouseDown(MouseEventArgs e)
    {
        base.OnMouseDown(e);
        if (e.Button != MouseButtons.Left || shown == null) return;
        if (GetForegroundWindow() != shown.Owner && !SetForegroundWindow(shown.Owner)) return;
        var point = PointToScreen(e.Location);
        pressed = shown.Anchors.Find(a => a.Bounds.Contains(point));
        HideHint();
        Invalidate();
    }

    protected override void OnMouseUp(MouseEventArgs e)
    {
        base.OnMouseUp(e);
        var button = pressed;
        pressed = null;
        Invalidate();
        if (e.Button != MouseButtons.Left || shown == null || button == null || !button.Bounds.Contains(PointToScreen(e.Location))) return;
        var previous = shown;
        if (GetForegroundWindow() != previous.Owner) return;
        ThreadPool.QueueUserWorkItem(delegate {
            var current = Read(previous.Owner);
            if (GetForegroundWindow() != previous.Owner || current.Scope != previous.Scope
                || current.Running != previous.Running
                || !current.Anchors.Any(a => a.Name == button.Name && a.Bounds == button.Bounds)) return;
            if (!button.IsGroup && current.Running) return;
            string endpoint = button.IsGroup ? (current.Running ? "/stop" : "/silent-run")
                : "/node/" + button.Name + "/" + current.Scope;
            try { Request(endpoint, true); }
            catch (WebException) { }
            catch (IOException) { }
        });
    }

    private string Request(string endpoint, bool post)
    {
        var request = (HttpWebRequest)WebRequest.Create(origin + endpoint);
        request.Proxy = null;
        request.Timeout = 500;
        request.ReadWriteTimeout = 500;
        request.Method = post ? "POST" : "GET";
        request.Headers[HttpRequestHeader.Authorization] = "Bearer " + token;
        if (post) request.ContentLength = 0;
        using (var response = request.GetResponse())
        using (var stream = new StreamReader(response.GetResponseStream())) return stream.ReadToEnd().TrimEnd('\r', '\n');
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing) { timer.Dispose(); label.Dispose(); hint.Dispose(); }
        base.Dispose(disposing);
    }

    private sealed class WindowRef : IWin32Window
    {
        public IntPtr Handle { get; private set; }
        public WindowRef(IntPtr handle) { Handle = handle; }
    }
}

internal sealed class HoverHint : Form
{
    private readonly Label content;

    public HoverHint()
    {
        Text = "Clash 测速提示";
        ShowInTaskbar = false;
        StartPosition = FormStartPosition.Manual;
        FormBorderStyle = FormBorderStyle.None;
        AutoScaleMode = AutoScaleMode.None;
        Opacity = 0.98;
        BackColor = Color.FromArgb(32, 43, 58);
        ForeColor = Color.White;
        Font = new Font("Microsoft YaHei UI", 10.5f);
        content = new Label
        {
            Dock = DockStyle.Fill,
            Padding = new Padding(10, 7, 10, 7),
            UseMnemonic = false,
        };
        Controls.Add(content);
    }

    protected override bool ShowWithoutActivation { get { return true; } }

    protected override CreateParams CreateParams
    {
        get
        {
            var value = base.CreateParams;
            value.ExStyle |= 0x08000000 | 0x00000080 | 0x00000020; // Nonactivating, hidden from the taskbar and mouse-transparent.
            return value;
        }
    }

    public void Present(Form owner, Anchor anchor, string message)
    {
        content.Text = message;
        var work = Screen.FromRectangle(anchor.Bounds).WorkingArea;
        var inset = content.Padding;
        int width = Math.Max(1, Math.Min(408, work.Width - inset.Horizontal));
        var size = TextRenderer.MeasureText(message, Font, new Size(width, 0),
            TextFormatFlags.WordBreak | TextFormatFlags.NoPrefix);
        ClientSize = new Size(size.Width + inset.Horizontal, size.Height + inset.Vertical);
        int x = Math.Max(work.Left, Math.Min(anchor.Bounds.Left, work.Right - Width));
        int y = anchor.Bounds.Bottom + 5;
        if (y + Height > work.Bottom) y = anchor.Bounds.Top - Height - 5;
        Location = new Point(x, Math.Max(work.Top, y));
        if (!Visible) Show(owner);
    }
}
