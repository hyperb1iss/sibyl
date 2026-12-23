#!/usr/bin/env bash
# Pull the images a compose service needs through Google's Docker Hub mirror.
#
# Usage: pull-through-mirror.sh [compose options] SERVICE
#
# The mirror serves the same content-addressed images and keeps working when
# Docker Hub fails GitHub's runners. Tagging what it serves with the Docker Hub
# name lets compose find the image locally. Compose pulls whatever the mirror
# does not have.
set -euo pipefail

service="${!#}"
# Compose also names the images of the services this one depends on, one a line.
images="$(docker compose --env-file /dev/null "${@:1:$#-1}" config --images "$service")"

while IFS= read -r image; do
  [[ -n "$image" ]] || continue
  registry="${image%%/*}"
  if [[ "$image" == */* && ("$registry" == *.* || "$registry" == *:*) ]]; then
    echo "$image is not on Docker Hub; compose pulls it directly."
    continue
  fi
  repository="$image"
  [[ "$image" == */* ]] || repository="library/$image"
  if ! docker pull "mirror.gcr.io/$repository" </dev/null ||
    ! docker tag "mirror.gcr.io/$repository" "$image"; then
    echo "::warning::mirror.gcr.io did not serve $image; compose pulls it from Docker Hub."
  fi
done <<<"$images"
