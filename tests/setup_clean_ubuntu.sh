#!/usr/bin/env bash
# Tests setup.sh on a clean Ubuntu 24.04, where PyYAML is not installed yet.
# Needs internet. The apt part is real. "docker" is a small stand-in that only
# prints its arguments, because we do not want to hand over the Docker socket.
# The three scenarios run side by side, each in its own container.
cd "$(dirname "$0")/.."

inside=$(cat <<'INSIDE'
set -euo pipefail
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
[ "$1" = no-sudo ] || echo "tester ALL=(ALL) NOPASSWD:ALL" >/etc/sudoers.d/tester

case "$1" in
installs)   # another program holds the two apt locks, one after the other
    python3 -c '
import fcntl, time
for name in ("/var/lib/apt/lists/lock", "/var/lib/dpkg/lock-frontend"):
    with open(name, "w") as f:
        fcntl.lockf(f, fcntl.LOCK_EX); time.sleep(7)' &
    sleep 1 ;;
bad-source) # apt itself fails, and we must see why
    echo "deb http://127.0.0.1:1/ nowhere main" >/etc/apt/sources.list.d/bad.list
    echo 'APT::Update::Error-Mode "any";' >/etc/apt/apt.conf.d/99strict ;;
esac

code=0
su tester -c "timeout 150 /home/tester/repo/setup.sh" </dev/null >/tmp/log 2>&1 || code=$?
grep -E "^\[|^[EW]:|^setup.sh|fake docker|finished" /tmp/log

case "$1" in
installs)
    [ $code = 0 ] && grep -q "Could not get lock /var/lib/apt/lists" /tmp/log \
        && su tester -c "/usr/bin/python3 -c 'import yaml'" ;;
no-sudo)
    [ $code != 0 ] && grep -q "this needs root" /tmp/log ;;
bad-source)
    [ $code != 0 ] && grep -q "127.0.0.1" /tmp/log && ! grep -q "needs root" /tmp/log ;;
esac && echo PASS
INSIDE
)

# Ubuntu plus the two things our scenarios need. Docker keeps this image, so
# only the first run has to download it.
docker build -q -t agentbox-setup-test - >/dev/null <<'BASE' || exit 1
FROM ubuntu:24.04
RUN apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq sudo python3
BASE

logs=$(mktemp -d)
trap 'rm -rf "$logs"' EXIT
for scenario in installs no-sudo bad-source; do
    docker run --rm -v "$PWD:/repo:ro" agentbox-setup-test \
        bash -c "$inside" _ $scenario >"$logs/$scenario" 2>&1 </dev/null &
done
wait
failed=0
for scenario in installs no-sudo bad-source; do
    echo "=== $scenario"; cat "$logs/$scenario"
    [ "$(tail -1 "$logs/$scenario")" = PASS ] || { echo FAIL; failed=1; }
done
exit $failed
