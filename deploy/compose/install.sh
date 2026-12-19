#!/usr/bin/env bash
# Installs App Aftercare from this release package, with any plugins in plugins/ (CORE-66).
#
#   bash install.sh                  install, or refresh an existing install
#   bash install.sh --from ../app-aftercare-0.2.0      upgrade: bring data/ and .env across
#   bash install.sh --reconfigure    ask every question again
#   bash install.sh --yes            accept every default, install every plugin, no questions
#   bash install.sh --plugins a,b    install these plugins only   (--no-plugins: none)
#   bash install.sh --local-images   don't pull images (they were built on this computer)
#
# install.ps1 next to this does the same on Windows.
#
# What it does:
#   1. checks Docker and Compose;
#   2. writes .env: a few questions, each with a default;
#   3. for each plugins/<folder>/aftercare-install.yaml (plugin-contract/install/): asks
#      whether to install it, asks its questions, adds its override to COMPOSE_FILE, and
#      writes the one merged plugins.yaml core reads;
#   4. pulls or builds the images, starts everything, waits until App Aftercare is healthy;
#   5. runs each plugin's after_start script (sign-ins and the like).
#
# Running it again is safe. It reads earlier answers back from .env, never deletes
# anything in data/, and rewrites only the two files it generates
# (data/plugins-config/plugins.yaml and data/docker-compose.plugins.yml).
#
# YAML is read by scripts/compose_install.py inside App Aftercare's own image, the one
# this package pins, so nothing needs installing on this computer except Docker.
#
# Written for bash 3.2 (macOS's), so: no associative arrays, no ${x,,}, no mapfile.

set -uo pipefail

YES=0
RECONFIGURE=0
LOCAL_IMAGES=0
PLUGINS_ARG=""
PLUGINS_GIVEN=0
FROM=""

usage() { sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'; }

while [ $# -gt 0 ]; do
  case "$1" in
    --yes|-y) YES=1 ;;
    --reconfigure) RECONFIGURE=1 ;;
    --local-images) LOCAL_IMAGES=1 ;;
    --no-plugins) PLUGINS_ARG=""; PLUGINS_GIVEN=1 ;;
    --plugins) shift; PLUGINS_ARG="${1:-}"; PLUGINS_GIVEN=1 ;;
    --plugins=*) PLUGINS_ARG="${1#*=}"; PLUGINS_GIVEN=1 ;;
    --from) shift; FROM="${1:-}" ;;
    --from=*) FROM="${1#*=}" ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1"; usage; exit 2 ;;
  esac
  shift
done

HERE="$(cd "$(dirname "$0")" && pwd)"
cd "$HERE" || exit 1
ENV_FILE="$HERE/.env"
SEP=$'\x1f'

say()  { printf '%s\n' "$*"; }
fail() { printf '\n%s\n' "$*" >&2; exit 1; }

case "$(uname -s)" in
  Linux*) PLATFORM=linux ;;
  Darwin*) PLATFORM=mac ;;
  MINGW*|MSYS*|CYGWIN*) PLATFORM=windows ;;
  *) PLATFORM=linux ;;
esac
# Git Bash rewrites anything that looks like a path in a program's arguments, which
# would turn the container paths below into Windows ones.
if [ "$PLATFORM" = windows ]; then export MSYS_NO_PATHCONV=1; fi

[ -f docker-compose.yml ] || fail "Run this from the folder it came in (the one with docker-compose.yml)."

# --- .env --------------------------------------------------------------------

env_get() {
  [ -f "$ENV_FILE" ] || return 0
  # The last assignment wins, as in Compose. Strip a Windows line ending.
  grep -E "^[[:space:]]*$1=" "$ENV_FILE" | tail -n 1 | sed -e "s/^[[:space:]]*$1=//" -e 's/\r$//'
}
env_has() { [ -f "$ENV_FILE" ] && grep -qE "^[[:space:]]*$1=" "$ENV_FILE"; }

