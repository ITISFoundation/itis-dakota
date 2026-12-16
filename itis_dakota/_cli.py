"""Windows launcher for dakota.exe, which lives next to its DLLs."""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

# The relocated exe no longer finds the venv's pyvenv.cfg, so its embedded
# Python gets this interpreter's exact sys.path (order and isolation); the
# addsitedir pass only runs .pth import hooks, e.g. editable-install finders.
_SITECUSTOMIZE = """\
import os
import site
import sys

_dirs = [d for d in os.environ.pop("ITIS_DAKOTA_SYS_PATH", "").split(os.pathsep) if d]
if _dirs:
    sys.path[:] = _dirs
    for _d in _dirs:
        site.addsitedir(_d)
"""


def main() -> None:
    exe = Path(__file__).resolve().parent.parent / "itis_dakota.libs" / "dakota.exe"
    env = dict(os.environ)
    env["PATH"] = os.pathsep.join(filter(None, [env.get("PATH"), sys.base_prefix]))
    env["ITIS_DAKOTA_SYS_PATH"] = os.pathsep.join(filter(os.path.exists, sys.path))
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
