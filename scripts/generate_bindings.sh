#!/bin/sh
set -eu

# Remove stale bindings when a schema disappears between builds.
output_dir=src/oran_sas/gen
schema_dir=src/oran_sas/proto
mkdir -p "$output_dir"
rm -f "$output_dir"/*_pb2.py "$output_dir"/*_pb2.pyi "$output_dir"/*_pb2_grpc.py "$output_dir"/*_pb2_grpc.pyi

# Task also requests type stubs. The runtime image needs only Python modules.
"${PYTHON:-python}" -m grpc_tools.protoc -I"$schema_dir" --python_out="$output_dir" --grpc_python_out="$output_dir" "$@" "$schema_dir"/*.proto

# Protoc emits top-level imports such as "import messages_pb2 as ...".
# Keep each imported name and alias, and resolve it inside oran_sas.gen.
"${PYTHON:-python}" - <<'PY'
import re
from pathlib import Path

for module in Path("src/oran_sas/gen").glob("*_pb2*.py"):
    source = re.sub(
        r"^import ([a-z_]*_pb2)",
        r"from . import \1",
        module.read_text(),
        flags=re.MULTILINE,
    )
    module.write_text(source)
PY
touch "$output_dir/__init__.py"
