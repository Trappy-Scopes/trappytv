#!/bin/sh
# Build, test, then switch to the new version. On the NAS: sudo sh deploy.sh
# The running version stays up, and stays installed, if the build or the test fails.
# Undo a finished update: docker tag trappytv-server:previous trappytv-server:latest,
# then docker-compose up -d --no-build
cd "$(dirname "$0")" || exit 1
PATH="$PATH:/usr/local/bin"
docker tag trappytv-server:latest trappytv-server:previous 2>/dev/null
if docker-compose build --progress plain > build.log 2>&1 &&
   docker-compose run --rm -T -v "$PWD/smoke_test.py:/smoke_test.py:ro" trappytv-server python /smoke_test.py "$@"
then
  docker-compose up -d --no-build && sleep 12 && docker logs --tail 5 trappytv-server && echo DEPLOYED
else
  tail -5 build.log
  docker tag trappytv-server:previous trappytv-server:latest 2>/dev/null
  echo "NOT DEPLOYED: the previous version is still running"
fi