# Replace KEY's line in place (dropping any later duplicates), or append it. Every other
# line is kept as it was. Values go through the environment, not awk -v, which would
# eat the backslashes in a Windows path.
env_set() {
  touch "$ENV_FILE"
  K="$1" V="$2" awk '
    BEGIN { k = ENVIRON["K"]; v = ENVIRON["V"]; done = 0 }
    { line = $0; sub(/\r$/, "", line) }
    line ~ "^[ \t]*" k "=" { if (!done) { print k "=" v; done = 1 } ; next }
    { print line }
    END { if (!done) print k "=" v }
  ' "$ENV_FILE" > "$ENV_FILE.tmp" && mv "$ENV_FILE.tmp" "$ENV_FILE"
}
env_unset() {
  [ -f "$ENV_FILE" ] || return 0
  K="$1" awk 'BEGIN { k = ENVIRON["K"] } { line = $0; sub(/\r$/, "", line) } line !~ "^[ \t]*" k "=" { print line }' \
    "$ENV_FILE" > "$ENV_FILE.tmp" && mv "$ENV_FILE.tmp" "$ENV_FILE"
}

# ask "Question" default  -> sets ANSWER. With --yes, the default.
ask() {
  local prompt="$1" default="$2" shown=""
  [ -n "$default" ] && shown=" [$default]"
  if [ "$YES" = 1 ]; then ANSWER="$default"; return; fi
  printf '%s%s: ' "$prompt" "$shown"
  IFS= read -r ANSWER || ANSWER=""
  ANSWER="$(printf '%s' "$ANSWER" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')"
  [ -z "$ANSWER" ] && ANSWER="$default"
}
# yes_no "Question" default(y|n) -> returns 0 for yes
yes_no() {
  local hint="[y/N]"; [ "$2" = y ] && hint="[Y/n]"
  if [ "$YES" = 1 ]; then [ "$2" = y ]; return; fi
  printf '%s %s ' "$1" "$hint"
  local a; IFS= read -r a || a=""
  a="$(printf '%s' "$a" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')"
  [ -z "$a" ] && a="$2"
  [ "$a" = y ] || [ "$a" = yes ]
}

in_list() { case ",$2," in *",$1,"*) return 0 ;; esac; return 1; }

# --- 1. Docker ---------------------------------------------------------------

command -v docker >/dev/null 2>&1 || fail "Docker isn't installed. Install Docker Desktop (Windows, Mac) or Docker Engine with the Compose plugin (Linux), then run this again."
docker compose version >/dev/null 2>&1 || fail "Docker Compose v2 isn't available ('docker compose'). Update Docker, then run this again."
docker info >/dev/null 2>&1 || fail "Docker isn't running, or this user can't use it. Start Docker Desktop (or the docker service) and run this again."

# --- Upgrade: bring data/ and .env across ------------------------------------

package_data_empty() {
  # The package ships data/keys/.gitkeep and data/db/.gitkeep and nothing else.
  [ ! -d data ] || [ -z "$(find data -type f ! -name .gitkeep 2>/dev/null | head -n 1)" ]
}

if [ -n "$FROM" ]; then
  OLD="$(cd "$FROM" 2>/dev/null && pwd)" || fail "Can't find the folder $FROM."
  [ "$OLD" != "$HERE" ] || fail "--from names this folder. Give the older install's folder."
  [ -d "$OLD/data" ] || fail "$OLD has no data/ folder, so there's nothing to bring across."
  package_data_empty || fail "This folder already has data in data/. Upgrading would mix two installs, so nothing was moved."
  say "Stopping the install in $OLD..."
  (cd "$OLD" && docker compose down) || fail "Couldn't stop the install in $OLD, so nothing was moved. Stop it (docker compose down, in that folder) and run this again."
  rm -rf data
  mv "$OLD/data" ./data || fail "Moving $OLD/data here failed. Your data is still in $OLD/data (or here, if part of it moved). Nothing was deleted."
  if [ -f "$OLD/.env" ]; then
    [ -f .env ] && mv .env .env.from-package
    mv "$OLD/.env" ./.env || fail "Moving $OLD/.env failed. It's still in $OLD."
  fi
  say "Moved data/ and .env from $OLD."
fi

FIRST_INSTALL=1
[ -f data/keys/db_encryption.key ] && FIRST_INSTALL=0

# --- 2. Core's questions -----------------------------------------------------

if [ ! -f "$ENV_FILE" ]; then
  if [ -f .env.example ]; then cp .env.example "$ENV_FILE"; else : > "$ENV_FILE"; fi
