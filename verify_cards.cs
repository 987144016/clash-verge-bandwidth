using System;
using System.Collections.Generic;
using System.Drawing;

internal static class VerifyCards
{
    static void Check(bool value)
    {
        if (!value) throw new InvalidOperationException("Stale slot matched the wrong node");
    }

    static void Main()
    {
        // The live page was built before a different launch rebuilt the slot list.
        var names = new Dictionary<string, string>(StringComparer.Ordinal) {
            { "节点", "5" }, { "节点 5", "272" }, { "节点 50", "273" }
        };
        var card = new Rectangle(200, 300, 350, 56);
        var titles = new Dictionary<Rectangle,string> {
            { new Rectangle(212,307,118,42), "节点 5\n" },
            { new Rectangle(212,371,118,42), "节点 50\n" }
        };
        Check(ClickSurface.ResolveCard("节点 5 Vless UDP CVRBadge:5m 209", "5", card, titles, names) == "272");
        Check(ClickSurface.ResolveCard("节点 5 Vless UDP CVRBadge:5m 209", "5", card, titles,
            new Dictionary<string,string>{{"节点","5"}}) == null);
        titles.Clear();
        Check(ClickSurface.ResolveCard("节点 50 Vless UDP CVRBadge:5m 209", "5", card, titles, names) == "273");
        Check(ClickSurface.ResolveCard("节点 5 Vless CVRBadge:0r 80", "0", card, titles, names) == "272");
        Check(ClickSurface.ResolveCard("离线 Vless CVRBadge:5m 209", "5", card, titles, names) == null);
        Console.WriteLine("Reordered, missing and similarly named nodes verified.");
    }
}
