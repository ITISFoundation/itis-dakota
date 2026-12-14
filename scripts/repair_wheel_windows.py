#!/usr/bin/env python3
"""Windows wheel repair: delvewheel for pyd and exe, one mangled DLL set."""

from __future__ import annotations

import argparse
import base64
import configparser
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

import pefile

MSYS_UCRT64_BIN = r"C:\msys64\ucrt64\bin"


def dll_imports(pe_path: Path) -> set[str]:
    """Direct DLL import names of a PE file, lowercased."""
    pe = pefile.PE(str(pe_path), fast_load=True)
    try:
        pe.parse_data_directories(
            directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"]]
        )
        if not hasattr(pe, "DIRECTORY_ENTRY_IMPORT"):
            return set()
        return {e.dll.decode(errors="ignore").lower() for e in pe.DIRECTORY_ENTRY_IMPORT}
    finally:
        pe.close()


def is_system_dll(name: str) -> bool:
    """A DLL that Windows itself provides (never vendored)."""
    if name.startswith(("api-ms-", "ext-ms-")):
        return True
    sys32 = Path(os.environ.get("WINDIR", r"C:\Windows")) / "System32"
    return (sys32 / name).exists()


def strip_pe(path: Path) -> bool:
    """Run GNU ``strip -s`` over one PE file (removes symtab/debug info and,
    for mingw links, the COFF symtab file overlay). Returns True on success."""
    strip_bin = Path(MSYS_UCRT64_BIN) / "strip.exe"
    if not strip_bin.exists():
        strip_bin = Path("strip")  # fall back to PATH
    try:
        subprocess.run([str(strip_bin), "-s", str(path)], check=True)
        return True
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"warning: strip failed on {path.name}: {exc}")
        return False


