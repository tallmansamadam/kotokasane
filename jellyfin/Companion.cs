using System.Diagnostics;
using System.Net.Http.Json;
using System.Text.Json;
using System.Text.Json.Nodes;
using Microsoft.Extensions.Logging;

namespace Jellyfin.Plugin.Kotokasane;

/// <summary>Talks to Kotokasane's service on this PC (127.0.0.1), starting it when it isn't running.</summary>
public sealed class Companion(ILogger<Companion> logger) : IDisposable
{
    private readonly HttpClient _http = new() { Timeout = TimeSpan.FromSeconds(60) };
    private readonly SemaphoreSlim _starting = new(1, 1);

    private static string Home => Environment.GetEnvironmentVariable("KOTOKASANE_HOME")
        ?? Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData), "kotokasane");

    /// <summary>server.json, written by Kotokasane: port, token, how to start it, where the overlay files are.</summary>
    public static JsonNode? Info()
    {
        try
        {
            return JsonNode.Parse(File.ReadAllText(Path.Combine(Home, "server.json")));
        }
        catch (Exception e) when (e is IOException or JsonException or UnauthorizedAccessException)
        {
            return null;
        }
    }

    public async Task<JsonNode> Call(string name, JsonObject args, CancellationToken ct)
    {
        var info = Info();
        if (info is null)
        {
            return Error("Kotokasane isn't set up on this PC (open the app once)");
        }

        try
        {
            return await Send(info, name, args, ct);
        }
        catch (HttpRequestException)
        {
            // not running
        }

        if (!await Start(info, ct))
        {
            return Error("Kotokasane's background service didn't start");
        }

        try
        {
            return await Send(Info() ?? info, name, args, ct);
        }
        catch (HttpRequestException e)
        {
            return Error(e.Message);
        }
    }

    public void Dispose()
    {
        _http.Dispose();
        _starting.Dispose();
    }

    private static JsonObject Error(string text) => new() { ["error"] = text };

    private async Task<JsonNode> Send(JsonNode info, string name, JsonObject args, CancellationToken ct)
    {
        using var req = new HttpRequestMessage(HttpMethod.Post, $"http://127.0.0.1:{(int)info["port"]!}/{name}");
        req.Headers.Add("X-Kotokasane-Token", (string)info["token"]!);
        req.Content = new ByteArrayContent(JsonSerializer.SerializeToUtf8Bytes(args));
        using var resp = await _http.SendAsync(req, ct);
        try
        {
            return await resp.Content.ReadFromJsonAsync<JsonNode>(ct) ?? Error("empty answer");
        }
        catch (JsonException)
        {
            return Error($"unexpected answer ({(int)resp.StatusCode})");
        }
    }

    private async Task<bool> Start(JsonNode info, CancellationToken ct)
    {
        await _starting.WaitAsync(ct);
        try
        {
            if (await Alive(info, ct))
            {
                return true;
            }

            var launch = info["launch"]!.AsArray().Select(x => (string)x!).ToArray();
            var psi = new ProcessStartInfo(launch[0])
            {
                UseShellExecute = false, CreateNoWindow = true,
                WorkingDirectory = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile),
            };
            foreach (var a in launch.Skip(1))
            {
                psi.ArgumentList.Add(a);
            }

            logger.LogInformation("Starting the Kotokasane service");
            using var proc = Process.Start(psi);
            for (var i = 0; i < 80; i++)
            {
                await Task.Delay(250, ct);
                if (await Alive(info, ct))
                {
                    return true;
                }
            }
        }
        catch (Exception e) when (e is System.ComponentModel.Win32Exception or InvalidOperationException or NullReferenceException)
        {
            logger.LogError(e, "Could not start the Kotokasane service");
        }
        finally
        {
            _starting.Release();
        }

        return false;
    }

    private async Task<bool> Alive(JsonNode info, CancellationToken ct)
    {
        try
        {
            return (bool?)(await Send(info, "status", [], ct))["ok"] ?? false;
        }
        catch (HttpRequestException)
        {
            return false;
        }
    }
}
