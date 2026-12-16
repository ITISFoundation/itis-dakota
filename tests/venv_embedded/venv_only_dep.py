"""Stand-in for a dependency installed only in a virtualenv."""

import pathlib

import pth_only_dep


def evaluate(infodict):
    pathlib.Path("ran.txt").write_text("ok")
    return {"fns": [infodict["cv"][0] ** 2 * pth_only_dep.VALUE]}
