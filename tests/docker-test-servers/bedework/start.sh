#!/bin/bash
# Start the Bedework 5 CalDAV test server.
#
# The Docker image must be built first:
#   ./build.sh
#
# The container starts four processes (apacheds, h2, opensearch, wildfly) and
# takes a few minutes to deploy.
#
# Usage: ./start.sh

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

if ! docker image inspect bedework-caldav-test >/dev/null 2>&1; then
    echo "ERROR: Docker image 'bedework-caldav-test' not found."
    echo "Please build it first with:  ./build.sh"
    exit 1
fi

echo "Starting Bedework 5 container (startup takes a few minutes)..."
docker-compose up -d

# Wait for the task list run.sh has Bedework make rather than the calendar
# home: it answers only once that has worked.
echo "Waiting for Bedework to finish deploying..."
home=http://localhost:8811/ucaldav/user/vbede/
while true; do
    if curl -sf --max-time 30 -o /dev/null -X PROPFIND -H "Depth: 0" \
            -u vbede:bedework "${home}tasks/"; then
        echo ""
        echo "Bedework is ready."
        break
    fi
    if ! docker ps -q -f name=bedework5-test | grep -q .; then
        echo "ERROR: Bedework container stopped unexpectedly."
        docker-compose logs --tail=40 bedework
        exit 1
    fi
    if [ "$SECONDS" -ge 600 ]; then
        echo ""
        if curl -sf --max-time 30 -o /dev/null -X PROPFIND -H "Depth: 0" -u vbede:bedework "$home"; then
            echo "ERROR: Bedework is up, but vbede has no task list."
            echo "An image built before run.sh made one must be rebuilt:  ./build.sh"
        else
            echo "Timeout waiting for Bedework to deploy."
        fi
        docker-compose logs --tail=40 bedework
        exit 1
    fi
    echo -n "."
    sleep 5
done

echo ""
echo "Bedework 5 is running on http://localhost:8811/"
echo "  CalDAV: http://localhost:8811/ucaldav/user/vbede/"
echo "  Tasks:  http://localhost:8811/ucaldav/user/vbede/tasks/"
echo "  User:   vbede / bedework"
echo ""
echo "Run tests from project root:"
echo "  cd ../../.."
echo "  pytest tests/test_caldav.py -k Bedework -v"
echo ""
echo "To stop: ./stop.sh"
echo "To view logs: docker-compose logs -f bedework"
