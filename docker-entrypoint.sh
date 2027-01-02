#!/bin/sh
set -eu

SEED_DIR="/app/models/mobileclip-s0"
TARGET_DIR="${NINE_MODEL_DIR:-$SEED_DIR}"
MODEL_ID_FILE=".nine-model-id"

needs_seed=0
if [ "$TARGET_DIR" != "$SEED_DIR" ] && [ -f "$SEED_DIR/vision_model.onnx" ]; then
    if [ ! -f "$TARGET_DIR/vision_model.onnx" ]; then
        needs_seed=1
    elif [ -f "$SEED_DIR/$MODEL_ID_FILE" ]; then
        seed_id=$(cat "$SEED_DIR/$MODEL_ID_FILE" 2>/dev/null || true)
        target_id=""
        if [ -f "$TARGET_DIR/$MODEL_ID_FILE" ]; then
            target_id=$(cat "$TARGET_DIR/$MODEL_ID_FILE" 2>/dev/null || true)
        fi
        if [ "$target_id" != "$seed_id" ]; then
            needs_seed=1
        fi
    fi
fi

copy_seed_contents() {
    for src in "$SEED_DIR"/* "$SEED_DIR"/.[!.]* "$SEED_DIR"/..?*; do
        [ -e "$src" ] || continue
        cp -a "$src" "$TARGET_DIR"/ || return 1
    done
}

if [ "$needs_seed" -eq 1 ]; then
    echo "nine model: initializing $TARGET_DIR from baked seed $SEED_DIR" >&2
    if mkdir -p "$TARGET_DIR" && copy_seed_contents; then
        echo "nine model: seeded $TARGET_DIR" >&2
    else
        echo "nine model: warning: failed to seed $TARGET_DIR; nine solver may fall back" >&2
    fi
fi

exec "$@"
