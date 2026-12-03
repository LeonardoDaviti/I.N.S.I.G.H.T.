#!/usr/bin/env bash
# The Showcase publisher's loop (0284). The export job (insight-ingestion, markx/jobs.py "showcase") writes the data
# into $DIR/data, runs the leak scan and writes $DIR/READY only when it is clean. This loop publishes each new READY
# once: the built site plus that data, with `wrangler deploy` (it uploads only the assets whose content changed). The
# outcome goes to $DIR/deploy.json, which the export job's next run records, so a failed publish shows on the
# Operations page. A failure leaves the live site on its last version.
set -uo pipefail
DIR="${SHOWCASE_DIR:-/showcase}"
EVERY="${SHOWCASE_POLL_S:-60}"
DRY="${SHOWCASE_DRY_RUN:-}"   # 1: `wrangler deploy --dry-run` and no D1 (a local test without a Cloudflare account)
if [[ -z "$DRY" ]]; then
  : "${CLOUDFLARE_API_TOKEN:?INSIGHT_SHOWCASE_CF_TOKEN is not set in .env}"
  : "${CLOUDFLARE_ACCOUNT_ID:?INSIGHT_SHOWCASE_CF_ACCOUNT is not set in .env}"
  : "${SHOWCASE_D1_ID:?INSIGHT_SHOWCASE_D1_ID is not set in .env}"
else
  CLOUDFLARE_API_TOKEN="${CLOUDFLARE_API_TOKEN:-dry}" CLOUDFLARE_ACCOUNT_ID="${CLOUDFLARE_ACCOUNT_ID:-dry}"
  SHOWCASE_D1_ID="${SHOWCASE_D1_ID:-00000000-0000-0000-0000-000000000000}" schema_done=1
fi
export CLOUDFLARE_API_TOKEN CLOUDFLARE_ACCOUNT_ID WRANGLER_SEND_METRICS=false

sed -e "s/@ACCOUNT@/${CLOUDFLARE_ACCOUNT_ID}/" -e "s/@D1_ID@/${SHOWCASE_D1_ID}/" /app/wrangler.toml.in > /work/wrangler.toml
cp -r /app/worker /work/worker

status() {   # ok error built_at
  jq -n --argjson ok "$1" --arg error "$2" --arg built "$3" --arg at "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
    '{ok: $ok, at: $at, error: (if $error == "" then null else $error end), built_at: $built}' > "$DIR/deploy.json.tmp" \
    && mv "$DIR/deploy.json.tmp" "$DIR/deploy.json"
}

schema_done="${schema_done:-}"
last=""
while true; do
  built=""
  [[ -f "$DIR/READY" ]] && built="$(jq -r '.built_at // empty' "$DIR/READY" 2>/dev/null)"
  if [[ -n "$built" && "$built" != "$last" ]]; then
    rm -rf /work/site && cp -r /app/site-base /work/site && cp -r "$DIR/data" /work/site/data
    again="$(jq -r '.built_at // empty' "$DIR/READY" 2>/dev/null)"
    if [[ "$again" != "$built" ]]; then
      echo "showcase: the export changed while copying; next look"
    else
      cd /work
      if [[ -z "$schema_done" ]]; then
        if wrangler d1 execute insight-showcase --remote --file worker/schema.sql >/tmp/d1.log 2>&1; then
          schema_done=1
        else
          echo "showcase: D1 schema not applied: $(tail -c 300 /tmp/d1.log)"
        fi
      fi
      if out="$(wrangler deploy ${DRY:+--dry-run --outdir /work/dry} 2>&1)"; then
        last="$built"
        status true "" "$built"
        echo "showcase: published $built"
      else
        last="$built"   # not retried every minute: the next export (an hour on) is the retry
        status false "$(echo "$out" | tail -c 400)" "$built"
        echo "showcase: publish failed for $built"
      fi
      cd /
    fi
  fi
  sleep "$EVERY"
done
