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
import subprocess
import sys
from PyInstaller.utils.hooks import collect_submodules

root = os.path.abspath(os.path.join(SPECPATH, ".."))

# Full license texts (THIRD-PARTY-LICENSES.txt, not committed) of everything the exe bundles: this
# package and its requirement closure in the build environment, paramiko and its requirements when the
# sftp extra is installed (the generator does not follow the extras of --dist), the PyInstaller bootloader
# and CPython (incl. OpenSSL / libffi ... of the Windows build). Regenerated on every build so it never lags
# behind the dependencies (see sme-sim-common templates/CHECKLIST.md section 4). release.yml runs the same command.
has_sftp = importlib.util.find_spec("paramiko") is not None
third_party_licenses = os.path.join(root, "build", "third-party", "THIRD-PARTY-LICENSES.txt")
subprocess.run(
    [sys.executable, "-m", "sme_sim_common.third_party_licenses", "--dist", "sme-ocpp-sim"]
    + (["--dist", "paramiko"] if has_sftp else [])
    + ["--extra-dist", "pyinstaller", "-o", third_party_licenses],
    check=True,
)
if not os.path.isfile(third_party_licenses):
    raise SystemExit(f"third-party license texts not generated: {third_party_licenses}")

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
    # MIT license, third-party notices (hand-written summary) and full license texts (generated above),
    # at the root of the bundle
    (os.path.join(root, "LICENSE"), "."),
    (os.path.join(root, "THIRD-PARTY-NOTICES"), "."),
    (third_party_licenses, "."),
]

a = Analysis(
    [os.path.join(root, "packaging", "entry.py")],
    pathex=[root],
    datas=datas,
    # Version adapters (sme_ocpp_sim.protocol.v16, ...) are imported by name at runtime
    hiddenimports=collect_submodules("sme_ocpp_sim") + ["openpyxl"]
    # sftp:// transfers (optional extra "sftp"): bundled when paramiko is installed in the build environment
    + (collect_submodules("paramiko") if has_sftp else []),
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
