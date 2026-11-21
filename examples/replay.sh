#!/usr/bin/env bash
# 只是为了照顾习惯 `bash examples/replay.sh` 的人。
# 真正的试跑器是 examples/replay.py（纯 Python，Windows / Linux / macOS 都能直接跑，
# 不依赖 bash、sed、mktemp）。两者不要各写一份，否则断言迟早对不上。
cd "$(dirname "$0")/.." || exit 1
exec python examples/replay.py "$@"
