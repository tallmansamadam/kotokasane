using System.Net;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using MediaBrowser.Common.Api;
using MediaBrowser.Controller.Library;
using MediaBrowser.Controller.Session;
using MediaBrowser.Model.Entities;
using MediaBrowser.Model.Session;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;

namespace Jellyfin.Plugin.Kotokasane;

/// <summary>What the overlay in the player talks to. Administrators only: it reads and writes your study cards.
/// Files are always the one the caller's own session is playing; a path sent by the caller is ignored.</summary>
[ApiController]
[Route("Kotokasane")]
public class KotokasaneController(ISessionManager sessions, IMediaSourceManager media, Companion companion) : ControllerBase
{
    private static readonly HashSet<string> _allowed =
        ["status", "annotate", "wordinfo", "lookup", "word", "job", "session_load", "session_card", "say"];

    [HttpGet("client.js")]
    [AllowAnonymous]
    public ActionResult Client()
    {
        var dir = (string?)Companion.Info()?["overlay"];
        if (!Plugin.On || dir is null)
        {
            return NotFound();
        }

        try
        {
            string Read(string f) => System.IO.File.ReadAllText(Path.Combine(dir, f), Encoding.UTF8);
            Response.Headers.CacheControl = "no-cache";
            return Content(
                "(() => {\nif (window.__kotokasaneJellyfin) return;\nwindow.__kotokasaneJellyfin = true;\n"
                + "const KOTOKASANE_CSS = " + JsonSerializer.Serialize(Read("overlay.css") + Read("jellyfin.css")) + ";\n"
                + Read("jellyfin.js") + "\n" + Read("content.js") + "\n})();\n",
                "text/javascript; charset=utf-8");
        }
        catch (IOException)
        {
            return NotFound();
        }
    }

    /// <summary>What this client is playing, and where its Japanese audio is.</summary>
    [HttpGet("Now")]
    [Authorize(Policy = Policies.RequiresElevation)]
    public ActionResult Now()
    {
        var s = Mine();
        if (!Plugin.On || s?.FullNowPlayingItem is null)
        {
            return Ok(new { playing = false });
        }

        var audio = media.GetMediaStreams(SourceId(s)).Where(x => x.Type == MediaStreamType.Audio).ToList();
        var ja = audio.FirstOrDefault(x => x.Language is "jpn" or "ja" or "jp");
        return Ok(new
        {
            playing = true, itemId = s.FullNowPlayingItem.Id.ToString("N"), source = s.PlayState?.MediaSourceId,
            audio = s.PlayState?.AudioStreamIndex, japanese = ja?.Index,
            unlabelled = audio.Count > 0 && audio.All(x => string.IsNullOrEmpty(x.Language) || x.Language == "und"),
        });
    }

    /// <summary>Switch this client to the Japanese audio through Jellyfin itself, so its menus stay right.</summary>
    [HttpPost("JapaneseAudio")]
    [Authorize(Policy = Policies.RequiresElevation)]
    public async Task<ActionResult> JapaneseAudio(CancellationToken ct)
    {
        var s = Mine();
        var ja = s is null ? null : media.GetMediaStreams(SourceId(s))
            .FirstOrDefault(x => x.Type == MediaStreamType.Audio && x.Language is "jpn" or "ja" or "jp");
        if (!Plugin.On || s is null || ja is null)
        {
            return NotFound();
        }

        var cmd = new GeneralCommand(new Dictionary<string, string> { ["Index"] = ja.Index.ToString() })
        {
            Name = GeneralCommandType.SetAudioStreamIndex, ControllingUserId = s.UserId,
        };
        await sessions.SendGeneralCommand(s.Id, s.Id, cmd, ct);
        return NoContent();
    }

    [HttpPost("Api/{name}")]
    [Authorize(Policy = Policies.RequiresElevation)]
    public async Task<ActionResult> Api(string name, [FromBody] JsonObject args, CancellationToken ct)
    {
        if (!Plugin.On || !_allowed.Contains(name))
        {
            return NotFound();
        }

        args.Remove("path");
        args.Remove("token");
        if (name.StartsWith("session_", StringComparison.Ordinal))
        {
            var s = Mine();
            var item = s?.FullNowPlayingItem;
            if (item is null || (string?)args["itemId"] != item.Id.ToString("N"))
            {
                return Ok(new { error = "not playing" });
            }

            var source = media.GetStaticMediaSources(item, false).FirstOrDefault(x => x.Id == s!.PlayState?.MediaSourceId);
            args["path"] = source?.Path ?? item.Path;
        }
        else if (name == "say" && !FromThisPc())
        {
            return Ok(new { ok = false }); // the voice plays on this PC's speakers
        }

        return Content((await companion.Call(name, args, ct)).ToJsonString(), "application/json; charset=utf-8");
    }

    private static Guid SourceId(SessionInfo s) =>
        Guid.TryParse(s.PlayState?.MediaSourceId, out var id) ? id : s.FullNowPlayingItem?.Id ?? Guid.Empty;

    private bool FromThisPc()
    {
        var ip = HttpContext.Connection.RemoteIpAddress;
        return ip is not null && (IPAddress.IsLoopback(ip) || ip.Equals(HttpContext.Connection.LocalIpAddress));
    }

    private SessionInfo? Mine()
    {
        string? Claim(string n) => User.Claims.FirstOrDefault(c => c.Type == "Jellyfin-" + n)?.Value;
        var (device, client, user) = (Claim("DeviceId"), Claim("Client"), Claim("UserId"));
        return sessions.Sessions.Where(x => x.DeviceId == device && x.Client == client && Guid.TryParse(user, out var u) && x.UserId == u)
            .OrderByDescending(x => x.FullNowPlayingItem is not null).ThenByDescending(x => x.LastActivityDate).FirstOrDefault();
    }
}