fi

IMAGE="$(docker compose -f docker-compose.yml config --images 2>/dev/null | head -n 1)"
[ -n "$IMAGE" ] || fail "Couldn't read the image name from docker-compose.yml. Is the file intact?"
VERSION="${IMAGE##*:}"
say "Installing App Aftercare $VERSION in $HERE."
say ""

if [ "$RECONFIGURE" = 1 ] || ! env_has AFTERCARE_WEB_PORT; then
  ask "Port for the web app on this computer" "$(env_get AFTERCARE_WEB_PORT | grep . || echo 8501)"
  WEB_PORT="$ANSWER"
  ask "Port for the API and the Content Editor" "$(env_get AFTERCARE_BACKEND_PORT | grep . || echo 8000)"
  API_PORT="$ANSWER"
  HOST="localhost"
  CURRENT="$(env_get AFTERCARE_API_URL | sed -E 's#^https?://([^:/]+).*#\1#')"
  REMOTE_DEFAULT=n
  if [ -n "$CURRENT" ] && [ "$CURRENT" != localhost ]; then REMOTE_DEFAULT=y; fi
  if yes_no "Will you use App Aftercare from another computer?" "$REMOTE_DEFAULT"; then
    [ "$CURRENT" = localhost ] && CURRENT=""
    ask "This computer's address, as the other computer reaches it (e.g. 192.168.1.10)" "$CURRENT"
    [ -n "$ANSWER" ] && HOST="$ANSWER"
  fi
  env_set AFTERCARE_WEB_PORT "$WEB_PORT"
  env_set AFTERCARE_BACKEND_PORT "$API_PORT"
  env_set AFTERCARE_API_URL "http://$HOST:$API_PORT"
  env_set AFTERCARE_WWW_URL "http://$HOST:$API_PORT"
  env_set AFTERCARE_WEB_URL "http://$HOST:$WEB_PORT"
fi
WEB_URL="$(env_get AFTERCARE_WEB_URL | grep . || echo http://localhost:8501)"

# --- Images: core's first, because the helper runs in it ---------------------

if [ "$LOCAL_IMAGES" = 1 ]; then
  docker image inspect "$IMAGE" >/dev/null 2>&1 || fail "--local-images, but $IMAGE isn't on this computer. Build it first."
else
  say "Getting App Aftercare $VERSION (the first time takes a few minutes)..."
  docker pull "$IMAGE" || fail "Couldn't download $IMAGE. Check the internet connection and run this again."
fi

HOST_DIR="$HERE"
[ "$PLATFORM" = windows ] && HOST_DIR="$(pwd -W)"
helper() {
  docker run --rm --entrypoint /app/BackEnd/.venv/bin/python \
    -v "$HOST_DIR/plugins:/install/plugins:ro" "$IMAGE" \
    /app/scripts/compose_install.py "$@" --root /install
}

# --- 3. Plugins --------------------------------------------------------------

P_NAME=(); P_BUILD=(); P_OVERRIDE=(); P_SH=(); P_SUMMARY=()
Q_PLUGIN=(); Q_KEY=(); Q_PLATFORMS=(); Q_WHENK=(); Q_WHENV=(); Q_CHOICES=(); Q_DEFAULT=(); Q_PROMPT=()

if [ -d plugins ]; then
  RECORDS="$(helper discover)" || fail "A plugin in plugins/ can't be installed (above). Nothing was changed."
  while IFS="$SEP" read -r kind f1 f2 f3 f4 f5 f6 f7 f8; do
    case "$kind" in
      plugin)
        P_NAME+=("$f1"); P_BUILD+=("$f2"); P_OVERRIDE+=("$f3"); P_SH+=("$f5"); P_SUMMARY+=("$f6") ;;
      question)
        Q_PLUGIN+=("$f1"); Q_KEY+=("$f2"); Q_PLATFORMS+=("$f3"); Q_WHENK+=("$f4"); Q_WHENV+=("$f5")
        Q_CHOICES+=("$f6"); Q_DEFAULT+=("$f7"); Q_PROMPT+=("$f8") ;;
    esac
  done <<EOF
$RECORDS
EOF
fi

