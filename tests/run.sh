#!/usr/bin/env bash
# Runs all tests, four at a time. Exit code 0 means every test passed.
# The escape tests share one marker file on the host, so they stay together.
cd "$(dirname "$0")"

run_one() {
    log=$(timeout -k 5 120 /usr/bin/python3 "$1" $2 -v 2>&1)
    code=$?
    [ $code -eq 0 ] && echo "PASS $1 $2" || echo "FAIL $1 $2 (exit $code)"
    # Show details of failures, and the findings of the network test.
    if [ $code -ne 0 ] || [ "$1" = test_network.py ]; then echo "$log"; fi
    return $code
}
export -f run_one

{
    echo "test_escape.py"
    echo "test_network.py"
    echo "test_policy.py PolicyTests"
    echo "test_policy.py FuzzTests"
    # One line per test, for example: test_limits.py LimitTests.test_named_pipe
    for file in test_limits.py test_cleanup.py test_tools.py test_runner.py test_redteam.py; do
        awk -v file=$file '/^class / {split($2, name, "("); class = name[1]}
            /^    def test_/ {split($2, name, "("); print file, class "." name[1]}' $file
    done
} | xargs -P 4 -L 1 bash -c 'run_one "$@"' _
failed=$?
# This one starts 7 agents by itself, so it runs alone.
run_one test_parallel.py || failed=1
[ $failed -eq 0 ] && echo "ALL PASSED" || { echo "SOME FAILED"; exit 1; }
