#!/usr/bin/env bash
# Linux, after conda activate behavior. All start arguments go to the controller.
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
umask 077
mkdir -p runtime
pidfile=runtime/behavior.pid
log=runtime/behavior.log
command=${1:-status}
case "$command" in
    start) shift ;;
    status|stop) [[ $# -le 1 ]] || { echo "Only start accepts options" >&2; exit 2; } ;;
    *) echo "Usage: bash behavior.sh {start [serve options]|status|stop}" >&2; exit 2 ;;
esac

# Serialize management commands. Only the controller inherits the lifetime lock.
exec 9>>runtime/behavior.manager.lock
flock 9
exec 8>>runtime/behavior.lock
if flock -n 8; then
    if [[ $command != start ]]; then
        echo "Not running"
        [[ $command == stop ]]
        exit
    fi
    nohup python -Bu -m behavior_runtime serve "$@" </dev/null >>"$log" 2>&1 9>&- &
    echo "$!" >"$pidfile"
    sleep .2
fi

# Pin the process before checking its identity, including the inherited lock.
# A stale PID must never target another controller or the simulator.
# The server's Conda build omits Linux pidfd support. Use the system Python
# only for process management. The runtime above still uses the active env.
/usr/bin/python3 -B - "$command" "$pidfile" "$log" <<'PY'
import os
from pathlib import Path
import signal
import sys

command, pidfile, log = sys.argv[1:]
try:
    pid = int(Path(pidfile).read_text().strip())
    handle = os.pidfd_open(pid)
    proc = Path("/proc") / str(pid)
    argv = (proc / "cmdline").read_bytes().split(b"\0")
    if (argv[:5] != [b"python", b"-Bu", b"-m", b"behavior_runtime", b"serve"]
            or not (proc / "cwd").samefile(".")
            or not (proc / "fd/8").samefile("runtime/behavior.lock")):
        raise ValueError("process identity mismatch")
    if command == "stop":
        signal.pidfd_send_signal(handle, signal.SIGTERM)
        print(f"Stopping PID {pid}")
    else:
        print(f"Running PID {pid}, log {log}")
except (OSError, ValueError, OverflowError) as exc:
    sys.exit(f"No verified controller ({exc}). Check {log}")
PY
