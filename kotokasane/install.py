"""Install the VLC extension (and write server.json so it can find and start the companion server)."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

from .config import server_info


def vlc_extension_dir() -> Path:
    if sys.platform == "win32":
        return Path(os.environ["APPDATA"]) / "vlc" / "lua" / "extensions"
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/org.videolan.vlc/lua/extensions"
    return Path.home() / ".local/share/vlc/lua/extensions"


def install_vlc() -> str:
    info = server_info()
    src = Path(__file__).with_name("vlc_ext") / "kotokasane.lua"
    dest_dir = vlc_extension_dir()
    dest_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dest_dir / "kotokasane.lua")
    return (f"Installed {dest_dir / 'kotokasane.lua'}.\n"
            f"Restart VLC, then use View → Kotokasane (日本語 + English).\n"
            f"The extension starts the companion server itself ({' '.join(info['launch'])}).")


APP_ID = "Kotokasane.App"  # must match SetCurrentProcessExplicitAppUserModelID in qt/app.py


def install_shortcuts(desktop: bool = True, start_menu: bool = True) -> str:
    """Windows shortcuts that start the app without a console, with its icon and taskbar identity."""
    if sys.platform != "win32":
        return "Shortcuts are only created on Windows."
    import pythoncom
    from win32com.client import Dispatch
    from win32com.propsys import propsys, pscon
    from win32com.shell import shell, shellcon

    exe = Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe") if exe.with_name("pythonw.exe").exists() else exe
    icon = Path(__file__).with_name("assets") / "icon.ico"
    targets = []
    if desktop:
        targets.append(Path(shell.SHGetFolderPath(0, shellcon.CSIDL_DESKTOPDIRECTORY, None, 0)))
    if start_menu:
        targets.append(Path(shell.SHGetFolderPath(0, shellcon.CSIDL_PROGRAMS, None, 0)))
    made = []
    for folder in targets:
        lnk = folder / "Kotokasane.lnk"
        sc = Dispatch("WScript.Shell").CreateShortcut(str(lnk))
        sc.TargetPath = str(pythonw)
        sc.Arguments = "-m kotokasane gui"
        sc.WorkingDirectory = str(Path.home())
        sc.IconLocation = f"{icon},0"
        sc.Description = "Kotokasane: Japanese + English subtitles for studying with anime"
        sc.Save()
        # taskbar identity, so the running window groups under (and can be pinned from) this shortcut
        store = propsys.SHGetPropertyStoreFromParsingName(str(lnk), None, shellcon.GPS_READWRITE,
                                                          propsys.IID_IPropertyStore)
        store.SetValue(pscon.PKEY_AppUserModel_ID, propsys.PROPVARIANTType(APP_ID, pythoncom.VT_LPWSTR))
        store.Commit()
        made.append(str(lnk))
    return "Created:\n" + "\n".join(made)


def install_jellyfin() -> str:
    """Build the Jellyfin plugin against the installed server and put it in its plugins folder."""
    import re
    import subprocess

    server_info()  # tells the plugin how to reach and start Kotokasane, and where the overlay files are
    project = Path(__file__).resolve().parent.parent / "jellyfin"
    version = re.search(r"<Version>(.+?)</Version>", (project / "Jellyfin.Plugin.Kotokasane.csproj").read_text("utf-8"))[1]
    r = subprocess.run(["dotnet", "build", "-c", "Release", "-v", "q", "--nologo"], cwd=project, capture_output=True, text=True)
    if r.returncode:
        return "The plugin didn't build:\n" + r.stdout[-2000:]
    plugins = Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "Jellyfin" / "Server" / "plugins"
    if not plugins.is_dir():
        return f"Jellyfin Server not found ({plugins})"
    dest = plugins / f"Kotokasane_{version}"
    dest.mkdir(exist_ok=True)
    try:
        shutil.copy2(project / "bin/Release/net9.0/Jellyfin.Plugin.Kotokasane.dll", dest)
    except PermissionError:
        return "Jellyfin Server is using the plugin file: stop the server (tray icon), then run this again."
    return f"Installed {dest}.\nRestart Jellyfin Server (tray icon), then look for the 言 button while a video plays."
