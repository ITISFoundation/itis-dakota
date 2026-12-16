"""Windows launcher for dakota.exe, which lives next to its DLLs."""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

# The relocated exe no longer finds the venv's pyvenv.cfg, so its embedded
# Python gets this interpreter's site dirs, including their .pth files.
_SITECUSTOMIZE = """\
import os
import site

for _d in os.environ.pop("ITIS_DAKOTA_SITE_DIRS", "").split(os.pathsep):
    if _d:
        site.addsitedir(_d)
"""


def main() -> None:
    exe = Path(__file__).resolve().parent.parent / "itis_dakota.libs" / "dakota.exe"
    env = dict(os.environ)
    env["PATH"] = os.pathsep.join(filter(None, [env.get("PATH"), sys.base_prefix]))
    env["ITIS_DAKOTA_SITE_DIRS"] = os.pathsep.join(filter(os.path.isdir, sys.path))
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "sitecustomize.py").write_text(_SITECUSTOMIZE)
        env["PYTHONPATH"] = os.pathsep.join(
            filter(None, [tmp, env.get("PYTHONPATH")])
        )
        proc = subprocess.Popen([str(exe), *sys.argv[1:]], env=env)
        while True:
            try:
                sys.exit(proc.wait())
            except KeyboardInterrupt:
                continue
