#!/usr/bin/env bash
set -eu
root="$(cd -- "$(dirname -- "$0")" && pwd)"
cd "$root"
mkdir -p records/sessions runtime
pidfile=runtime/service.pid
owns_process() {
    [[ -f "$pidfile" ]] || return 1
    read -r pid < "$pidfile" || return 1
    [[ "$pid" =~ ^[0-9]+$ && -r "/proc/$pid/cmdline" ]] || return 1
    [[ "$(readlink -f -- "/proc/$pid/cwd")" == "$root" ]] || return 1
    local args
    args="$(tr '\0' '\n' < "/proc/$pid/cmdline")" || return 1
    if grep -Fxq -- "-m" <<< "$args" && grep -Fxq -- "robot.serve" <<< "$args"; then return 0; fi
    grep -Fqx -- "$root/service.sh" <<< "$args" && grep -Fqx -- worker <<< "$args"
}
case "${1:-status}" in
start)
    exec 9>runtime/manager.lock
    flock 9
    if owns_process; then echo "Already running: PID $pid"; exit 0; fi
    if ! (exec 8>>runtime/gpu-1.lock; flock -n 8); then echo 'GPU 1 reserved by another demo' >&2; exit 1; fi
    dir="$(mktemp -d "$root/records/sessions/$(date -u +%Y%m%dT%H%M%SZ)-XXXXXX")"
    ln -sfn "$dir" runtime/latest
    nohup "$root/service.sh" worker "$dir" </dev/null >"$dir/console.log" 2>&1 9>&- &
    echo "$!" > "$pidfile"
    echo "Starting session $dir (PID $!)"
    ;;
worker)
    exec 8>>runtime/gpu-1.lock
    flock -n 8 || { echo 'GPU 1 already reserved' >&2; exit 1; }
    ulimit -c 0
    export OMNIGIBSON_GPU_ID=1 TORCH_COMPILE_DISABLE=1 OMP_NUM_THREADS=4 OPENBLAS_NUM_THREADS=2 PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
    source /home/yousatech/miniconda3/etc/profile.d/conda.sh
    conda activate /home/yousatech/miniconda3/envs/behavior
    export STRETCH_OVERVIEW_FILE="${STRETCH_OVERVIEW_FILE:-$root/runtime/overview.jpg}"
    exec python -u -m robot.serve --session "$2"
    ;;
status)
    if owns_process; then echo "Running PID $pid"; curl --noproxy '*' -sS --max-time 3 http://127.0.0.1:18765/status || true; echo; else echo "Not running"; exit 1; fi
    ;;
stop)
    exec 9>runtime/manager.lock
    flock 9
    if owns_process; then kill -TERM "$pid"; echo "Stopping PID $pid"; else echo "Not running"; fi
    ;;
*) echo 'Usage: ./service.sh {start|status|stop}' >&2; exit 2 ;;
esac