PREVIOUS="$(env_get AFTERCARE_INSTALL_PLUGINS)"
DECLINED="$(env_get AFTERCARE_INSTALL_PLUGINS_DECLINED)"
AVAILABLE=""
for n in ${P_NAME[@]+"${P_NAME[@]}"}; do AVAILABLE="$AVAILABLE,$n"; done
AVAILABLE="${AVAILABLE#,}"

CHOSEN=""
NOT_CHOSEN=""
if [ "$PLUGINS_GIVEN" = 1 ]; then
  for n in $(printf '%s' "$PLUGINS_ARG" | tr ',' ' '); do
    in_list "$n" "$AVAILABLE" || fail "There's no plugin named $n in plugins/."
    CHOSEN="$CHOSEN,$n"
  done
fi
i=0
for n in ${P_NAME[@]+"${P_NAME[@]}"}; do
  if [ "$PLUGINS_GIVEN" = 1 ]; then
    in_list "$n" "$CHOSEN" || NOT_CHOSEN="$NOT_CHOSEN,$n"
  elif [ "$RECONFIGURE" = 0 ] && in_list "$n" "$PREVIOUS"; then
    CHOSEN="$CHOSEN,$n"
  elif [ "$RECONFIGURE" = 0 ] && in_list "$n" "$DECLINED"; then
    NOT_CHOSEN="$NOT_CHOSEN,$n"
  else
    say ""
    say "Plugin: $n"
    say "  ${P_SUMMARY[$i]}"
    if yes_no "Install it?" y; then CHOSEN="$CHOSEN,$n"; else NOT_CHOSEN="$NOT_CHOSEN,$n"; fi
  fi
  i=$((i + 1))
done
CHOSEN="${CHOSEN#,}"
NOT_CHOSEN="${NOT_CHOSEN#,}"

for n in $(printf '%s' "$PREVIOUS" | tr ',' ' '); do
  if ! in_list "$n" "$AVAILABLE"; then
    say "Note: $n was installed before, but isn't in plugins/ any more, so it's left out. Its files in data/ are kept."
  elif ! in_list "$n" "$CHOSEN"; then
    say "Note: $n is being removed. Its files in data/ are kept."
  fi
done

# Each chosen plugin's questions.
q=0
for key in ${Q_KEY[@]+"${Q_KEY[@]}"}; do
  plugin="${Q_PLUGIN[$q]}"
  if in_list "$plugin" "$CHOSEN" && in_list "$PLATFORM" "${Q_PLATFORMS[$q]}"; then
    ok=1
    if [ -n "${Q_WHENK[$q]}" ] && [ "$(env_get "${Q_WHENK[$q]}")" != "${Q_WHENV[$q]}" ]; then ok=0; fi
    if [ "$ok" = 1 ] && { [ "$RECONFIGURE" = 1 ] || ! env_has "$key"; }; then
      default="${Q_DEFAULT[$q]}"
      env_has "$key" && default="$(env_get "$key")"
      choices="${Q_CHOICES[$q]}"
      while :; do
        if [ -n "$choices" ]; then
          ask "[$plugin] ${Q_PROMPT[$q]} ($(printf '%s' "$choices" | sed 's/|/, /g'))" "$default"
        else
          ask "[$plugin] ${Q_PROMPT[$q]}" "$default"
        fi
        [ -z "$choices" ] && break
        case "|$choices|" in *"|$ANSWER|"*) break ;; esac
        say "  Please answer one of: $(printf '%s' "$choices" | sed 's/|/, /g')"
        [ "$YES" = 1 ] && break
      done
      env_set "$key" "$ANSWER"
    fi
  fi
  q=$((q + 1))
done

# Linux: the containers run as UID 1000 and write into data/.
mkdir -p data/keys data/db
if [ "$PLATFORM" = linux ]; then
  if [ "$(id -u)" = 0 ]; then
    chown -R 1000:1000 data
  elif [ "$(id -u)" != 1000 ] && [ "$FIRST_INSTALL" = 1 ]; then
    say "Note: App Aftercare's containers run as user ID 1000, and you are $(id -u). If the first start reports a permission error, run: sudo chown -R 1000:1000 ./data"
  fi
fi

