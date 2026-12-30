#!/bin/sh
set -eu

SEED_DIR="/app/models/clip-vit-base-patch32"
TARGET_DIR="${NINE_MODEL_DIR:-$SEED_DIR}"

if [ "$TARGET_DIR" != "$SEED_DIR" ] && [ ! -f "$TARGET_DIR/vision_model.onnx" ] && [ -f "$SEED_DIR/vision_model.onnx" ]; then
    echo "nine model: initializing $TARGET_DIR from baked seed $SEED_DIR" >&2
    if mkdir -p "$TARGET_DIR" && cp -a "$SEED_DIR"/. "$TARGET_DIR"/; then
        echo "nine model: seeded $TARGET_DIR" >&2
    else
        echo "nine model: warning: failed to seed $TARGET_DIR; nine solver may fall back" >&2
    fi
fi

exec "$@"