"""The ``python-modernize`` flavor: Python 3.9–3.15 language and standard library."""

from __future__ import annotations

from python_modernize.engine.flavor import PYTHON_AXIS, ToolFlavor
from python_modernize.engine.version import Version

PYTHON_COVERS = (Version((3, 9)), Version((3, 15)))

FLAVOR = ToolFlavor(
    name="python-modernize",
    package="python_modernize",
    version="0.1.0",
    subject="Python",
    primary_axis=PYTHON_AXIS,
    guidelines_title="python-modern-guidelines",
    docs_url="https://github.com/inzgiba/python-modernize",
)

__all__ = ["FLAVOR", "PYTHON_COVERS"]
