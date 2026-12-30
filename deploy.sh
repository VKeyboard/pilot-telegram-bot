#!/bin/bash
# Deploy Pilot to a Hugging Face Docker Space.
#   HF_TOKEN=hf_... ./deploy.sh
# Optional env: SPACE_NAME (default pilot-bot), BRAIN (default arena),
#               BOT_TOKEN, GEMINI_API_KEY, GROQ_API_KEY, ARENA_MODEL
set -euo pipefail
: "${HF_TOKEN:?HF_TOKEN is required}"
SPACE_NAME="${SPACE_NAME:-pilot-bot}"
API="https://huggingface.co/api"

who=$(curl -sS -H "Authorization: Bearer $HF_TOKEN" "$API/whoami-v2")
USER=$(printf '%s' "$who" | python3 -c "import sys,json;print(json.load(sys.stdin).get('name',''))")
[ -n "$USER" ] || { echo "token rejected: $who"; exit 1; }
echo "user: $USER  space: $SPACE_NAME"

code=$(curl -sS -o /tmp/space_create.json -w '%{http_code}' -X POST "$API/repos/create" \
  -H "Authorization: Bearer $HF_TOKEN" -H 'Content-Type: application/json' \
  -d "{\"type\":\"space\",\"name\":\"$SPACE_NAME\",\"sdk\":\"docker\",\"private\":true}")
echo "create repo: HTTP $code $(head -c 200 /tmp/space_create.json)"

work=$(mktemp -d)
git clone -q "https://user:$HF_TOKEN@huggingface.co/spaces/$USER/$SPACE_NAME" "$work/space"
cp bot.py voice.py arena.py proxy.py entrypoint.sh Dockerfile requirements.txt "$work/space/"
cd "$work/space"
git add -A
git -c user.email=pilot@local -c user.name=pilot commit -q -m "Pilot bot: telegram + arena browser" || echo "nothing to commit"
git push -q origin HEAD:main || git push -q origin HEAD:master

put_secret () {
  [ -n "${2:-}" ] || return 0
  curl -sS -o /dev/null -w "secret $1: HTTP %{http_code}\n" -X POST \
    "$API/spaces/$USER/$SPACE_NAME/secrets" \
    -H "Authorization: Bearer $HF_TOKEN" -H 'Content-Type: application/json' \
    -d "{\"key\":\"$1\",\"value\":\"$2\"}"
}

put_secret BOT_TOKEN "${BOT_TOKEN:-}"
put_secret GEMINI_API_KEY "${GEMINI_API_KEY:-}"
put_secret GROQ_API_KEY "${GROQ_API_KEY:-}"
put_secret BRAIN "${BRAIN:-arena}"
put_secret ARENA_MODEL "${ARENA_MODEL:-gemini-3.8-flash-high}"
put_secret VOICE_MODE "live"

curl -sS -o /dev/null -w "restart: HTTP %{http_code}\n" -X POST \
  "$API/spaces/$USER/$SPACE_NAME/restart" -H "Authorization: Bearer $HF_TOKEN"
echo "space: https://huggingface.co/spaces/$USER/$SPACE_NAME"
echo "app:   https://$USER-$SPACE_NAME.hf.space   (browser screen: /vnc/)"
