"""Windows launcher for dakota.exe, which lives next to its DLLs."""

import os
import subprocess
import sys
from pathlib import Path


def main() -> None:
    exe = Path(__file__).resolve().parent.parent / "itis_dakota.libs" / "dakota.exe"
    env = dict(os.environ)
    env["PATH"] = os.pathsep.join(filter(None, [env.get("PATH"), sys.base_prefix]))
    proc = subprocess.Popen([str(exe), *sys.argv[1:]], env=env)
    while True:
        try:
            sys.exit(proc.wait())
        except KeyboardInterrupt:
            continue
