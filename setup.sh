#!/usr/bin/env bash
# Installs what AgentBox needs. Asks no questions and is safe to run again.
# After this has finished, nothing needs internet access.
set -euo pipefail
cd "$(dirname "$0")"

IMAGE="agentbox-sandbox:latest"

fail() { echo "setup.sh: $*" >&2; exit 1; }

# Run a command as root. "sudo -n" fails instead of asking for a password.
# Try "sudo -n true" first, so that a failing command shows its own error.
as_root() {
    if [ "$(id -u)" -eq 0 ]; then
        "$@"
    else
        sudo -n true 2>/dev/null \
            || fail "this needs root: run 'sudo -v' first, then ./setup.sh again"
        sudo -n "$@"
    fi
}

echo "[1/3] Checking Python and PyYAML"
if ! /usr/bin/python3 -c "import yaml" 2>/dev/null; then
    # A fresh machine may be installing updates by itself, so wait for its lock.
    APT=(env LC_ALL=C DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=120)
    # That option does not cover the lock of "update", so try again ourselves.
    for try in $(seq 24); do
        if output=$(as_root "${APT[@]}" update -q 2>&1); then break; fi
        echo "$output" >&2
        [[ "$output" == *"Could not get lock"* ]] || fail "apt-get update failed"
        [ "$try" -lt 24 ] || fail "apt is still locked after two minutes"
        sleep 5
    done
    as_root "${APT[@]}" install -y -q python3 python3-yaml
fi
/usr/bin/python3 -c "import yaml" || fail "PyYAML is still missing"

echo "[2/3] Building the sandbox image"
command -v docker >/dev/null || fail "Docker is not installed"
if docker info >/dev/null 2>&1; then
    DOCKER=(docker)
else
    # This user may not be in the docker group yet, so go through sudo.
    DOCKER=(as_root docker)
fi
"${DOCKER[@]}" build -t "$IMAGE" .

echo "[3/3] Testing the image"
"${DOCKER[@]}" run --rm --network none --read-only --cap-drop ALL \
    --security-opt no-new-privileges --user 1000:1000 \
    "$IMAGE" python3 -c "print('sandbox image works')"

echo "Setup finished."
