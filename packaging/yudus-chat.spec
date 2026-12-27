# PyInstaller spec: one folder (dist/Yudus Chat) with two executables sharing it.
#   yudus-chat.exe          windowed: the standalone desktop app
#   yudus-chat-browser.exe  console: serves the app for a browser tab (--help for options)
# (no .exe on macOS and Linux). Build with build.bat or build.sh, or: uv run --group build pyinstaller --noconfirm packaging/yudus-chat.spec
# ruff: noqa
import importlib.util
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules, copy_metadata

from yudus_chat import build_info

ROOT = Path(SPECPATH).parent
PKG = ROOT / "backend" / "yudus_chat"

if not (PKG / "static" / "index.html").is_file():
    raise SystemExit("Frontend not built: run `npm run build` in frontend/ first")

datas = [(str(PKG / "static"), "yudus_chat/static"), (str(PKG / "icon.ico"), "yudus_chat"),
         (str(PKG / "browser" / "page.js"), "yudus_chat/browser"),
         (str(PKG / "elk" / "elk-worker.min.js"), "yudus_chat/elk"),
         (str(PKG / "elk" / "LICENSE.md"), "yudus_chat/elk")]

# The app can't ask git which commit it was made from.
saved_build = ROOT / "build" / build_info.SAVED
saved_build.parent.mkdir(exist_ok=True)
saved_build.write_text(build_info.from_git(ROOT) or "", "utf-8")
datas.append((str(saved_build), "yudus_chat"))

binaries = []
hiddenimports = collect_submodules("yudus_chat") + collect_submodules("uvicorn")


def wanted(name):
    # mcp.cli exits on import without typer; tests and CLIs aren't needed.
    parts = name.split(".")
    return not ({"cli", "tests", "test"} & set(parts[1:]))


# Packages that load data files or plugins at run time. (pywebview ships its own hook.)
for pkg in (
    "trafilatura", "justext", "courlan", "htmldate", "dateparser", "tld",
    "ddgs", "primp", "mcp", "mcp_types", "certifi", "truststore", "resvg_py", "docx",
):
    if importlib.util.find_spec(pkg) is not None:
        d, b, h = collect_all(pkg, filter_submodules=wanted)
        datas += d
        binaries += b
        hiddenimports += h

# Versions read through importlib.metadata.
for dist in ("yudus-chat", "fastapi", "mcp", "pydantic", "ddgs", "trafilatura", "httpx2"):
    try:
        datas += copy_metadata(dist)
    except Exception:
        pass

a = Analysis(
    [str(ROOT / "packaging" / "entry.py")],
    pathex=[str(ROOT / "backend")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["PIL", "pptx", "tkinter", "matplotlib", "IPython", "pytest", "respx", "PyQt5", "PyQt6", "PySide6"],
    noarchive=False,
)
pyz = PYZ(a.pure)

common = dict(
    exclude_binaries=True,
    debug=False,
    strip=False,
    upx=False,
    icon=str(PKG / "icon.ico"),
)
app_exe = EXE(pyz, a.scripts, [], name="yudus-chat", console=False, **common)
cli_exe = EXE(pyz, a.scripts, [], name="yudus-chat-browser", console=True, **common)

coll = COLLECT(app_exe, cli_exe, a.binaries, a.datas, strip=False, upx=False, name="Yudus Chat")
