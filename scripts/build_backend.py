"""Generate the gRPC package before uv builds a distribution."""

import os
import subprocess
import sys

import uv_build
from uv_build import (
    prepare_metadata_for_build_editable,
    prepare_metadata_for_build_wheel,
)


def generate_bindings():
    # Use the interpreter that owns the isolated build requirements.
    subprocess.run(
        ["sh", "scripts/generate_bindings.sh"],
        check=True,
        env={**os.environ, "PYTHON": sys.executable},
    )


def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    generate_bindings()
    return uv_build.build_wheel(wheel_directory, config_settings, metadata_directory)


def build_editable(wheel_directory, config_settings=None, metadata_directory=None):
    generate_bindings()
    return uv_build.build_editable(wheel_directory, config_settings, metadata_directory)


def build_sdist(sdist_directory, config_settings=None):
    generate_bindings()
    return uv_build.build_sdist(sdist_directory, config_settings)
