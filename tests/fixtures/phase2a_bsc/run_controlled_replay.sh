#!/bin/sh
# Replay the tiny BSC fixture with the preloaded, pinned RV-Bench compiler image.
set -eu

image=sha256:7aebc8b99f99d4d516b79edb7d0d39d2b1cb1fb6db412712bb550a7e1d697e2c
repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../../.." && pwd)
work=$(mktemp -d -t discover-bsc-replay-XXXXXX)
container=
cleanup() {
    if [ -n "$container" ]; then docker rm "$container" >/dev/null 2>&1 || :; fi
    chmod -R u+w "$work/bsc" 2>/dev/null || :
    python - "$work" <<'PY'
import shutil
import sys
shutil.rmtree(sys.argv[1])
PY
}
trap cleanup EXIT HUP INT TERM

docker image inspect "$image" >/dev/null
container=$(docker create --network none --entrypoint /bin/true "$image")
docker cp "$container:/rv-bench/toolchain/bsc" "$work/bsc"
docker rm "$container" >/dev/null
container=
chmod -R a-w "$work/bsc"
cd "$repo_root"
DISCOVER_PHASE2A_BSC_ROOT="$work/bsc" PYTHONPATH=. python -m pytest -q tests/test_bluespec_real_replay.py --tb=short -rs
