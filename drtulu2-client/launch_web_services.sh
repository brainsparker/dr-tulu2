#!/usr/bin/env bash
# Usage: ./launch_web_services.sh {docker|apptainer}
# Export SERPER_API_KEY and JINA_API_KEY first, or WEB_SEARCH_PROVIDER=you and YDC_API_KEY
# to use You.com Search and Extract instead. Ctrl-C stops both workers.
set -euo pipefail
case "${1:-}" in
    --help) sed -n '2,4s/^# //p' "$0"; exit 0 ;;
    docker|apptainer) ;;
    *) sed -n '2,4s/^# //p' "$0" >&2; exit 2 ;;
esac
[[ $# == 1 ]] || exit 2
if [[ ${WEB_SEARCH_PROVIDER:-serper} == you ]]; then
    : "${YDC_API_KEY:?Export YDC_API_KEY}"
else
    : "${SERPER_API_KEY:?Export SERPER_API_KEY}" "${JINA_API_KEY:?Export JINA_API_KEY}"
fi
client=$(cd "$(dirname "$0")" && pwd)
# Both runtimes share the host network. Keep the two worker lifetimes tied together.
workers=$(cat <<'WORKERS'
set -eu
python -m drtulu2.services.web_search --host=127.0.0.1 --port=1214 \
    --registry=sqlite:///tmp/web-search.sqlite3 --cache_ttl=0 & search=$!
unset SERPER_API_KEY JINA_API_KEY YDC_API_KEY
python -m uvicorn drtulu2.services.terminal_app:create_terminal_app --factory \
    --host 127.0.0.1 --port 1215 & terminal=$!
trap 'kill "$search" "$terminal" 2>/dev/null || true; wait || true' EXIT
trap "exit 130" INT
trap "exit 143" TERM
wait -n
exit 1
WORKERS
)
case "$1" in
    docker) exec docker run --rm --init --network host --no-healthcheck -e SERPER_API_KEY -e JINA_API_KEY -e YDC_API_KEY -e WEB_SEARCH_PROVIDER \
        --entrypoint bash drtulu2-services:local -c "$workers" ;;
    apptainer) exec apptainer exec --contain "${DRTULU2_SIF:-$client/drtulu2.sif}" bash -c "$workers" ;;
esac
