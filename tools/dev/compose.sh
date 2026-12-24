#!/usr/bin/env bash

# Docker Compose, or Podman's when that is what this machine has. Starting and
# stopping the dev stack must agree on which one owns its containers.

docker_is_podman_emulation() {
  local version=""
  local normalized_version=""

  command -v docker >/dev/null 2>&1 || return 1
  version="$(docker --version 2>&1 || true)"
  normalized_version="$(printf '%s' "$version" | tr '[:upper:]' '[:lower:]')"
  [[ "$normalized_version" == *podman* ]]
}

docker_compose_provider() {
  local candidate=""

  for candidate in \
    "${SIBYL_DOCKER_COMPOSE_PROVIDER:-}" \
    "$(command -v docker-compose 2>/dev/null || true)" \
    /usr/lib/docker/cli-plugins/docker-compose \
    /usr/local/lib/docker/cli-plugins/docker-compose \
    /usr/libexec/docker/cli-plugins/docker-compose \
    /usr/local/libexec/docker/cli-plugins/docker-compose; do
    if [[ -n "$candidate" && -x "$candidate" ]]; then
      printf '%s\n' "$candidate"
      return 0
    fi
  done

  return 1
}

compose_command() {
  if docker_is_podman_emulation && command -v podman >/dev/null 2>&1; then
    local provider=""

    if provider="$(docker_compose_provider)"; then
      printf 'env\nPODMAN_COMPOSE_WARNING_LOGS=false\nPODMAN_COMPOSE_PROVIDER=%s\npodman\ncompose\n' \
        "$provider"
      return 0
    fi

    if command -v podman-compose >/dev/null 2>&1; then
      printf 'env\nPODMAN_COMPOSE_WARNING_LOGS=false\nPODMAN_COMPOSE_PROVIDER=%s\npodman\ncompose\n' \
        "$(command -v podman-compose)"
      return 0
    fi

    printf 'env\nPODMAN_COMPOSE_WARNING_LOGS=false\npodman\ncompose\n'
    return 0
  fi

  if command -v docker >/dev/null 2>&1; then
    printf 'docker\ncompose\n'
    return 0
  fi

  if command -v podman >/dev/null 2>&1; then
    printf 'env\nPODMAN_COMPOSE_WARNING_LOGS=false\npodman\ncompose\n'
    return 0
  fi

  return 1
}

run_compose() {
  local -a command=()
  local command_part=""

  while IFS= read -r command_part; do
    command+=("$command_part")
  done < <(compose_command)

  if ((${#command[@]} == 0)); then
    echo "Docker or Podman compose is required for local services" >&2
    return 1
  fi

  "${command[@]}" --env-file /dev/null "$@"
}
