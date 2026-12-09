using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Linq;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Windows.Forms;

internal static class VerifyHover
{
    [DllImport("user32.dll")] private static extern bool IsWindowVisible(IntPtr hwnd);
    [DllImport("user32.dll")] private static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] private static extern int GetWindowLong(IntPtr hwnd, int index);
    private const BindingFlags Internal = BindingFlags.Instance | BindingFlags.NonPublic;

    [STAThread]
    private static void Main()
    {
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        using (var context = new ApplicationContext())
        using (var process = Process.GetCurrentProcess())
        using (var owner = new TestOwner())
        using (var surface = new ClickSurface(process, 1, "fixture", context))
        {
            ((Timer)typeof(ClickSurface).GetField("timer", Internal).GetValue(surface)).Stop();
            var hint = (HoverHint)typeof(ClickSurface).GetField("hint", Internal).GetValue(surface);
            var layout = typeof(ClickSurface).GetMethod("UpdateButtons", Internal);
            var hover = typeof(ClickSurface).GetMethod("UpdateHint", Internal);

            var work = Screen.PrimaryScreen.WorkingArea;
            var group = new Anchor("CVRSpeed:group", new Rectangle(work.Right - 122, work.Bottom - 54, 118, 27));
            var node = new Anchor("1", new Rectangle(work.Right - 95, work.Bottom - 25, 91, 23));
            var scan = new Scan(owner.Handle, new List<Anchor> { group, node }, false, "example", "",
                new Dictionary<string, SpeedBadge> {
                    { "1", new SpeedBadge("2.43 MB/s!", Color.Wheat, Color.Black, "本次测速失败 · TLS 握手中断") }
                }, "", "上次测速下载 14.5 MB");
            layout.Invoke(surface, new object[] { scan });
            Application.DoEvents();

            var groupPoint = new Point(group.Bounds.Left + 20, group.Bounds.Top + 10);
            var nodePoint = new Point(node.Bounds.Left + 20, node.Bounds.Top + 10);
            long start = Stopwatch.GetTimestamp();
            hover.Invoke(surface, new object[] { scan, groupPoint, start });
            Check(!hint.Visible, "Hover delay");
            hover.Invoke(surface, new object[] { scan, groupPoint, start + Stopwatch.Frequency });
            Application.DoEvents();
            Check(IsWindowVisible(hint.Handle), "Usage tooltip is showing");
            Check(hint.Controls.OfType<Label>().Single().Text.Contains("上次测速下载 14.5 MB"), "Usage text");
            Check(work.Contains(hint.Bounds), "Tooltip fits on screen");
            Check(GetForegroundWindow() != hint.Handle, "Tooltip does not take focus");
            const int nonActivatingClickThrough = 0x08000000 | 0x00080000 | 0x00000020;
            Check((GetWindowLong(hint.Handle, -20) & nonActivatingClickThrough) == nonActivatingClickThrough,
                "Tooltip is layered and mouse-transparent");

            hover.Invoke(surface, new object[] { scan, nodePoint, start + 2 * Stopwatch.Frequency });
            Check(!hint.Visible, "Changing targets hides the old text");
            hover.Invoke(surface, new object[] { scan, nodePoint, start + 3 * Stopwatch.Frequency });
            Check(IsWindowVisible(hint.Handle), "Node tooltip is showing");
            Check(hint.Controls.OfType<Label>().Single().Text.Contains("TLS 握手中断"), "Node error text");
            hover.Invoke(surface, new object[] { scan, work.Location, start + 4 * Stopwatch.Frequency });
            Check(!IsWindowVisible(hint.Handle), "Leaving controls hides the tooltip");
        }
        Console.WriteLine("Usage tooltip, node error, target changes, screen bounds, focus and mouse transparency verified.");
    }

    private static void Check(bool result, string name)
    {
        if (!result) throw new InvalidOperationException(name);
    }

    private sealed class TestOwner : Form
    {
        protected override bool ShowWithoutActivation { get { return true; } }
    }
}
