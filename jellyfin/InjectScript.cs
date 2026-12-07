using System.Text;
using Microsoft.AspNetCore.Builder;
using Microsoft.AspNetCore.Hosting;
using Microsoft.AspNetCore.Http;

namespace Jellyfin.Plugin.Kotokasane;

/// <summary>Adds our script tag to the web client's index.html as it is sent. No Jellyfin file is changed.</summary>
public class InjectScript : IStartupFilter
{
    private const string Tag = "<script defer src=\"../Kotokasane/client.js\"></script>";

    public Action<IApplicationBuilder> Configure(Action<IApplicationBuilder> next) => app =>
    {
        app.Use(Handle);
        next(app);
    };

    private static async Task Handle(HttpContext ctx, RequestDelegate next)
    {
        var path = ctx.Request.Path.Value ?? string.Empty;
        var isIndex = path.EndsWith("/web/", StringComparison.OrdinalIgnoreCase)
            || path.EndsWith("/web/index.html", StringComparison.OrdinalIgnoreCase);
        if (!isIndex || !HttpMethods.IsGet(ctx.Request.Method) || !Plugin.On)
        {
            await next(ctx);
            return;
        }

        // We need the whole, uncompressed page: no "not modified", ranges or gzip.
        foreach (var h in new[] { "Accept-Encoding", "If-None-Match", "If-Modified-Since", "Range" })
        {
            ctx.Request.Headers.Remove(h);
        }

        var body = ctx.Response.Body;
        using var page = new MemoryStream();
        ctx.Response.Body = page;
        try
        {
            await next(ctx);
        }
        finally
        {
            ctx.Response.Body = body;
        }

        var bytes = page.ToArray();
        if (ctx.Response.StatusCode == 200 && (ctx.Response.ContentType ?? string.Empty).StartsWith("text/html", StringComparison.OrdinalIgnoreCase))
        {
            var html = Encoding.UTF8.GetString(bytes);
            var at = html.LastIndexOf("</body>", StringComparison.OrdinalIgnoreCase);
            if (at >= 0)
            {
                bytes = Encoding.UTF8.GetBytes(html.Insert(at, Tag));
                ctx.Response.Headers.Remove("ETag");
                ctx.Response.Headers.Remove("Last-Modified");
                ctx.Response.Headers.CacheControl = "no-cache";
            }

            ctx.Response.ContentLength = bytes.Length;
        }

        if (bytes.Length > 0)
        {
            await body.WriteAsync(bytes, ctx.RequestAborted);
        }
    }
}
