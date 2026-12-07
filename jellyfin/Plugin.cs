using MediaBrowser.Common.Configuration;
using MediaBrowser.Common.Plugins;
using MediaBrowser.Controller;
using MediaBrowser.Controller.Plugins;
using MediaBrowser.Model.Plugins;
using MediaBrowser.Model.Serialization;
using Microsoft.AspNetCore.Hosting;
using Microsoft.Extensions.DependencyInjection;

namespace Jellyfin.Plugin.Kotokasane;

public class PluginConfiguration : BasePluginConfiguration
{
    /// <summary>Off: Jellyfin's pages are served untouched and the API answers 404.</summary>
    public bool Enabled { get; set; } = true;
}

/// <summary>Adds the Kotokasane study overlay to Jellyfin's web player (browsers and Jellyfin Desktop).</summary>
public class Plugin : BasePlugin<PluginConfiguration>, IHasWebPages
{
    public Plugin(IApplicationPaths paths, IXmlSerializer xml)
        : base(paths, xml) => Instance = this;

    public static Plugin? Instance { get; private set; }

    public static bool On => Instance?.Configuration.Enabled ?? false;

    public override string Name => "Kotokasane";

    public override string Description => "Japanese + English study subtitles in the player.";

    public override Guid Id => Guid.Parse("5b1f4d0e-6c0b-4f6e-9a53-3f0c2f7d8e41");

    public IEnumerable<PluginPageInfo> GetPages() =>
        [new PluginPageInfo { Name = Name, EmbeddedResourcePath = "Jellyfin.Plugin.Kotokasane.config.html" }];
}

public class Registrator : IPluginServiceRegistrator
{
    public void RegisterServices(IServiceCollection services, IServerApplicationHost host)
    {
        services.AddSingleton<IStartupFilter, InjectScript>();
        services.AddSingleton<Companion>();
    }
}
