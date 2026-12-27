#!/bin/sh
set -eu

SEED_DIR="/app/models/clip-vit-base-patch32"
TARGET_DIR="${GRID_MODEL_DIR:-$SEED_DIR}"

if [ "$TARGET_DIR" != "$SEED_DIR" ] && [ ! -f "$TARGET_DIR/vision_model.onnx" ] && [ -f "$SEED_DIR/vision_model.onnx" ]; then
    echo "grid model: initializing $TARGET_DIR from baked seed $SEED_DIR" >&2
    if mkdir -p "$TARGET_DIR" && cp -a "$SEED_DIR"/. "$TARGET_DIR"/; then
        echo "grid model: seeded $TARGET_DIR" >&2
    else
        echo "grid model: warning: failed to seed $TARGET_DIR; grid solver may fall back" >&2
    fi
fi

exec "$@"