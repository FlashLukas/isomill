# PyInstaller spec for the Windows release: a folder with isomill.exe.
# Build with packaging\build.ps1 (or: pyinstaller packaging\isomill.spec).
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH).parent

hidden = (
    collect_submodules("uvicorn")          # uvicorn picks its loop/protocol modules by name
    + collect_submodules("serial.tools")   # imported inside functions
    + ["serial"]
)

a = Analysis(
    [str(ROOT / "packaging" / "launcher.py")],
    pathex=[str(ROOT)],
    datas=[
        (str(ROOT / "isomill" / "www"), "isomill/www"),
    ],
    hiddenimports=hidden,
    excludes=["tkinter", "pytest", "PIL", "playwright", "setuptools"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="isomill",
    icon=str(ROOT / "isomill" / "www" / "icon.ico"),
    console=True,
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="isomill", upx=False)
