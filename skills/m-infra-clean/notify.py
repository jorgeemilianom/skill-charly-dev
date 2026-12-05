#!/usr/bin/env python3
"""Compatibilidad con el antiguo punto de entrada de avisos de m-infra-clean."""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "scripts"))
from notify import main


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("uso: notify.py <last-notify.json>")
    sys.exit(main(["--payload-file", sys.argv[1]]))
