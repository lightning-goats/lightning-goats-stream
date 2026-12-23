import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from relay.announcement import channel_video, CHANNEL_ID, WATCH, signing_relays

VIDEO = "abcdefghijk"


def page(ids, channel=CHANNEL_ID, ended=False, target=None):
    rows = []
    for video in ids:
        badge = {"badgeStyle": "THUMBNAIL_OVERLAY_BADGE_STYLE_" + ("DEFAULT" if ended else "LIVE"),
                 "text": "1:54" if ended else "LIVE"}
        overlay = {"thumbnailBottomOverlayViewModel": {"badges": [{"thumbnailBadgeViewModel": badge}]}}
        command = {"watchEndpoint": {"videoId": target or video}}
        card = {"contentType": "LOCKUP_CONTENT_TYPE_VIDEO", "contentId": video,
                "contentImage": {"thumbnailViewModel": {"overlays": [overlay]}},
                "rendererContext": {"commandContext": {"onTap": {"innertubeCommand": command}}},
                "metadata": {"lockupMetadataViewModel": {"metadata": {"contentMetadataViewModel":
                    {"metadataRows": [{"metadataParts": [{"text": {"content": "Streamed 2h ago"}}]}]}}}}}
        rows.append({"richItemRenderer": {"content": {"lockupViewModel": card}}})
    tab = {"tabRenderer": {"selected": True, "content": {"richGridRenderer": {"contents": rows}}}}
    return "var ytInitialData = " + json.dumps({
        "metadata": {"channelMetadataRenderer": {"externalId": channel}},
        "contents": {"twoColumnBrowseResultsRenderer": {"tabs": [tab]}}}) + ";"


class ChannelTests(unittest.TestCase):
    def test_current(self):
        self.assertEqual(channel_video(page([VIDEO])), ("is_live", WATCH + VIDEO))

    def test_uncertain(self):
        for html in (page([]), page([VIDEO], channel="other"), page([VIDEO, "12345678901"]),
                     page([VIDEO], target="12345678901"), page(["bad/id"]), page([VIDEO], ended=True)):
            with self.assertRaises(ValueError):
                channel_video(html)

    def test_retire_specific_video(self):
        self.assertEqual(channel_video(page([VIDEO], ended=True), VIDEO), ("was_live", WATCH + VIDEO))
        for html in (page([]), page(["12345678901"], ended=True), page(["12345678901"]),
                     page([VIDEO], ended=True).replace("Streamed", "Scheduled")):
            with self.assertRaises(ValueError):
                channel_video(html, VIDEO)

    def test_only_configured_signing_routes(self):
        urls = ["wss://first.example/", "wss://second.example"]
        self.assertEqual(signing_relays({"relays": urls}), ("wss://first.example", urls[1]))
        for bad in ("ws://public.example", "wss://a.example/a", "wss://x.example?key=foo",
                    "wss://foo.example bar", "wss://user@foo.example", "wss://127.0.0.1"):
            with self.assertRaises(ValueError):
                signing_relays({"relays": [bad]})
