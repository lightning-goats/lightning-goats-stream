"""Produce a narrow HOME adapter using just two scripts from the pinned checkout."""
import hashlib
from pathlib import Path

REVISION = "ea2095eb80aa337e62e53a9fa9efda194f841cc8"
SOURCE = Path(__file__).resolve().parents[1] / ".private" / "ref" / ("nostr-stream-" + REVISION)
FILES = {"bin/nostr-stream": "7cf992cc935a8e16218d049bbcf0d3c09549da62f7122e0e0fdf919d2e17b8fd",
         "bin/nostr-stream-zap": "3eee9f5f7b7127a277b9e05a4ed28e2495f5be4784495a2b4b2c3c15cd51dfca",
         "LICENSE": "debfa49991ddabfd96965dd9c8fed6a3ba91e6f50864da8a69bc8ae7692a20cf",
         "nginx/rtmp-publish-metadata.patch": "e5793cc5e6622f7ae1ef24d2622ea2a547cf079cf41064a7274a8b3c02917562"}


def source_file(name):
    data = (SOURCE / name).read_bytes()
    if hashlib.sha256(data).hexdigest() != FILES[name]:
        raise ValueError("Unexpected upstream source revision")
    return data


def replace_once(source, old, new):
    if source.count(old) != 1:
        raise ValueError("Review the upstream command before adapting")
    return source.replace(old, new)


def watcher():
    text = source_file("bin/nostr-stream-zap").decode()
    # Keep the watcher, remote signer, status parser, goal policy and durable
    # state. Remove the standalone CLI, especially the root route updater.
    text = text[:text.index("\ndef main():")]
    text = replace_once(text, '        if runtime and (Path(runtime) / "nostr-client").is_file():',
                        '''        if runtime and (Path(runtime) / "nostr-client-key").is_file():
            client = (Path(runtime) / "nostr-client-key").read_bytes()
        elif runtime and (Path(runtime) / "nostr-client").is_file():''')
    text = replace_once(text, '        for relay in RELAYS:',
                        '        for relay in getattr(self, "signing_relays", RELAYS):')
    text = replace_once(text, '"event", "--github", "--sec", bunker,', '"event",')
    text = replace_once(text, 'env=self.environment, timeout=10',
                        'env=dict(self.environment, NOSTR_SECRET_KEY=bunker), timeout=10')
    text = replace_once(text, 'str(home / ".local/bin/yt-dlp"), "--no-warnings"',
                        'str(Path(__file__).resolve().parent / "yt-dlp"), "--ignore-config", '
                        '"--no-plugin-dirs", "--js-runtimes", "node", "--no-warnings"')
    text = replace_once(text, '        if result.returncode:\n            raise ZapError("Preparing the zap goal',
                        '''        if result.returncode:
            # Only report fixed stage names. Never log the child output.
            for tag in ("verify", "publish", "denied", "invalid", "connect", "timeout", "sign"):
                if b"stage-" + tag.encode() in result.stderr:
                    print("announcement stage failed: " + tag, flush=True)
                    break
            else:
                print("announcement stage failed: setup", flush=True)
            raise ZapError("Preparing the zap goal''')
    return text.encode()


