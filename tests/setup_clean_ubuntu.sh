#!/usr/bin/env bash
# Tests setup.sh on a clean Ubuntu 24.04, where PyYAML is not installed yet.
# Needs internet. The apt part is real. "docker" is a small stand-in that only
# prints its arguments, because we do not want to hand over the Docker socket.
set -euo pipefail
cd "$(dirname "$0")/.."

docker run --rm -i -v "$PWD:/repo:ro" ubuntu:24.04 bash -s <<'INSIDE'
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq && apt-get install -y -qq sudo >/dev/null 2>&1
if /usr/bin/python3 -c "import yaml" 2>/dev/null; then echo "FAIL: PyYAML already there"; exit 1; fi

# Stand-in for docker. "docker info" only works as root, like for a user who is
# not in the docker group, so this also tests the "sudo docker" path.
cat >/usr/bin/docker <<'FAKE'
#!/bin/sh
[ "$1" = info ] && [ "$(id -u)" != 0 ] && exit 1
echo "fake docker (uid $(id -u)): $*"
FAKE
chmod +x /usr/bin/docker
useradd -m tester
mkdir /home/tester/repo
cp /repo/setup.sh /repo/Dockerfile /repo/container_helper.py /home/tester/repo/
chown -R tester /home/tester/repo

echo "--- user without sudo rights: must stop with a message, not ask"
if su tester -c "timeout 20 /home/tester/repo/setup.sh" </dev/null; then
    echo "FAIL: should have stopped"; exit 1
fi

echo "--- user with sudo rights"
echo "tester ALL=(ALL) NOPASSWD:ALL" >/etc/sudoers.d/tester
su tester -c /home/tester/repo/setup.sh </dev/null >/tmp/log 2>&1 || { cat /tmp/log; exit 1; }
grep -E "^\[|fake docker|finished" /tmp/log
su tester -c "/usr/bin/python3 -c 'import yaml; print(\"PyYAML\", yaml.__version__)'"
echo "PASS"
INSIDE
