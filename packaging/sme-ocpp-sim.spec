# PyInstaller spec (onefile). Build from the repo root:
#   pyinstaller packaging/sme-ocpp-sim.spec --noconfirm
# SPECPATH is the directory of this spec file (packaging/).
#
# sme-sim-common ships a PyInstaller hook (pyinstaller40 entry point) that collects its own static
# files (shell / vendor / common i18n) and the uvicorn / multipart / yaml / websockets hidden imports.
# Do NOT list those here. Only add what belongs to this product.
#
# No protocol library data: the OCPP-J RPC layer and message models are in-house, and the `ocpp`
# package is a dev-only test peer, so there is no collect_data_files("ocpp") / collect_submodules.
# cryptography (runtime dependency since v0.2 M8) is collected by the hook in pyinstaller-hooks-contrib.
# openpyxl (Excel import / export, v0.2 M10, via sme-sim-common[xlsx]) is imported lazily inside functions;
# it is listed as a hidden import so the executable never misses it.
# The mcp SDK (POST /mcp, v0.2.2, via sme-sim-common[mcp]) is bundled by the sme-sim-common hook (1.3.0+) when it
# is installed in the build environment, which `pip install .` guarantees. Do NOT list it here.
import importlib.util
import os
import sys
from PyInstaller.utils.hooks import collect_submodules

root = os.path.abspath(os.path.join(SPECPATH, ".."))

datas = [
    # Product static files (index.html, app.js, style.css, i18n/, favicon)
    (os.path.join(root, "sme_ocpp_sim", "static"), "sme_ocpp_sim/static"),
    # OCPP 2.1 JSON schemas (CC BY-ND 4.0, verbatim; see THIRD-PARTY-NOTICES)
    (os.path.join(root, "sme_ocpp_sim", "schemas"), "sme_ocpp_sim/schemas"),
    # Demo config, beside the package as in the source tree and the Docker image
    (os.path.join(root, "configs", "demo-site.yaml"), "configs"),
    (os.path.join(root, "configs", "mini-csms-demo.yaml"), "configs"),
    # Built-in scenarios (scenario run builtin:<name>, GET /api/scenarios/builtin)
    (os.path.join(root, "scenarios"), "scenarios"),
    (os.path.join(root, "LICENSE"), "."),
    (os.path.join(root, "THIRD-PARTY-NOTICES"), "."),
    # License of the embedded CPython runtime, with the notices of the libraries the Windows build bundles
    # (OpenSSL, libffi, ...). THIRD-PARTY-NOTICES points here; release.yml also uploads it as PYTHON-LICENSE.txt.
    (os.path.join(sys.base_prefix, "LICENSE.txt"), "licenses/python"),
]
if not os.path.isfile(datas[-1][0]):
    raise SystemExit(f"CPython license not found: {datas[-1][0]}")

a = Analysis(
    [os.path.join(root, "packaging", "entry.py")],
    pathex=[root],
    datas=datas,
    # Version adapters (sme_ocpp_sim.protocol.v16, ...) are imported by name at runtime
    hiddenimports=collect_submodules("sme_ocpp_sim") + ["openpyxl"]
    # sftp:// transfers (optional extra "sftp"): bundled when paramiko is installed in the build environment
    + (collect_submodules("paramiko") if importlib.util.find_spec("paramiko") else []),
    excludes=["tkinter"],
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="sme-ocpp-sim",
    console=True,
    upx=False,
)
