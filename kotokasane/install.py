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
