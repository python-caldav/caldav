#!/bin/bash
# Container entrypoint: bring up the four processes a Bedework demo needs
# (apacheds, h2, opensearch, wildfly) and stay attached to wildfly.
#
# bwstartall.sh does the same thing, but it gives us no way to wait for
# opensearch before wildfly starts indexing, and it backgrounds wildfly.

set -e

export JAVA_HOME="${JAVA_HOME:-/opt/java/openjdk}"
cd "$JBOSS_HOME"

echo "=== starting apacheds ==="
./bin/bwdirstart.sh

echo "=== waiting for apacheds ==="
for i in $(seq 1 60); do
    if (echo > /dev/tcp/127.0.0.1/10389) 2>/dev/null; then
        echo "apacheds is up"
        break
    fi
    [ "$i" -eq 60 ] && { echo "apacheds did not come up" >&2; exit 1; }
    sleep 2
done

echo "=== starting h2 ==="
./bin/bwstarth2.sh

echo "=== starting opensearch ==="
./bin/bwstartoschqs.sh

echo "=== waiting for opensearch ==="
for i in $(seq 1 60); do
    if curl -sf http://localhost:9200/_cluster/health >/dev/null; then
        echo "opensearch is up"
        break
    fi
    [ "$i" -eq 60 ] && { echo "opensearch did not come up" >&2; exit 1; }
    sleep 5
done

# Bedework makes a user's task list (/ucaldav/user/vbede/tasks/) itself, as
# it does for a new user, when it lists the calendar home read-write - and a
# plain PROPFIND runs read-only, so it only lists an unsaved placeholder that
# 404s.  A POST carrying X-HTTP-Method-Override: PROPFIND runs the PROPFIND
# handler read-write, and the task list is saved, database and index both.
# Once wildfly answers, ask for that listing; see README.md.
provision_task_list() {
    local home=http://localhost:8080/ucaldav/user/vbede/
    # Give up before start.sh does, at 600 s.
    while [ "$SECONDS" -lt 540 ]; do
        if curl -sf --max-time 30 -o /dev/null -X PROPFIND -H "Depth: 0" -u vbede:bedework "$home"; then
            if curl -sf --max-time 60 -o /dev/null -X POST -H "X-HTTP-Method-Override: PROPFIND" \
                    -H "Depth: 1" -u vbede:bedework "$home" &&
               curl -sf --max-time 30 -o /dev/null -X PROPFIND -H "Depth: 0" -u vbede:bedework "${home}tasks/"; then
                echo "=== task list for vbede is there ==="
                return 0
            fi
        fi
        sleep 5
    done
    echo "=== could not provision the task list for vbede ===" >&2
}
provision_task_list &

echo "=== starting wildfly ==="
exec ./bin/bwstartwildfly.sh
