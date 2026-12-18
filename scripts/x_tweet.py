"""`twitter tweet <url> --json`, plus each tweet's `inReplyToId` and full quote, faster.

twitter-cli parses X's GraphQL into its own model and drops
`legacy.in_reply_to_status_id_str`, which is the only way to tell whether a
reply in the conversation answers the focal tweet or another reply. This runs
the same CLI command, records that field while twitter-cli parses each tweet,
and adds it to the JSON it prints. Usage: python x_tweet.py <twitter args...>

twitter-cli also parses the tweet a post quotes (and the one that quotes,
two levels down) but prints only its id, text and author name. The parsed
quote is kept here and printed whole, media and nested quote included, as
`quotedTweet`.

The focal tweet and the tweets it quotes also get X's own Chinese
translation (the "translate post" endpoint the web app calls), as
`translationZh`, so consumers need not translate them elsewhere. Comments
are not translated here: one request per tweet adds up.

It also trims two waits that dominate a run (17s → a few seconds): the 2.5s
sleep before every timeline page (a conversation pages through several,
mostly empty, before the cursor runs out), and the cookie check, whose two
endpoints both answer 404 now so it only costs time. Expired cookies still
fail, on the real request.
"""

import contextlib
import io
import json
import re
import sys

from twitter_cli import auth, config, parser
from twitter_cli.cli import _get_client, cli
from twitter_cli.serialization import tweet_to_dict

config.DEFAULT_CONFIG["rateLimit"]["requestDelay"] = 0.3
auth.verify_cookies = lambda *args, **kwargs: {}

in_reply_to: dict[str, str | None] = {}
quoted_of: dict[str, object] = {}
_parse_tweet_result = parser.parse_tweet_result


def _recording_parse(result, depth=0):
    tweet = _parse_tweet_result(result, depth)
    if tweet is not None and depth == 0:
        data, _ = parser._unwrap_visibility(result)
        legacy = data.get("legacy") or {}
        in_reply_to[tweet.id] = legacy.get("in_reply_to_status_id_str") or None
        if tweet.quoted_tweet is not None:
            quoted_of[tweet.id] = tweet.quoted_tweet
    return tweet


def quote_to_dict(tweet) -> dict:
    """A quoted tweet in full, its own quote nested the same way."""
    data = tweet_to_dict(tweet)
    data.pop("quotedTweet", None)
    if tweet.quoted_tweet is not None:
        data["quotedTweet"] = quote_to_dict(tweet.quoted_tweet)
    return data


# parse_timeline_response looks this name up in the parser module at call time.
parser.parse_tweet_result = _recording_parse

out = io.StringIO()
code = 0
with contextlib.redirect_stdout(out):
    try:
        cli.main(args=sys.argv[1:], prog_name="twitter", standalone_mode=False)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1

text = out.getvalue()
try:
    payload = json.loads(text)
except ValueError:
    sys.stdout.write(text)
    sys.exit(code)
if isinstance(payload, dict) and isinstance(payload.get("data"), list):
    for tweet in payload["data"]:
        if isinstance(tweet, dict):
            tweet["inReplyToId"] = in_reply_to.get(str(tweet.get("id")))
            quoted = quoted_of.get(str(tweet.get("id")))
            if quoted is not None:
                tweet["quotedTweet"] = quote_to_dict(quoted)

# Languages X tags tweets with that are not text to translate.
NO_TEXT_LANGS = {"zxx", "und", "qme", "qam", "qct", "qht", "qst", "art"}
TRANSLATE_URL = (
    "https://x.com/i/api/1.1/strato/column/None/tweetId={id},destinationLanguage=Some(zh),"
    "translationSource=Some(X),feature=None,timeout=None,onlyCached=None/translation/service/translateTweet"
)


def needs_translation(tweet: dict) -> bool:
    lang = str(tweet.get("lang") or "").lower()
    return bool(str(tweet.get("text") or "").strip()) and not lang.startswith("zh") and lang not in NO_TEXT_LANGS


def add_translations(tweets: list) -> None:
    """X's Chinese translation of the focal tweet and its quote chain. Best effort."""
    match = re.search(r"/status(?:es)?/(\d+)", " ".join(sys.argv[1:]))
    focal = next((t for t in tweets if isinstance(t, dict) and match and str(t.get("id")) == match.group(1)), None)
    chain = []
    while isinstance(focal, dict) and len(chain) < 4:
        chain.append(focal)
        focal = focal.get("quotedTweet")
    todo = [t for t in chain if needs_translation(t)]
    if not todo:
        return
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            client = _get_client(quiet=True)
    except Exception:
        return
    for tweet in todo:
        try:
            result = client._api_get(TRANSLATE_URL.format(id=tweet["id"]))
        except Exception:
            continue
        if isinstance(result, dict) and result.get("translationState") == "Success" and result.get("translation"):
            tweet["translationZh"] = result["translation"]


if code == 0 and isinstance(payload, dict) and isinstance(payload.get("data"), list) and sys.argv[1:2] == ["tweet"]:
    add_translations(payload["data"])
json.dump(payload, sys.stdout, ensure_ascii=False)
sys.exit(code)
