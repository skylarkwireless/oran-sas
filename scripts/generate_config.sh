#!/bin/bash
set -eu

CONFIG_FILE="${HOME}/sas_config.yaml"

if [ -f "$CONFIG_FILE" ]; then
    echo "Config already exists: $CONFIG_FILE"
    exit 0
fi

# Copy the same starter that ships in the simulator image.
cp "$(dirname "$0")/../sas_config.yaml" "$CONFIG_FILE"

echo "Created: $CONFIG_FILE"
