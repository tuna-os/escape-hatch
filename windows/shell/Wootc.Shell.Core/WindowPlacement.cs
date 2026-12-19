namespace Wootc.Shell.Core;

// The window's first size: wide enough for the card (MainWindow.xaml,
// BrandCard MaxWidth 760 epx) with the page padding and the scroll bar, and
// tall enough for a step, in physical pixels for the display's scale. It
// never runs past the display's work area, and it opens centred there.
public static class WindowPlacement
{
    public const int CardWidth = 760;
    // BrandRoot's padding (24 each side) and room for the scroll bar.
    public const int Width = CardWidth + 2 * 24 + 32;
    public const int Height = 880;

    public readonly record struct Placement(int X, int Y, int Width, int Height);

    public static Placement Initial(double scale, int workX, int workY, int workWidth, int workHeight)
    {
        if (!(scale > 0) || double.IsInfinity(scale)) scale = 1;
        int width = Math.Min((int)Math.Round(Width * scale), workWidth);
        int height = Math.Min((int)Math.Round(Height * scale), workHeight);
        width = Math.Max(width, 1);
        height = Math.Max(height, 1);
        return new(workX + (workWidth - width) / 2, workY + (workHeight - height) / 2, width, height);
    }
}
