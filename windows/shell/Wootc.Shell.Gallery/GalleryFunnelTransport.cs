using System.Net;

namespace Wootc.Shell.Gallery;

// The screen gallery's funnel transport: no request leaves the machine. The
// `p` value of each request is appended as one line to a file, so that a test
// can read what the app tried to send.
public sealed class GalleryFunnelTransport(string recordPath) : HttpMessageHandler
{
    private readonly object sync = new();

    protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken cancellationToken)
    {
        string name = "";
        foreach (string pair in (request.RequestUri?.Query ?? "").TrimStart('?').Split('&', StringSplitOptions.RemoveEmptyEntries))
        {
            int at = pair.IndexOf('=');
            if (at > 0 && pair[..at] == "p") name = Uri.UnescapeDataString(pair[(at + 1)..]);
        }
        lock (sync) File.AppendAllText(recordPath, name + "\n");
        return Task.FromResult(new HttpResponseMessage(HttpStatusCode.OK));
    }
}
