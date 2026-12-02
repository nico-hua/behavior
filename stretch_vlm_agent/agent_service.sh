#!/usr/bin/env bash
set -eu
umask 077
root="$(cd -- "$(dirname -- "$0")" && pwd)"
cd "$root"
runtime="$root/runtime/agent"
mkdir -p "$runtime"
python="${AGENT_PYTHON:-python3}"
exec 9>"$runtime/manager.lock"
flock 9

running() {
    [[ -r "$runtime/pid" ]] || return 1
    read -r pid < "$runtime/pid" || return 1
    [[ "$pid" =~ ^[0-9]+$ && -r "/proc/$pid/cmdline" ]] || return 1
    [[ "$(readlink -f -- "/proc/$pid/cwd")" == "$root" ]] || return 1
    local args
    args="$(tr '\0' '\n' < "/proc/$pid/cmdline")" || return 1
    grep -Fxq -- "-m" <<< "$args" && grep -Fxq -- "agent.main" <<< "$args"
}
health() {
    curl --noproxy '*' --unix-socket "$root/runtime/agent.sock" -fsS --max-time 2 http://localhost/health
}
start() {
    if running; then echo "Agent already running (PID $pid)"; return; fi
    nohup "$python" -Bu -m agent.main >>"$runtime/console.log" 2>&1 </dev/null 9>&- &
    pid=$!
    echo "$pid" > "$runtime/pid"
    for _ in {1..50}; do
        if running && health >/dev/null 2>&1; then echo "Agent ready (PID $pid)"; return; fi
        kill -0 "$pid" 2>/dev/null || break
        sleep .2
    done
    echo "Agent startup failed. Check $runtime/console.log" >&2
    return 1
}
stop() {
    if ! running; then echo 'Agent is stopped'; return; fi
    kill -TERM "$pid"
    for _ in {1..100}; do
        if ! running; then echo 'Agent stopped'; return; fi
        sleep .1
    done
    echo 'Agent is still stopping' >&2
    return 1
}
case "${1:-status}" in
    start) start ;;
    stop) stop ;;
    restart) stop; start ;;
    status) if running; then health; echo; else echo 'Agent is stopped'; exit 1; fi ;;
    *) echo "Usage: $0 {start|status|restart|stop}" >&2; exit 2 ;;
esac