def notes():
    text = source_file("bin/nostr-stream").decode()
    # No start/refresh/stop commands or kind 30311 writers. Keep the original
    # signed outbox, file lock, acknowledgment rules, tags and goal amounts.
    regions = [
        ("NAK=", "publish_live_state() {"),
        ("announce_stream() {", "start_stream() {"),
        ("delete_goal_for_url() {", "status_stream() {"),
    ]
    head = """#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
[[ $# -eq 2 && ( $1 == prepare || $1 == delete-goal ) ]] || exit 2
[[ $2 =~ ^https://www\\.youtube\\.com/watch\\?v=[a-zA-Z0-9_-]{11}$ ]] || exit 2
"""
    parts = [text[text.index(a):text.index(b)] for a, b in regions]
    text = head + "\n".join(parts) + """
check_config
exec 9> "$STATE_DIR/.publication.lock"
flock -w 5 9 || die "publication in progress"
if [[ $1 == prepare ]]; then
    ensure_goal "$2" "$(resolve_cover_image "$2")" || die "goal preparation failed"
    announce_stream "$2"
else
    delete_goal_for_url "$2"
fi
"""
    # The HOME version of nak recognizes NOSTR_SECRET_KEY as an alternate
    # source for --sec, including a bunker URI. Never put that URI in argv.
    text = replace_once(text, '"$NAK" --connect-timeout 5s event --github \\\n                    --sec "$bunker" \\',
                        '"$NAK" --connect-timeout 5s event \\')
    text = replace_once(text, "            timeout \\\n", '            NOSTR_SECRET_KEY="$bunker" timeout \\\n')
    text = replace_once(text, '        [[ -z "$output" ]] || printf \'%s\\n\' "$output"', '')
    # Keep the signer's JSON separate from CLI progress and error messages.
    text = replace_once(text, '                2>&1\n        )"', r'''                </dev/null 2> >(
                    fail=$(cat)
                    case "${fail,,}" in
                        *denied*|*not\ allowed*|*unauthori*|*reject*|*forbidden*|*permission*) echo stage-denied >&2 ;;
                        *invalid*|*malformed*|*unknown\ flag*) echo stage-invalid >&2 ;;
                        *timeout*|*deadline*) echo stage-timeout >&2 ;;
                        *connection*|*connect\ to*) echo stage-connect >&2 ;;
                    esac
                )
        )"''')
    text = replace_once(text, '"$NAK" --connect-timeout 5s event', '"$NAK" event')
    text = replace_once(text, 'echo "NIP-46 timeout via', 'echo "stage-timeout NIP-46 timeout via')
    text = replace_once(text, 'echo "nak failed via', 'echo "stage-sign nak failed via')
    text = replace_once(text, 'echo "Publication failed via', 'echo "stage-publish Publication failed via')
    text = replace_once(text, '    export NOSTR_CLIENT_KEY',
                        '    [[ -n "$NOSTR_CLIENT_KEY" ]] || return 1\n    export NOSTR_CLIENT_KEY')
    text = replace_once(text, '    for relay in "${BUNKER_RELAYS[@]}"; do',
                        '''    if [[ -n "${STREAM_SIGNER_RELAYS:-}" ]]; then
        read -ra BUNKER_RELAYS <<< "$STREAM_SIGNER_RELAYS"
    fi
    for relay in "${BUNKER_RELAYS[@]}"; do''')
    text = replace_once(text, '    [[ -s "$CLIENT_CRED" ]] || die "missing $CLIENT_CRED"',
                        '''    [[ -s "$CLIENT_CRED" ||
        ( -n "${CREDENTIALS_DIRECTORY:-}" && -s "$CREDENTIALS_DIRECTORY/nostr-client-key" ) ||
        ( -n "${CREDENTIALS_DIRECTORY:-}" && -s "$CREDENTIALS_DIRECTORY/nostr-client" ) ]] ||
        die "missing approved stream client"''')
    text = replace_once(text, '    if [[ -n "$cache" && ! -s "$cache" ]]; then',
                        '''    printf '%s' "$signed" | python3 -I "$(dirname -- "$0")/check_event.py" "$cache_key" || { echo stage-verify >&2; return 1; }
    if [[ -n "$cache" && ! -s "$cache" ]]; then''')
    # A missed deletion acknowledgement must retry exactly the same event too.
    text = replace_once(text, 'if ! publish_stream_event \\', 'if ! publish_with_relays stream "retire-$video_id" \\')
    text = replace_once(text, '    rm -f "$STATE_DIR/outbox/goal-$video_id.json"',
                        '    rm -f "$STATE_DIR/outbox/goal-$video_id.json" "$STATE_DIR/outbox/retire-$video_id.json"')
    text = replace_once(text, '    "$SYSTEMD_CREDS" decrypt \\',
                        '''    if [[ -n "${CREDENTIALS_DIRECTORY:-}" && -s "$CREDENTIALS_DIRECTORY/nostr-client-key" ]]; then
        cat "$CREDENTIALS_DIRECTORY/nostr-client-key"
        return
    fi
    if [[ -n "\x24{CREDENTIALS_DIRECTORY:-}" && -s "$CREDENTIALS_DIRECTORY/nostr-client" ]]; then
        cat "$CREDENTIALS_DIRECTORY/nostr-client"
        return
    fi
    "$SYSTEMD_CREDS" decrypt \\''')
    if any(flag in text for flag in ("--github", "--sec ", "-k 30311", "start_stream()")):
        raise ValueError("Refusing unexpected launch or signing options")
    return text.encode()