def prestrip_wheel(wheel: Path, dest_dir: Path) -> Path:
    """Strip every exe/dll/pyd inside the wheel before delvewheel runs.

    Two reasons, both product-quality: (a) delvewheel can only mangle a
    dependent once its PE overlay is gone (GNU ld's COFF symtab overlay is
    exactly what blocked B25), and (b) unstripped mingw PEs put the wheel
    over PyPI's default 60 MB per-file limit. Returns the stripped wheel's
    path (the input file is left untouched)."""
    out = dest_dir / wheel.name
    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        with zipfile.ZipFile(wheel) as zf:
            zf.extractall(td_path)
        pes = [
            p
            for p in td_path.rglob("*")
            if p.suffix.lower() in {".exe", ".dll", ".pyd"}
        ]
        stripped = 0
        for pe in pes:
            before = pe.stat().st_size
            if strip_pe(pe):
                stripped += before - pe.stat().st_size
        rewrite_record(td_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
            for p in sorted(td_path.rglob("*")):
                if p.is_file():
                    zf.write(p, p.relative_to(td_path).as_posix())
        print(
            f"pre-stripped {len(pes)} PE files"
            f" ({stripped / 1048576:.1f} MiB smaller) -> {out.name}"
        )
    return out


def repair_with_delvewheel(wheel: Path, dest_dir: Path, extra_path: list[str]) -> Path:
    env = dict(os.environ)
    env["PATH"] = os.pathsep.join(extra_path + [env.get("PATH", "")])
    # Default name mangling ON (published-wheel hygiene: vendored DLLs get
    # hash-suffixed names so no package ever binds another's bare-name DLL).
    # --strip lets delvewheel itself strip any dependent whose overlay blocks
    # mangling (our own PEs were already pre-stripped; this covers the rest);
    # GNU strip resolves via MSYS_UCRT64_BIN prepended above.
    subprocess.run(
        [
            sys.executable,
            "-m",
            "delvewheel",
            "repair",
            "--strip",
            "--analyze-existing-exes",
            "-w",
            str(dest_dir),
            str(wheel),
        ],
        check=True,
        env=env,
    )
    repaired = dest_dir / wheel.name
    if not repaired.exists():
        raise SystemExit(f"delvewheel did not produce {repaired}")
    return repaired


EXE_CARRIER = "itis_dakota/_bin/dakota.exe"
LIBS_DIR = "itis_dakota.libs"
LAUNCHER_ENTRY = "dakota = itis_dakota._cli:main"


def unpack_for_delvewheel(wheel: Path, dll_dir: Path, dest_dir: Path) -> Path:
    """Move scripts DLLs to dll_dir, park dakota.exe where delvewheel sees it."""
    out = dest_dir / wheel.name
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        with zipfile.ZipFile(wheel) as zf:
            zf.extractall(td_path)
        scripts = next(td_path.glob("*.data/scripts"), None)
        if scripts is None or not (scripts / "dakota.exe").is_file():
            raise SystemExit("dakota.exe not found in wheel *.data/scripts")
        extra = [
            p.name for p in scripts.iterdir() if p.suffix.lower() not in {".dll", ".exe"}
        ]
        if extra or [p for p in scripts.glob("*.exe") if p.name != "dakota.exe"]:
            raise SystemExit(f"unexpected files in wheel *.data/scripts: {extra}")
        dll_dir.mkdir(parents=True, exist_ok=True)
        for dll in scripts.glob("*.dll"):
            shutil.move(str(dll), dll_dir / dll.name)
        carrier = td_path / EXE_CARRIER
        carrier.parent.mkdir(parents=True)
        shutil.move(str(scripts / "dakota.exe"), carrier)
        shutil.rmtree(scripts)
        rewrite_record(td_path)
        rezip(out, td_path)
    return out


def check_exe_closure(libs_dir: Path, exe: Path) -> None:
    """Hard-fail unless every DLL import reachable from exe resolves."""
    pool = {p.name.lower(): p for p in libs_dir.glob("*.dll")}
    work = list(dll_imports(exe))
    seen: set[str] = set()
    missing: set[str] = set()
    while work:
        name = work.pop().lower()
        if name in seen or is_system_dll(name):
            continue
        seen.add(name)
        src = pool.get(name)
        if src is None:
            missing.add(name)
            continue
        work.extend(dll_imports(src))
    # Python DLLs are not vendored; the launcher puts them on PATH.
    tolerated = {m for m in missing if re.fullmatch(r"python\d{1,3}t?\.dll", m)}
    hard = missing - tolerated
    if hard:
        raise SystemExit(
            f"dakota.exe needs DLLs not found in {libs_dir.name}: {sorted(hard)}"
        )
    if tolerated:
        print(f"note: venv-provided python DLL imports: {sorted(tolerated)}")
    print(f"dakota.exe closure OK: {len(seen) - len(missing)} DLL(s) resolved")


def register_launcher(dist_info: Path) -> None:
    """Add the dakota console script to entry_points.txt."""
    path = dist_info / "entry_points.txt"
    cfg = configparser.ConfigParser(delimiters=("=",))
    cfg.optionxform = str
    if path.exists():
        cfg.read_string(path.read_text())
    if not cfg.has_section("console_scripts"):
        cfg.add_section("console_scripts")
    name, _, target = LAUNCHER_ENTRY.partition(" = ")
    cfg["console_scripts"][name] = target
    with path.open("w", newline="\n") as fh:
        cfg.write(fh)


def finalize_exe(wheel_path: Path) -> None:
    """Move the mangled exe next to its DLLs and register the launcher."""
    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        with zipfile.ZipFile(wheel_path) as zf:
            zf.extractall(td_path)

        carrier = td_path / EXE_CARRIER
        libs_dir = td_path / LIBS_DIR
        if not carrier.is_file() or not libs_dir.is_dir():
            raise SystemExit(f"delvewheel output lacks {EXE_CARRIER} or {LIBS_DIR}/")
        if not (td_path / "itis_dakota" / "_cli.py").is_file():
            raise SystemExit("itis_dakota/_cli.py (dakota launcher) missing in wheel")
        exe = libs_dir / "dakota.exe"
        shutil.move(str(carrier), exe)
        carrier.parent.rmdir()
        check_exe_closure(libs_dir, exe)
        register_launcher(next(td_path.glob("*.dist-info")))

        rewrite_record(td_path)
        rezip(wheel_path, td_path)
        print(f"moved dakota.exe into {LIBS_DIR}/ in {wheel_path.name}")


def rewrite_record(root: Path) -> None:
    dist_info = next(root.glob("*.dist-info"))
    lines = []
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root).as_posix()
        if p.parent == dist_info and p.name == "RECORD":
            lines.append(f"{rel},,")
            continue
        data = p.read_bytes()
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=")
        lines.append(f"{rel},sha256={digest.decode()},{len(data)}")
    (dist_info / "RECORD").write_text("\n".join(lines) + "\n", newline="\n")


def rezip(wheel_path: Path, root: Path) -> None:
    tmp = wheel_path.with_suffix(".tmp.whl")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(root.rglob("*")):
            if p.is_file():
                zf.write(p, p.relative_to(root).as_posix())
    tmp.replace(wheel_path)


def verify_zip(wheel_path: Path) -> None:
    with zipfile.ZipFile(wheel_path) as zf:
        bad = zf.testzip()
        if bad:
            raise SystemExit(f"corrupted wheel entry: {bad}")
        print(f"zip verification passed for {wheel_path.name}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("dest_dir")
    ap.add_argument("wheel")
    args = ap.parse_args()

    wheel = Path(args.wheel).resolve()
    dest_dir = Path(args.dest_dir).resolve()
    dest_dir.mkdir(parents=True, exist_ok=True)

    scratch = Path(tempfile.mkdtemp())
    try:
        prestripped = prestrip_wheel(wheel, scratch / "stripped")
        dll_dir = scratch / "dlls"
        staged = unpack_for_delvewheel(prestripped, dll_dir, scratch / "carrier")
        repaired = repair_with_delvewheel(
            staged, dest_dir, [MSYS_UCRT64_BIN, str(dll_dir)]
        )
    finally:
        shutil.rmtree(scratch, ignore_errors=True)

    finalize_exe(repaired)
    verify_zip(repaired)


if __name__ == "__main__":
    main()
