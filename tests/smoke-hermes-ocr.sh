#!/bin/sh
# Run in a disposable image as hermes:
# podman run --rm -i --user hermes --entrypoint sh IMAGE < tests/smoke-hermes-ocr.sh
set -eu

HOME=$(mktemp -d)
export HOME HERMES_HOME="$HOME"
hermes pm install --extra exa
"$HERMES_PYTHON" - <<'PYTHON'
from importlib.metadata import version
from pathlib import Path
import tomllib

from pm.environments import activate_dependencies, selected_venv

project = Path("/opt/hermes")
activate_dependencies(project)
import exa_py, pdf2image, pytesseract

venv = selected_venv(project)
assert venv != project / ".venv", "expected a managed generation"
for module in (exa_py, pdf2image, pytesseract):
    assert Path(module.__file__).is_relative_to(venv), module.__file__
requirements = tomllib.loads((project / "pyproject.toml").read_text())["project"]["dependencies"]
for name in ("pdf2image", "pytesseract"):
    installed = f"{name}=={version(name)}"
    assert installed in requirements, installed
    print(installed)
PYTHON
