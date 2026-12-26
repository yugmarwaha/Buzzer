"""Run real migration commands in fresh children of a preloaded Linux interpreter."""

from __future__ import annotations

import multiprocessing
import os
import runpy
import subprocess
import sys
import tempfile
from pathlib import Path

_BACKEND = Path(__file__).resolve().parents[3] / "backend"


def _invoke(command, env, stdout, stderr):
    os.chdir(_BACKEND)
    os.environ.update(env)
    # App imports must happen after selecting the scratch DB and map file.
    with open(stdout, "w") as out, open(stderr, "w") as err:
        # Alembic also writes to streams captured at import time.
        os.dup2(out.fileno(), 1)
        os.dup2(err.fileno(), 2)
        if command[0] == "alembic":
            from alembic.config import main

            main(argv=list(command[1:]))
        else:
            sys.argv = list(command[2:])
            runpy.run_module(command[2], run_name="__main__")


def run(command, env):
    # Preload libraries only. The fork server never imports app settings or
    # opens a database connection, and no child is reused across commands.
    ctx = multiprocessing.get_context("forkserver")
    ctx.set_forkserver_preload(["alembic.config", "fastapi", "pydantic_settings", "asyncmy"])
    with tempfile.TemporaryDirectory() as directory:
        out, err = Path(directory) / "stdout", Path(directory) / "stderr"
        child = ctx.Process(target=_invoke, args=(command, env, out, err))
        child.start()
        child.join(60)
        if child.is_alive():
            child.kill()
            child.join()
            raise subprocess.TimeoutExpired(command, 60)
        return subprocess.CompletedProcess(command, child.exitcode, out.read_text(), err.read_text())