if [ -n "$CHOSEN" ]; then
  mkdir -p data/plugins-config
  helper render-plugins-yaml --plugins "$CHOSEN" > data/plugins-config/plugins.yaml.tmp \
    || fail "Couldn't merge the plugins' settings (above). Nothing was started."
  helper render-override --plugins "$CHOSEN" > data/docker-compose.plugins.yml.tmp \
    || fail "Couldn't write the plugins' Compose file (above). Nothing was started."
  mv data/plugins-config/plugins.yaml.tmp data/plugins-config/plugins.yaml
  mv data/docker-compose.plugins.yml.tmp data/docker-compose.plugins.yml
  FILES="docker-compose.yml"
  i=0
  for n in "${P_NAME[@]}"; do
    in_list "$n" "$CHOSEN" && FILES="$FILES:${P_OVERRIDE[$i]}"
    i=$((i + 1))
  done
  env_set COMPOSE_PATH_SEPARATOR ":"
  env_set COMPOSE_FILE "$FILES:data/docker-compose.plugins.yml"
else
  rm -f data/plugins-config/plugins.yaml data/docker-compose.plugins.yml
  env_unset COMPOSE_FILE
  env_unset COMPOSE_PATH_SEPARATOR
fi
env_set AFTERCARE_INSTALL_PLUGINS "$CHOSEN"
env_set AFTERCARE_INSTALL_PLUGINS_DECLINED "$NOT_CHOSEN"

# --- 4. Images and start -----------------------------------------------------

i=0
BUILD=0
for n in ${P_NAME[@]+"${P_NAME[@]}"}; do
  in_list "$n" "$CHOSEN" && [ "${P_BUILD[$i]}" = local ] && BUILD=1
  i=$((i + 1))
done
if [ "$LOCAL_IMAGES" = 0 ] && [ -n "$CHOSEN" ]; then
  docker compose pull --ignore-buildable --quiet || say "Note: some images couldn't be pulled; starting with what's here."
fi
if [ "$BUILD" = 1 ]; then
  say ""
  say "Building the plugins' images on this computer (a few minutes the first time)..."
  docker compose build || fail "Building a plugin's image failed (above). App Aftercare wasn't started."
fi

say ""
say "Starting App Aftercare..."
docker compose up -d --remove-orphans || fail "Starting failed (above). If it says a port is already allocated, another program (perhaps another App Aftercare install) is using it: run bash install.sh --reconfigure and choose other ports. See also 'If it doesn't start' in README.md."

say "Waiting for App Aftercare to be ready (up to 3 minutes)..."
waited=0
status=""
while [ "$waited" -lt 180 ]; do
  # By service, not by name: the container is named after this folder (CORE-73).
  container="$(docker compose ps -q aftercare 2>/dev/null | head -n 1)"
  status=""
  [ -n "$container" ] && status="$(docker inspect -f '{{.State.Health.Status}}' "$container" 2>/dev/null || true)"
  [ "$status" = healthy ] && break
  sleep 5
  waited=$((waited + 5))
done
if [ "$status" != healthy ]; then
  docker compose logs --tail 30 aftercare
  fail "App Aftercare didn't become ready in 3 minutes (status: ${status:-unknown}). The log is above; see 'If it doesn't start' in README.md."
fi

# --- 5. Plugins' after_start -------------------------------------------------

SUMMARY=""
i=0
for n in ${P_NAME[@]+"${P_NAME[@]}"}; do
  if in_list "$n" "$CHOSEN"; then
    result="ready"
    script="${P_SH[$i]}"
    if [ -n "$script" ]; then
      reason=install
      in_list "$n" "$PREVIOUS" && reason=refresh
      say ""
      say "[$n] running $script"
      AFTERCARE_INSTALL_NONINTERACTIVE="$YES" AFTERCARE_INSTALL_REASON="$reason" bash "$script" \
        || result="needs attention (see above)"
    fi
    SUMMARY="$SUMMARY
  $n: $result"
  fi
  i=$((i + 1))
done

say ""
say "App Aftercare is running. Open $WEB_URL"
[ "$FIRST_INSTALL" = 1 ] && say "Register an account: the first one is yours."
[ -n "$SUMMARY" ] && say "Plugins:$SUMMARY"
say ""
say "Before you store anything real, copy data/keys/db_encryption.key somewhere off this computer. It's the only key to your stored API keys."
