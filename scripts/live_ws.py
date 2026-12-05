#!/usr/bin/env python3
"""Ubica el workspace "vivo": el checkout que tiene los datos gitignored (config.sh, Business/, memory/).

Las corridas autónomas arrancan en un git worktree creado desde master: ahí Business/, memory/ y
projects/ están vacíos y cada corrida gastaba 3-4 turnos descubriendo que lo real vive en el checkout
principal. Orden: $MSOFTIA_WS → este repo si tiene config.sh → el worktree principal (padre de
`git rev-parse --git-common-dir`) si tiene config.sh → este repo.

Uso como módulo: `from live_ws import live_ws`; como CLI imprime la ruta.
"""
import os
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)


def live_ws(start=REPO):
    env = os.environ.get("MSOFTIA_WS")
    if env and os.path.isdir(env):
        return os.path.abspath(env)
    if os.path.isfile(os.path.join(start, "config.sh")):
        return start
    try:
        common = subprocess.run(["git", "-C", start, "rev-parse", "--path-format=absolute", "--git-common-dir"],
                                capture_output=True, text=True, timeout=5).stdout.strip()
        main = os.path.dirname(common) if common.endswith("/.git") else ""
        if main and os.path.isfile(os.path.join(main, "config.sh")):
            return main
    except (OSError, subprocess.SubprocessError):
        pass
    return start


if __name__ == "__main__":
    print(live_ws())
