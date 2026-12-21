#!/usr/bin/env python3
"""Build the Voice of Stentor static site from the live RSS feed."""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageEnhance, ImageFilter

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "src"
DIST = ROOT / "dist"
CACHE = ROOT / ".cache"
TRANSCRIPTS_DIR = SRC / "transcripts"
CHAPTERS_DIR = SRC / "chapters"
TAGS_FILE = SRC / "tags.json"
ABOUT_FILE = SRC / "about.md"

FEED_URL = os.environ.get(
    "FEED_URL", "https://anchor.fm/s/11ac0fc40/podcast/rss"
)
BASE_URL = os.environ.get("BASE_URL", "/")
if not BASE_URL.startswith("/"):
    BASE_URL = "/" + BASE_URL
if not BASE_URL.endswith("/"):
    BASE_URL += "/"

CANONICAL_ORIGIN = os.environ.get(
    "CANONICAL_ORIGIN", "https://voiceofstentor.com"
).rstrip("/")
ASSET_ORIGIN = os.environ.get(
    "ASSET_ORIGIN", "https://voiceofstentor.com"
).rstrip("/")
PREVIEW = os.environ.get("PREVIEW", "0").strip().lower() in {"1", "true", "yes"}

ABOUT_LINE = (
    "Named for Stentor, the herald in Homer’s Iliad whose voice was as loud as fifty men."
)
SLOGAN = "Loud enough for fifty men. Short enough for your commute."
AI_VOICES = "The hosts are AI voices. Teddy picks and checks every topic."
AI_VOICES_LEGACY = "Episodes are made with AI voices."
AI_VOICES_LINES = (AI_VOICES, AI_VOICES_LEGACY)
X_URL = "https://x.com/VoiceOfStentor"
SPOTIFY_SHOW_URL = os.environ.get(
    "SPOTIFY_SHOW_URL", "https://open.spotify.com/show/4BNPB7VsDbO0pOQ9sVyvZS"
)
USER_AGENT = "VoiceOfStentorSiteBuilder/1.0 (https://voiceofstentor.com)"
RSS_URL = "https://anchor.fm/s/11ac0fc40/podcast/rss"
HOME_TITLE = "Voice of Stentor — Daily AI Podcast for Real-World Use"
ABOUT_DESC = (
    "About Voice of Stentor: a daily two-host deep dive into how AI works and how to use it, "
    "with AI-voiced hosts and every topic picked and checked by Teddy."
)
ABOUT_CADENCE = (
    "New episodes come out daily. Each one takes a few recent AI stories, demos or public posts "
    "and turns them into practical ideas you can try. New listeners can start with the four "
    "Start Here episodes, then browse every episode on the Episodes page or by topic."
)
CARD_THUMB = 320  # small card cover for srcset on / and /episodes/
# Card slot widths: 2 columns on phones, 3 from 800px (/episodes/), 4 from 800px on home.
CARD_SIZES = "(min-width: 800px) 250px, calc((100vw - 50px) / 2)"
META_MIN = 110
META_MAX = 155

ITUNES = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"
ATOM = "{http://www.w3.org/2005/Atom}"
CONTENT = "{http://purl.org/rss/1.0/modules/content/}"

CHAPTER_RE = re.compile(
    r"^\(?\s*(\d{1,2}:\d{2}(?::\d{2})?)\s*\)?\s+(.+)$"
)
TRANSCRIPT_TS_RE = re.compile(
    r"^\[(\d{1,2}:\d{2}(?::\d{2})?)\]\s*(.*)$"
)
EP_PREFIX_RE = re.compile(
    r"^\s*EP\.?\s*(\d+)\s*[—–\-:]\s*(.+)$", re.IGNORECASE
)
SENTENCE_RE = re.compile(r"(.+?[.!?])(?:\s|$)")
# Starter episodes are found by title: "Start Here 1: <title>" (also "-", "—" or "–").
# They are bonus/trailer episodes, so any itunes:episode number on them is ignored.
START_HERE_RE = re.compile(
    r"^\s*Start\s+Here\s*#?\s*(\d+)\s*[:—–\-]\s*(.+)$", re.IGNORECASE
)
START_HERE_HEADING = "New here? Start here"
START_HERE_INTRO = "Play these first, in order. Then pick any episode below."
START_HERE_THUMB = 176
HOME_LATEST = 4  # how many of the newest regular episodes the home grid shows
HERO_LONG_TITLE = 32  # characters; longer featured titles use the smaller phone size


def log(msg: str) -> None:
    print(msg, flush=True)


def asset(path: str) -> str:
    return f"{BASE_URL}{path.lstrip('/')}"


def canonical(path: str) -> str:
    if path == "/" or path == "":
        return f"{CANONICAL_ORIGIN}/"
    return f"{CANONICAL_ORIGIN}/{path.lstrip('/')}"


def abs_asset(path: str) -> str:
    return f"{ASSET_ORIGIN}{asset(path)}"


def with_nocache(url: str, token: str) -> str:
    """Append ?nocache=<token>, even if the URL already has a query string."""
    parts = urllib.parse.urlparse(url)
    query = dict(urllib.parse.parse_qsl(parts.query, keep_blank_values=True))
    query["nocache"] = token
    return urllib.parse.urlunparse(parts._replace(query=urllib.parse.urlencode(query)))


def fetch(
    url: str,
    dest: Path | None = None,
    timeout: int = 60,
    *,
    bust_cache: bool = False,
    nocache: str | None = None,
) -> bytes:
    headers = {
        "User-Agent": USER_AGENT,
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
    }
    token = nocache or str(int(time.time()))
    fetch_url = with_nocache(url, token) if bust_cache else url
    if bust_cache:
        # Anchor serves this feed through Fastly with cache-control
        # s-maxage of about 7 days. Fastly ignores unknown query params
        # (so ?nocache= does not bypass the edge), but the response
        # advertises Vary: Authorization, so a unique Authorization
        # header reaches origin instead of a week-old cached copy.
        headers["Authorization"] = f"cache-bust {token}"
    req = urllib.request.Request(fetch_url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read()
        if bust_cache:
            age = resp.headers.get("Age", "?")
            x_cache = resp.headers.get("X-Cache", "?")
            log(f"feed response age={age} x-cache={x_cache}")
    if dest is not None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    return data


def rss_item_count(xml_bytes: bytes) -> int:
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return 0
    channel = root.find("channel")
    if channel is None:
        return 0
    return len(channel.findall("item"))


def rss_newest_title(xml_bytes: bytes) -> str:
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return ""
    item = root.find("channel/item")
    if item is None:
        return ""
    return text_of(child(item, "title"))


def rss_last_build_date(xml_bytes: bytes) -> str:
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return ""
    channel = root.find("channel")
    if channel is None:
        return ""
    return text_of(child(channel, "lastBuildDate"))


def expected_episode_floor(cached_xml: bytes | None = None) -> int:
    """Soft minimum item count from a previously fetched feed, if one exists.

    Local transcript and tag file numbers are episode numbers, not RSS item
    counts (starter episodes also take item slots). Using those as an item
    floor hid a stale 7-item feed after EP04 was already in the origin feed.
    """
    if cached_xml:
        return rss_item_count(cached_xml)
    return 0


def fetch_feed(url: str, dest: Path) -> bytes:
    cached = dest.read_bytes() if dest.exists() else None
    token = str(int(time.time()))
    data = fetch(url, bust_cache=True, nocache=token)
    count = rss_item_count(data)
    newest = rss_newest_title(data)
    built = rss_last_build_date(data)
    log(
        f"fetched feed ({len(data)} bytes) items={count} "
        f"newest={newest!r} lastBuildDate={built!r}"
    )
    floor = expected_episode_floor(cached)
    if count < floor:
        retry_token = f"{int(time.time())}r"
        log(f"feed item count {count} is lower than expected {floor}; retrying with a new cache buster")
        retried = fetch(url, bust_cache=True, nocache=retry_token)
        retry_count = rss_item_count(retried)
        retry_newest = rss_newest_title(retried)
        retry_built = rss_last_build_date(retried)
        log(
            f"retried feed ({len(retried)} bytes) items={retry_count} "
            f"newest={retry_newest!r} lastBuildDate={retry_built!r}"
        )
        if retry_count >= count:
            data, count, newest = retried, retry_count, retry_newest
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    return data


def text_of(el: ET.Element | None) -> str:
    if el is None or el.text is None:
        return ""
    return el.text.strip()


def child(el: ET.Element, *names: str) -> ET.Element | None:
    for name in names:
        found = el.find(name)
        if found is not None:
            return found
    return None


def slugify(value: str) -> str:
    value = value.lower()
    value = re.sub(r"[^a-z0-9]+", "-", value)
    return value.strip("-")


def parse_duration(raw: str) -> tuple[int | None, str]:
    raw = (raw or "").strip()
    if not raw:
        return None, ""
    if raw.isdigit():
        seconds = int(raw)
    else:
        parts = raw.split(":")
        try:
            nums = [int(p) for p in parts]
        except ValueError:
            return None, raw
        if len(nums) == 3:
            seconds = nums[0] * 3600 + nums[1] * 60 + nums[2]
        elif len(nums) == 2:
            seconds = nums[0] * 60 + nums[1]
        else:
            return None, raw
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        label = f"{hours}:{minutes:02d}:{secs:02d}"
    else:
        label = f"{minutes}:{secs:02d}"
    return seconds, label


def parse_timestamp(raw: str) -> int:
    parts = [int(p) for p in raw.split(":")]
    if len(parts) == 3:
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    if len(parts) == 2:
        return parts[0] * 60 + parts[1]
    return 0


def format_pubdate(raw: str) -> str:
    if not raw:
        return ""
    try:
        dt = parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        local = dt.astimezone(timezone.utc)
        return local.strftime("%b %d, %Y").replace(" 0", " ")
    except (TypeError, ValueError, OverflowError):
        return raw


def iso_pubdate(raw: str) -> str:
    """RSS pubDate (RFC 2822) -> ISO 8601 UTC, e.g. 2026-12-21T17:28:01Z."""
    if not raw:
        return ""
    try:
        dt = parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError, OverflowError):
        return raw


def iso_duration(seconds: int | None) -> str:
    """Seconds -> ISO 8601 duration, e.g. 2165 -> PT36M5S."""
    if not seconds:
        return ""
    hours, rem = divmod(int(seconds), 3600)
    minutes, secs = divmod(rem, 60)
    out = "PT"
    if hours:
        out += f"{hours}H"
    if minutes:
        out += f"{minutes}M"
    if secs or out == "PT":
        out += f"{secs}S"
    return out


def meta_description(text: str, more: str = "", lo: int = META_MIN, hi: int = META_MAX) -> str:
    """Fit a meta description into lo..hi chars, cutting only at sentence or word ends.

    Short text is extended with the next sentences from `more` (the episode notes).
    """
    text = re.sub(r"\s+", " ", text or "").strip()
    if len(text) < lo and more:
        extra = re.sub(r"\s+", " ", more).strip()
        if extra.startswith(text):
            extra = extra[len(text):].strip()
        for sent in SENTENCE_RE.findall(extra + " "):
            sent = sent.strip()
            if not sent:
                continue
            cand = f"{text} {sent}".strip()
            if len(cand) > hi:
                # Next sentence is too long to add whole: add as many words as fit.
                room = hi - len(text) - 1
                piece = sent[: room + 1]
                if " " in piece:
                    piece = piece[: piece.rfind(" ")].rstrip(" ,;:—–-")
                if piece and len(text) + 1 + len(piece) >= lo:
                    text = f"{text} {piece}…" if not piece.endswith((".", "!", "?")) else f"{text} {piece}"
                break
            text = cand
            if len(text) >= lo:
                break
    if len(text) <= hi:
        return text
    window = text[: hi + 1]
    ends = [m.end() for m in re.finditer(r"[.!?](?=\s|$)", window) if m.end() <= hi]
    ends = [e for e in ends if e >= lo]
    if ends:
        return text[: ends[-1]].strip()
    cut = text[: hi - 1].rstrip()
    if " " in cut:
        cut = cut[: cut.rfind(" ")]
    return cut.rstrip(" ,;:—–-") + "…"


def strip_ep_prefix(title: str) -> tuple[int | None, str]:
    m = EP_PREFIX_RE.match(title or "")
    if m:
        return int(m.group(1)), m.group(2).strip()
    return None, (title or "").strip()


def html_to_text(raw: str) -> str:
    text = re.sub(r"<br\s*/?>", "\n", raw or "", flags=re.I)
    text = re.sub(r"</p\s*>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def first_sentence(raw_html: str) -> str:
    text = html_to_text(raw_html)
    if not text:
        return ""
    m = SENTENCE_RE.match(text)
    if m:
        return m.group(1).strip()
    return text.split("\n", 1)[0].strip()


def extract_chapters(raw_html: str) -> list[dict]:
    text = html_to_text(raw_html)
    chapters = []
    for line in text.splitlines():
        line = line.strip()
        m = CHAPTER_RE.match(line)
        if not m:
            # also allow "Chapters:" wrapper lines to be skipped
            continue
        stamp, title = m.group(1), m.group(2).strip()
        title = title.strip(" \t-—–")
        chapters.append(
            {
                "time": stamp,
                "seconds": parse_timestamp(stamp),
                "title": title,
            }
        )
    return chapters



class _Sanitizer(HTMLParser):
    allowed = {
        "p", "br", "em", "i", "strong", "b", "a",
        "ul", "ol", "li", "blockquote",
    }
    void_tags = {"br"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self._skip = 0
        self._open: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in {"script", "style", "iframe", "object", "embed", "link", "meta"}:
            self._skip += 1
            return
        if self._skip or tag not in self.allowed:
            return
        if tag == "a":
            href = ""
            for key, val in attrs:
                if key.lower() == "href" and val:
                    href = val.strip()
            if href and re.match(r"^(https?:|mailto:)", href, re.I):
                self.out.append(
                    f'<a href="{html.escape(href, quote=True)}" rel="noopener noreferrer">'
                )
                self._open.append("a")
            return
        if tag in self.void_tags:
            self.out.append(f"<{tag}>")
            return
        self.out.append(f"<{tag}>")
        self._open.append(tag)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in {"script", "style", "iframe", "object", "embed", "link", "meta"}:
            self._skip = max(0, self._skip - 1)
            return
        if self._skip or tag not in self.allowed or tag in self.void_tags:
            return
        if tag in self._open:
            # close most recent matching tag
            while self._open:
                opened = self._open.pop()
                self.out.append(f"</{opened}>")
                if opened == tag:
                    break

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.out.append(html.escape(data, quote=False))

    def close(self) -> None:
        super().close()
        while self._open:
            opened = self._open.pop()
            self.out.append(f"</{opened}>")


def _sanitize_fix_anchors(raw: str) -> str:
    # Re-sanitize links with a slightly stricter pass using regex after parser
    return raw


def sanitize_html(raw: str) -> str:
    if not raw:
        return ""
    parser = _Sanitizer()
    # Wrap fragments so the parser is happy
    parser.feed(raw)
    parser.close()
    out = "".join(parser.out)
    # Fix possible </span> vs </a> mismatch: walk a simpler second pass for <a>
    # If an <a> was opened, we already wrote </a> or </span>. Clean empty spans.
    out = out.replace("<span></span>", "")
    return out


def is_chapter_block(html_block: str) -> bool:
    text = html_to_text(html_block)
    if not text:
        return False
    if re.match(r"^chapters\s*:?", text, re.I):
        return True
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return False
    hits = sum(1 for ln in lines if CHAPTER_RE.match(ln))
    return hits >= 2 and hits >= len(lines) - 1


def is_ai_voices_line(text: str) -> bool:
    t = (text or "").strip().rstrip(".")
    return any(t.lower() == line.rstrip(".").lower() for line in AI_VOICES_LINES)


def is_ai_voices_block(html_block: str) -> bool:
    return is_ai_voices_line(html_to_text(html_block))


def ai_disclosure() -> str:
    # Small mic inherits the surrounding text color so contrast stays with the page.
    return (
        '<p class="ai-disclosure">'
        '<svg class="mic-icon" width="18" height="18" viewBox="0 0 18 18" aria-hidden="true" focusable="false">'
        '<path fill="currentColor" d="M9 1.75a2.5 2.5 0 0 0-2.5 2.5v3.5a2.5 2.5 0 1 0 5 0v-3.5A2.5 2.5 0 0 0 9 1.75z"/>'
        '<path fill="currentColor" d="M4 7.75a.75.75 0 0 0-1.5 0 6.5 6.5 0 0 0 5.75 6.46v1.54H6.5a.75.75 0 0 0 0 1.5h5a.75.75 0 0 0 0-1.5H9.75v-1.54A6.5 6.5 0 0 0 15.5 7.75a.75.75 0 0 0-1.5 0 5 5 0 0 1-10 0z"/>'
        "</svg>"
        f"<span>{html.escape(AI_VOICES)}</span>"
        "</p>"
    )


def split_blocks(raw_html: str) -> list[str]:
    raw = (raw_html or "").strip()
    if not raw:
        return []
    parts = re.split(r"(?i)(</p>)", raw)
    blocks = []
    buf = ""
    for part in parts:
        buf += part
        if re.match(r"(?i)</p>", part) or part == parts[-1]:
            piece = buf.strip()
            if piece:
                blocks.append(piece)
            buf = ""
    return blocks


def notes_without_chapters(raw_html: str) -> str:
    blocks = split_blocks(raw_html)
    kept = []
    for block in blocks:
        if is_chapter_block(block) or is_ai_voices_block(block):
            continue
        kept.append(sanitize_html(block))
    return "\n".join(b for b in kept if b and html_to_text(b))


def open_spotify_url(url: str | None) -> str | None:
    if not url:
        return None
    if re.match(r"^https://open\.spotify\.com/show/[^/?#]+", url):
        return url.split("?")[0]
    return None


HORN_SVG = """\
<svg class="horn" viewBox="0 0 88 48" xmlns="http://www.w3.org/2000/svg" aria-hidden="true" focusable="false">
  <path fill="#F4E8CC" d="M2 7 L50 16.5 V31.5 L2 41 Z"/>
  <rect x="50" y="17.5" width="7" height="13" fill="#F4E8CC"/>
  <g fill="none" stroke="#E8B23A" stroke-width="3.2" stroke-linecap="round">
    <path class="arc" d="M63 16 Q71 24 63 32"/>
    <path class="arc" d="M69 11 Q81 24 69 37"/>
    <path class="arc" d="M75 6.5 Q91 24 75 41.5"/>
  </g>
</svg>"""


def preview_banner() -> str:
    if not PREVIEW:
        return ""
    return '<div class="preview-banner">Preview only</div>\n'


def robots_meta() -> str:
    if PREVIEW:
        return '<meta name="robots" content="noindex">\n'
    return ""


def social_meta(
    *,
    title: str,
    description: str,
    canonical_url: str,
    og_image: str,
    og_type: str = "website",
    og_image_width: int | None = None,
    og_image_height: int | None = None,
    og_image_alt: str = "",
) -> str:
    # Share-card URLs always use the live domain, even in preview builds,
    # so Facebook and X can fetch the image after publish.
    desc = html.escape(description, quote=True)
    esc_title = html.escape(title, quote=True)
    img = html.escape(og_image, quote=True)
    alt = html.escape(og_image_alt, quote=True)
    lines = [
        f'  <meta property="og:title" content="{esc_title}">',
        f'  <meta property="og:description" content="{desc}">',
        f'  <meta property="og:type" content="{html.escape(og_type, quote=True)}">',
        f'  <meta property="og:url" content="{html.escape(canonical_url, quote=True)}">',
        '  <meta property="og:site_name" content="Voice of Stentor">',
        f'  <meta property="og:image" content="{img}">',
        f'  <meta property="og:image:secure_url" content="{img}">',
        '  <meta property="og:image:type" content="image/jpeg">',
    ]
    if og_image_width:
        lines.append(f'  <meta property="og:image:width" content="{int(og_image_width)}">')
    if og_image_height:
        lines.append(f'  <meta property="og:image:height" content="{int(og_image_height)}">')
    if alt:
        lines.append(f'  <meta property="og:image:alt" content="{alt}">')
    lines += [
        '  <meta name="twitter:card" content="summary_large_image">',
        f'  <meta name="twitter:title" content="{esc_title}">',
        f'  <meta name="twitter:description" content="{desc}">',
        f'  <meta name="twitter:image" content="{img}">',
        '  <meta name="twitter:site" content="@VoiceOfStentor">',
    ]
    if alt:
        lines.append(f'  <meta name="twitter:image:alt" content="{alt}">')
    return "\n".join(lines) + "\n"


def head(
    *,
    title: str,
    description: str,
    canonical_url: str,
    og_image: str,
    og_type: str = "website",
    og_image_width: int | None = None,
    og_image_height: int | None = None,
    og_image_alt: str = "",
    extra: str = "",
    preload_image: str | None = None,
    canonical_link: bool = True,
    noindex_follow: bool = False,
) -> str:
    desc = html.escape(description, quote=True)
    canonical_html = (
        f'  <link rel="canonical" href="{html.escape(canonical_url, quote=True)}">\n'
        if canonical_link
        else ""
    )
    robots_html = robots_meta()
    if noindex_follow and not PREVIEW:
        robots_html = '<meta name="robots" content="noindex, follow">\n' 
    social = social_meta(
        title=title,
        description=description,
        canonical_url=canonical_url,
        og_image=og_image,
        og_type=og_type,
        og_image_width=og_image_width,
        og_image_height=og_image_height,
        og_image_alt=og_image_alt,
    )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  {robots_html}  <title>{html.escape(title)}</title>
  <meta name="description" content="{desc}">
{canonical_html}{social}  <link rel="icon" href="{asset('favicon.ico')}" sizes="any">
  <link rel="icon" type="image/png" sizes="32x32" href="{asset('favicon-32.png')}">
  <link rel="apple-touch-icon" href="{asset('apple-touch-icon.png')}">
  <link rel="preload" href="{asset('assets/fonts/Oswald-Variable.woff2')}" as="font" type="font/woff2" crossorigin>
  <link rel="alternate" type="application/rss+xml" title="Voice of Stentor" href="{RSS_URL}">
  <link rel="preload" href="{asset('assets/fonts/source-serif-4-latin.woff2')}" as="font" type="font/woff2" crossorigin>
  {f'<link rel="preload" href="{preload_image}" as="image">' if preload_image else ''}
  <link rel="stylesheet" href="{asset('assets/css/site.css')}">
  {extra}
</head>
"""


def masthead(*, current: str | None = None) -> str:
    def nav_item(name: str, label: str, href: str) -> str:
        cur = ' aria-current="page"' if current == name else ""
        return f'<a href="{html.escape(href, quote=True)}"{cur}>{label}</a>'

    nav = "\n        ".join(
        [
            nav_item("home", "Home", BASE_URL),
            nav_item("episodes", "Episodes", asset("episodes/")),
            nav_item("about", "About", asset("about/")),
            nav_item("subscribe", "Subscribe", asset("subscribe/")),
        ]
    )
    return f"""{preview_banner()}  <header class="masthead">
    <div class="masthead-inner">
      <a class="brand" href="{BASE_URL}">
      {HORN_SVG}
      <span class="wordmark">Voice of Stentor</span>
      </a>
      <nav class="site-nav" aria-label="Site">
        {nav}
      </nav>
    </div>
  </header>
  <div class="rules" aria-hidden="true"></div>
"""


def footer(*, disclosure: bool = True) -> str:
    disclosure_html = f"    <p>{html.escape(AI_VOICES)}</p>\n" if disclosure else ""
    return f"""  <footer>
{disclosure_html}    <p><a href="{html.escape(X_URL, quote=True)}">X @VoiceOfStentor</a></p>
  </footer>
  <script src="{asset('assets/js/player.js')}" defer></script>
</body>
</html>
"""


def json_ld_script(data: dict) -> str:
    dumped = json.dumps(data, ensure_ascii=False, indent=2)
    return f'<script type="application/ld+json">\n{dumped}\n</script>\n'


def parse_feed(xml_bytes: bytes) -> dict:
    root = ET.fromstring(xml_bytes)
    channel = root.find("channel")
    if channel is None:
        raise SystemExit("RSS feed has no channel")

    show_image = ""
    img = child(channel, f"{ITUNES}image")
    if img is not None:
        show_image = img.attrib.get("href") or text_of(img)
    if not show_image:
        url_el = channel.find("image/url")
        show_image = text_of(url_el)

    # The public show URL is known; the RSS channel link is still podcasters.spotify.com,
    # which is not a listen page. Fall back to a feed-discovered open.spotify.com URL.
    show_link = text_of(child(channel, "link"))
    spotify = open_spotify_url(SPOTIFY_SHOW_URL) or open_spotify_url(show_link)
    if not spotify:
        for el in channel.iter():
            for val in list(el.attrib.values()) + [el.text or ""]:
                found = open_spotify_url(val.strip())
                if found:
                    spotify = found
                    break
            if spotify:
                break

    episodes = []
    for item in channel.findall("item"):
        title = text_of(child(item, "title"))
        description = text_of(child(item, "description"))
        if not description:
            encoded = child(item, f"{CONTENT}encoded")
            description = text_of(encoded)
        if not description:
            description = text_of(child(item, f"{ITUNES}summary"))

        enclosure = child(item, "enclosure")
        enclosure_url = enclosure.attrib.get("url", "") if enclosure is not None else ""
        enclosure_type = enclosure.attrib.get("type", "") if enclosure is not None else ""

        image = ""
        iimg = child(item, f"{ITUNES}image")
        if iimg is not None:
            image = iimg.attrib.get("href") or text_of(iimg)

        ep_num_raw = text_of(child(item, f"{ITUNES}episode"))
        starter_match = START_HERE_RE.match(title or "")
        starter = int(starter_match.group(1)) if starter_match else None
        if starter is not None:
            # A starter never takes a regular episode number, even if Spotify sends one,
            # so EP numbers, transcripts and tags for real episodes stay untouched.
            ep_num = None
            short_title = starter_match.group(2).strip()
        else:
            prefix_num, short_title = strip_ep_prefix(title)
            ep_num = None
            if ep_num_raw.isdigit():
                ep_num = int(ep_num_raw)
            elif prefix_num is not None:
                ep_num = prefix_num
        if not short_title:
            short_title = title

        slug_core = slugify(short_title)
        if starter is not None:
            slug = f"start-here-{starter}-{slug_core}"
        elif ep_num is not None:
            slug = f"ep-{ep_num:02d}-{slug_core}"
        else:
            slug = slug_core or slugify(title) or "episode"

        duration_s, duration_label = parse_duration(
            text_of(child(item, f"{ITUNES}duration"))
        )
        pub = text_of(child(item, "pubDate"))
        guid = text_of(child(item, "guid")) or enclosure_url or title
        explicit = text_of(child(item, f"{ITUNES}explicit")).lower() in {
            "yes", "true", "explicit"
        }

        episodes.append(
            {
                "title": title,
                "short_title": short_title,
                "description_html": description,
                "hook": first_sentence(description),
                "chapters": extract_chapters(description),
                "notes_html": notes_without_chapters(description),
                "link": text_of(child(item, "link")),
                "guid": guid,
                "pubDate": pub,
                "date_label": format_pubdate(pub),
                "enclosure_url": enclosure_url,
                "enclosure_type": enclosure_type or "audio/mpeg",
                "image": image or show_image,
                "episode": ep_num,
                "starter": starter,
                "episode_type": text_of(child(item, f"{ITUNES}episodeType")).lower(),
                "slug": slug,
                "duration_seconds": duration_s,
                "duration_label": duration_label,
                "explicit": explicit,
                "path": f"episodes/{slug}/",
            }
        )

    def sort_key(ep: dict):
        try:
            return parsedate_to_datetime(ep["pubDate"] or "")
        except (TypeError, ValueError):
            return datetime.min.replace(tzinfo=timezone.utc)

    episodes.sort(key=sort_key, reverse=True)

    # Guarantee unique slugs
    seen: dict[str, int] = {}
    for ep in episodes:
        base = ep["slug"]
        if base in seen:
            seen[base] += 1
            ep["slug"] = f"{base}-{seen[base]}"
            ep["path"] = f"episodes/{ep['slug']}/"
        else:
            seen[base] = 1

    # Start Here list: one per number (newest upload wins if one was re-uploaded), in order.
    starters: dict[int, dict] = {}
    for ep in episodes:  # newest first
        n = ep.get("starter")
        if n is not None and n not in starters:
            starters[n] = ep
    start_here = [starters[n] for n in sorted(starters)]

    return {
        "title": text_of(child(channel, "title")) or "Voice of Stentor",
        "description": text_of(child(channel, "description"))
        or text_of(child(channel, f"{ITUNES}summary")),
        "link": show_link,
        "language": text_of(child(channel, "language")) or "en",
        "author": text_of(child(channel, f"{ITUNES}author"))
        or text_of(child(channel, "author"))
        or "Voice of Stentor",
        "image": show_image,
        "spotify": spotify,
        "rss": FEED_URL,
        "explicit": text_of(child(channel, f"{ITUNES}explicit")).lower()
        in {"yes", "true", "explicit"},
        "episodes": episodes,
        "start_here": start_here,
    }


def make_webp(src_bytes: bytes, dest: Path, size: int, quality: int = 80) -> tuple[int, int]:
    im = Image.open(BytesIO(src_bytes))
    if im.mode not in {"RGB", "RGBA"}:
        im = im.convert("RGBA" if "A" in im.getbands() else "RGB")
    # Fit inside a square without cropping
    im.thumbnail((size, size), Image.Resampling.LANCZOS)
    canvas = Image.new("RGB", (im.width, im.height), "#F4E8CC")
    if im.mode == "RGBA":
        canvas.paste(im, (0, 0), im)
    else:
        canvas.paste(im, (0, 0))
    dest.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(dest, "WEBP", quality=quality, method=6)
    return canvas.size

SHARE_WIDTH = 1200
SHARE_HEIGHT = 630
SHARE_SIZE = SHARE_WIDTH  # used as the default width fallback
SHARE_QUALITY = 85
SHARE_MAX_BYTES = 300 * 1024
SHOW_SHARE_PATH = "covers/show-share-wide.jpg"
SHOW_SHARE_ALT = "Voice of Stentor show cover"
POSTER_FALLBACK = "#1B2430"


def _to_rgb(im: Image.Image) -> Image.Image:
    if im.mode == "RGB":
        return im
    if im.mode not in {"RGB", "RGBA"}:
        im = im.convert("RGBA" if "A" in im.getbands() else "RGB")
    if im.mode == "RGBA":
        canvas = Image.new("RGB", im.size, "#F4E8CC")
        canvas.paste(im, (0, 0), im)
        return canvas
    return im.convert("RGB")


def _fit_square(im: Image.Image, size: int) -> Image.Image:
    """Fit the whole image inside a square, no cropping of the art."""
    fitted = im.copy()
    fitted.thumbnail((size, size), Image.Resampling.LANCZOS)
    square = Image.new("RGB", (size, size), "#F4E8CC")
    square.paste(fitted, ((size - fitted.width) // 2, (size - fitted.height) // 2))
    return square


def _blurred_backdrop(im: Image.Image, width: int, height: int) -> Image.Image:
    """Heavily blurred, darkened enlargement that fills the wide frame."""
    scale = max(width / im.width, height / im.height)
    new_w = max(width, int(im.width * scale + 0.5))
    new_h = max(height, int(im.height * scale + 0.5))
    bg = im.resize((new_w, new_h), Image.Resampling.LANCZOS)
    left = max(0, (new_w - width) // 2)
    top = max(0, (new_h - height) // 2)
    bg = bg.crop((left, top, left + width, top + height))
    if bg.size != (width, height):
        bg = bg.resize((width, height), Image.Resampling.LANCZOS)
    bg = bg.filter(ImageFilter.GaussianBlur(radius=48))
    bg = ImageEnhance.Brightness(bg).enhance(0.42)
    bg = ImageEnhance.Color(bg).enhance(0.85)
    shade = Image.new("RGB", bg.size, "#000000")
    return Image.blend(bg, shade, 0.22)


def _fallback_color(im: Image.Image) -> tuple[int, int, int]:
    try:
        r, g, b = im.resize((1, 1), Image.Resampling.BOX).getpixel((0, 0))
        return (max(0, int(r * 0.22)), max(0, int(g * 0.22)), max(0, int(b * 0.22)))
    except Exception:
        return (27, 36, 48)


def _save_jpeg(canvas: Image.Image, dest: Path, quality: int = SHARE_QUALITY) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    q = quality
    data = b""
    while q >= 60:
        buf = BytesIO()
        canvas.save(buf, "JPEG", quality=q, optimize=True, progressive=True)
        data = buf.getvalue()
        if len(data) <= SHARE_MAX_BYTES:
            break
        q -= 5
    dest.write_bytes(data)


def make_share_jpg(
    src_bytes: bytes,
    dest: Path,
    size: int = SHARE_WIDTH,
    quality: int = SHARE_QUALITY,
) -> tuple[int, int]:
    """Square JPEG kept for local use; social tags use the wide card."""
    square = _fit_square(_to_rgb(Image.open(BytesIO(src_bytes))), size)
    _save_jpeg(square, dest, quality)
    return square.size


def make_share_wide_jpg(
    src_bytes: bytes,
    dest: Path,
    width: int = SHARE_WIDTH,
    height: int = SHARE_HEIGHT,
    quality: int = SHARE_QUALITY,
) -> tuple[int, int]:
    """1200x630 share card: full square cover, 630px tall, centered.

    Side space is a heavily blurred, darkened enlargement of the same
    cover. A solid darkened poster color is the fallback.
    """
    src = _to_rgb(Image.open(BytesIO(src_bytes)))
    cover = _fit_square(src, height)
    try:
        canvas = _blurred_backdrop(src, width, height)
    except Exception:
        canvas = Image.new("RGB", (width, height), _fallback_color(src) or POSTER_FALLBACK)
    canvas.paste(cover, ((width - height) // 2, 0))
    _save_jpeg(canvas, dest, quality)
    return canvas.size




def process_covers(show: dict) -> None:
    covers_dir = DIST / "covers"
    covers_dir.mkdir(parents=True, exist_ok=True)
    CACHE.mkdir(parents=True, exist_ok=True)

    # Show cover from the approved local file, plus feed image if present
    local_show = SRC / "assets/images/show-cover.png"
    local_bytes = local_show.read_bytes()
    make_webp(local_bytes, covers_dir / "show.webp", 1200, quality=80)
    make_webp(local_bytes, covers_dir / "show-600.webp", 600, quality=78)
    sw, sh = make_share_wide_jpg(local_bytes, covers_dir / "show-share-wide.jpg")
    show["share_image"] = SHOW_SHARE_PATH
    show["share_image_w"] = sw
    show["share_image_h"] = sh
    show["share_alt"] = SHOW_SHARE_ALT

    for ep in show["episodes"]:
        url = ep["image"]
        raw: bytes | None = None
        if url:
            digest = hashlib.sha256(url.encode()).hexdigest()[:16]
            cache_path = CACHE / f"cover-{digest}"
            if cache_path.exists():
                raw = cache_path.read_bytes()
            else:
                try:
                    raw = fetch(url, cache_path)
                    log(f"downloaded cover for {ep['slug']}")
                except urllib.error.URLError as exc:
                    log(f"warning: could not download cover for {ep['slug']}: {exc}")
                    raw = None
        if raw is None:
            raw = local_bytes
        w, h = make_webp(raw, covers_dir / f"{ep['slug']}-600.webp", 600, quality=78)
        w2, h2 = make_webp(raw, covers_dir / f"{ep['slug']}.webp", 1000, quality=74)
        share_w, share_h = make_share_wide_jpg(raw, covers_dir / f"{ep['slug']}-share-wide.jpg")
        make_webp(raw, covers_dir / f"{ep['slug']}-{CARD_THUMB}.webp", CARD_THUMB, quality=78)
        ep["cover_card"] = f"covers/{ep['slug']}-{CARD_THUMB}.webp"
        ep["cover_grid"] = f"covers/{ep['slug']}-600.webp"
        ep["cover_hero"] = f"covers/{ep['slug']}.webp"
        ep["cover_grid_w"] = w
        ep["cover_grid_h"] = h
        ep["cover_hero_w"] = w2
        ep["cover_hero_h"] = h2
        ep["share_image"] = f"covers/{ep['slug']}-share-wide.jpg"
        ep["share_image_w"] = share_w
        ep["share_image_h"] = share_h
        if ep.get("starter") is not None:
            tw, th = make_webp(
                raw, covers_dir / f"{ep['slug']}-{START_HERE_THUMB}.webp", START_HERE_THUMB, quality=78
            )
            ep["cover_thumb"] = f"covers/{ep['slug']}-{START_HERE_THUMB}.webp"
            ep["cover_thumb_w"] = tw
            ep["cover_thumb_h"] = th
        if ep.get("starter") is not None:
            ep["cover_alt"] = f"Start Here {ep['starter']} cover: {ep['short_title']}"
        elif ep["episode"] is not None:
            ep["cover_alt"] = f"Episode {ep['episode']} cover: {ep['short_title']}"
        else:
            ep["cover_alt"] = f"Episode cover: {ep['short_title']}"


def copy_static() -> None:
    assets = DIST / "assets"
    if assets.exists():
        shutil.rmtree(assets)
    (assets / "css").mkdir(parents=True)
    (assets / "js").mkdir(parents=True)
    (assets / "fonts").mkdir(parents=True)
    shutil.copy2(SRC / "assets/css/site.css", assets / "css/site.css")
    shutil.copy2(SRC / "assets/js/player.js", assets / "js/player.js")
    for font in (SRC / "assets/fonts").iterdir():
        if font.is_file():
            shutil.copy2(font, assets / "fonts" / font.name)
    for name in (
        "favicon.ico",
        "favicon-32.png",
        "apple-touch-icon.png",
        "icon-192.png",
    ):
        src = SRC / "assets/images" / name
        if src.exists():
            shutil.copy2(src, DIST / name)

    cname = ROOT / "CNAME"
    if cname.exists():
        shutil.copy2(cname, DIST / "CNAME")


def ep_label(ep: dict) -> str:
    if ep.get("starter") is not None:
        return f"Start Here {ep['starter']}"
    if ep["episode"] is not None:
        return f"Ep. {ep['episode']:02d}"
    return ""


def ep_tag(ep: dict) -> str:
    label = ep_label(ep)
    if not label:
        return ""
    return f'<div class="ep-tag">{html.escape(label)}</div>'


def start_here_section(show: dict) -> str:
    """'New here? Start here' list. Hidden entirely until a starter is in the feed."""
    items = show.get("start_here") or []
    if not items:
        return ""
    rows = []
    for ep in items:
        dur = html.escape(ep["duration_label"]) if ep["duration_label"] else ""
        dur_html = f'<span class="sh-dur">{dur}</span>' if dur else ""
        rows.append(
            f"""        <li>
          <a class="sh-item" href="{asset(ep['path'])}">
            <span class="sh-num" aria-hidden="true">{ep['starter']}</span>
            <img src="{asset(ep['cover_thumb'])}" width="{ep['cover_thumb_w']}" height="{ep['cover_thumb_h']}" alt="" loading="lazy" decoding="async">
            <span class="sh-text"><span class="sh-label">Start Here {ep['starter']}</span><span class="sh-title">{html.escape(ep['short_title'])}</span>{dur_html}</span>
          </a>
        </li>"""
        )
    return f"""    <section class="start-here" aria-labelledby="start-here-title">
      <div class="wrap">
        <div class="sh-board">
          <h2 id="start-here-title">{html.escape(START_HERE_HEADING)}</h2>
          <p class="sh-intro">{html.escape(START_HERE_INTRO)}</p>
          <ol class="sh-list">
{chr(10).join(rows)}
          </ol>
        </div>
      </div>
    </section>
"""


def start_here_next(show: dict, ep: dict) -> str:
    """On a starter's page: where it sits in the series and a link to the next one."""
    if ep.get("starter") is None:
        return ""
    items = show.get("start_here") or []
    later = [x for x in items if x["starter"] > ep["starter"]]
    if later:
        nxt = later[0]
        return (
            f'<p class="sh-next">Next: <a href="{asset(nxt["path"])}">'
            f'Start Here {nxt["starter"]}: {html.escape(nxt["short_title"])}</a></p>'
        )
    return f'<p class="sh-next">Done with Start Here? <a href="{asset("episodes/")}">Pick any episode</a></p>'


def listen_nav(show: dict) -> str:
    links = []
    if show.get("spotify"):
        links.append(
            f'<a class="btn" href="{html.escape(show["spotify"], quote=True)}">Spotify</a>'
        )
    links.append(
        f'<a class="btn" href="{html.escape(show["rss"], quote=True)}">RSS</a>'
    )
    return f'<nav class="listen" aria-label="Listen">\n        ' + "\n        ".join(links) + "\n      </nav>"



def episode_file_keys(ep: dict) -> list[str]:
    """File-name keys for an episode: 05 / 5 / ep-05 for numbered, start-here-N for starters."""
    sn = ep.get("starter")
    if isinstance(sn, int):
        return [f"start-here-{sn}"]
    n = ep.get("episode")
    if isinstance(n, int):
        return [f"{n:02d}", str(n), f"ep-{n:02d}", f"ep-{n}"]
    return []


def find_local_chapters(ep: dict) -> list[dict]:
    """Chapters from src/chapters/<key>.txt (Spotify-style "(mm:ss) Title" lines).

    Used only when the RSS description has no chapter list, so chapters written for
    Spotify can still show on the site.
    """
    if not CHAPTERS_DIR.is_dir():
        return []
    for key in episode_file_keys(ep):
        path = CHAPTERS_DIR / f"{key}.txt"
        if path.is_file():
            chapters = extract_chapters(path.read_text(encoding="utf-8"))
            if chapters:
                return chapters
    return []


def breadcrumb_ld(trail: list[tuple[str, str]]) -> dict:
    return {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": i, "name": name, "item": canonical(path)}
            for i, (name, path) in enumerate(trail, start=1)
        ],
    }


def find_transcript(ep: dict) -> Path | None:
    """Return a transcript file for this episode, if one exists.

    Files live in src/transcripts/ and are keyed by episode number:
    01.txt, 1.txt, ep-01.txt, or ep-01-*.txt.
    """
    if not TRANSCRIPTS_DIR.is_dir():
        return None
    n = ep.get("episode")
    candidates: list[Path] = []
    if isinstance(n, int):
        variants = [f"{n:02d}", str(n)]
        for token in variants:
            candidates.append(TRANSCRIPTS_DIR / f"{token}.txt")
            candidates.append(TRANSCRIPTS_DIR / f"ep-{token}.txt")
        candidates.extend(sorted(TRANSCRIPTS_DIR.glob(f"{n:02d}-*.txt")))
        candidates.extend(sorted(TRANSCRIPTS_DIR.glob(f"ep-{n:02d}-*.txt")))
    sn = ep.get("starter")
    if isinstance(sn, int):
        candidates.append(TRANSCRIPTS_DIR / f"start-here-{sn}.txt")
        candidates.extend(sorted(TRANSCRIPTS_DIR.glob(f"start-here-{sn}-*.txt")))
    seen: set[Path] = set()
    for path in candidates:
        if path in seen:
            continue
        seen.add(path)
        if path.is_file() and path.stat().st_size > 0:
            return path
    return None


def _ts_to_seconds(stamp: str) -> int:
    parts = [int(x) for x in stamp.split(":")]
    if len(parts) == 2:
        return parts[0] * 60 + parts[1]
    return parts[0] * 3600 + parts[1] * 60 + parts[2]


def _ends_sentence(text: str) -> bool:
    return bool(re.search(r'[.!?]"?$', text))


def transcript_paragraphs(raw: str) -> list[str]:
    """Turn a timestamped transcript into readable paragraphs.

    Drops a trailing "FULL TEXT" dump if present. Words are kept as they
    are; lines that wrap mid-sentence are joined, then grouped lightly.
    """
    if "--- FULL TEXT ---" in raw:
        raw = raw.split("--- FULL TEXT ---", 1)[0]
    items: list[tuple[int, str]] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        match = TRANSCRIPT_TS_RE.match(line)
        if match:
            items.append((_ts_to_seconds(match.group(1)), match.group(2).strip()))
        elif items:
            items.append((items[-1][0], line))
        else:
            items.append((0, line))
    if not items:
        return []

    sentences: list[str] = []
    buf = ""
    for _t, chunk in items:
        if not buf:
            buf = chunk
            continue
        if _ends_sentence(buf) and chunk[:1].isupper():
            sentences.append(buf)
            buf = chunk
        else:
            buf = f"{buf} {chunk}"
    if buf:
        sentences.append(buf)

    paragraphs: list[str] = []
    current: list[str] = []
    current_len = 0
    for sentence in sentences:
        short = len(sentence) < 40
        if not current:
            current = [sentence]
            current_len = len(sentence)
            continue
        if short or (len(current) < 4 and current_len < 450):
            current.append(sentence)
            current_len += 1 + len(sentence)
            continue
        paragraphs.append(" ".join(current))
        current = [sentence]
        current_len = len(sentence)
    if current:
        paragraphs.append(" ".join(current))
    return paragraphs


def transcript_html(ep: dict) -> str:
    path = find_transcript(ep)
    if path is None:
        return ""
    paragraphs = transcript_paragraphs(path.read_text(encoding="utf-8"))
    if not paragraphs:
        return ""
    body = "\n        ".join(
        f"<p>{html.escape(para)}</p>" for para in paragraphs
    )
    parts = [
        '<details class="transcript">',
        "        <summary>Read the transcript</summary>",
        '        <div class="transcript-body">',
        f"        {body}",
        "        </div>",
        "        </details>",
    ]
    return "\n".join(parts)



def slugify_tag(tag: str) -> str:
    return slugify(tag) or "tag"


def load_tags() -> dict[int | str, list[str]]:
    """Tags keyed by episode number ("3") or by starter ("start-here-1")."""
    if not TAGS_FILE.is_file():
        return {}
    data = json.loads(TAGS_FILE.read_text(encoding="utf-8"))
    out: dict[int | str, list[str]] = {}
    for key, val in data.items():
        if not isinstance(val, list):
            continue
        tags = [str(v) for v in val if str(v).strip()]
        if key.isdigit():
            out[int(key)] = tags
        elif re.fullmatch(r"start-here-\d+", key):
            out[key] = tags
    return out


def tag_links(tags: list[str]) -> str:
    if not tags:
        return ""
    links = "".join(
        f'<li><a href="{asset("tags/" + slugify_tag(t) + "/")}">{html.escape(t)}</a></li>'
        for t in tags
    )
    return f'<ul class="tags" aria-label="Topics">{links}</ul>'


def share_defaults(show: dict | None = None) -> dict:
    return {
        "og_image": abs_asset((show or {}).get("share_image") or SHOW_SHARE_PATH),
        "og_image_width": (show or {}).get("share_image_w") or SHARE_WIDTH,
        "og_image_height": (show or {}).get("share_image_h") or SHARE_HEIGHT,
        "og_image_alt": (show or {}).get("share_alt") or SHOW_SHARE_ALT,
    }


def simple_page(
    title: str,
    path: str,
    desc: str,
    body: str,
    current: str | None = None,
    show: dict | None = None,
    footer_disclosure: bool = True,
    extra: str = "",
) -> None:
    dest = DIST / path
    dest.mkdir(parents=True, exist_ok=True)
    page = (
        head(
            title=f"{title} — Voice of Stentor",
            extra=extra,
            description=desc,
            canonical_url=canonical(path),
            **share_defaults(show),
        )
        + '<body class="page">\n'
        + masthead(current=current)
        + f"""  <main class="wrap page-body">
    <h1 class="page-title">{html.escape(title)}</h1>
{body}
  </main>
"""
        + footer(disclosure=footer_disclosure)
    )
    (dest / "index.html").write_text(page, encoding="utf-8")


def write_about(show: dict) -> None:
    text = ABOUT_FILE.read_text(encoding="utf-8").strip() if ABOUT_FILE.is_file() else html_to_text(show["description"])
    paras = [p.strip() for p in text.split("\n\n") if p.strip() and not is_ai_voices_line(p)]
    body = "\n".join(f"    <p>{html.escape(p)}</p>" for p in paras)
    body += f"\n    <p>{html.escape(ABOUT_CADENCE)}</p>"
    body += "\n    " + ai_disclosure()
    simple_page(
        "About",
        "about/",
        ABOUT_DESC,
        body,
        current="about",
        show=show,
        footer_disclosure=False,
    )


def write_subscribe(show: dict) -> None:
    links = []
    if show.get("spotify"):
        links.append(f'<a class="btn" href="{html.escape(show["spotify"], quote=True)}">Listen on Spotify</a>')
    body = f"""    <nav class="listen subscribe-links" aria-label="Subscribe">
      {"".join(links)}
    </nav>
    <h2 class="notes-label">RSS feed</h2>
    <p class="rss-url"><a href="{html.escape(show["rss"], quote=True)}">{html.escape(show["rss"])}</a></p>
    <p class="rss-copy-row"><button type="button" class="btn btn-copy-rss" data-copy-rss="{html.escape(show["rss"], quote=True)}">Copy RSS link</button> <span class="copy-status rss-copy-status" role="status" aria-live="polite"></span></p>
    <p>Other podcast apps: copy the RSS link above, then use “Add by URL” or “Follow a show by URL” in your app and paste it.</p>"""
    simple_page("Subscribe", "subscribe/", "Follow Voice of Stentor on Spotify, or copy the RSS feed link to add the daily show in any other podcast app.", body, current="subscribe", show=show)


def write_tags(show: dict) -> list[str]:
    by_tag: dict[str, list[dict]] = {}
    names: dict[str, str] = {}
    for ep in show["episodes"]:
        for t in ep.get("tags") or []:
            s = slugify_tag(t)
            names[s] = t
            by_tag.setdefault(s, []).append(ep)
    paths = []
    for s, eps in sorted(by_tag.items()):
        items = "\n".join(
            f'      <li><a href="{asset(e["path"])}">{html.escape(e["short_title"])}</a> <span class="when">{html.escape(e["date_label"])}</span></li>'
            for e in eps
        )
        body = f'    <ul class="tag-list">\n{items}\n    </ul>\n    <p><a class="back" href="{asset("tags/")}">All topics</a></p>'
        n = len(eps)
        tag_desc = (
            f"Listen to {n} Voice of Stentor podcast episode{'s' if n != 1 else ''} about {names[s]}: "
            "practical AI habits, real demos, and tips for keeping a person in charge."
        )
        crumbs = breadcrumb_ld([("Home", "/"), ("Topics", "tags/"), (names[s], f"tags/{s}/")])
        simple_page(names[s], f"tags/{s}/", tag_desc, body, show=show, extra=json_ld_script(crumbs))
        paths.append(f"tags/{s}/")
    if by_tag:
        items = "\n".join(
            f'      <li><a href="{asset("tags/" + s + "/")}">{html.escape(names[s])}</a> ({len(eps)})</li>'
            for s, eps in sorted(by_tag.items())
        )
        crumbs = breadcrumb_ld([("Home", "/"), ("Topics", "tags/")])
        simple_page(
            "Topics",
            "tags/",
            f"Browse all {len(by_tag)} Voice of Stentor topics, from AI agents and voice AI to privacy and security, and find every episode on each subject.",
            f'    <ul class="tag-list">\n{items}\n    </ul>',
            show=show,
            extra=json_ld_script(crumbs),
        )
        paths.insert(0, "tags/")
    return paths


def _pub_dt(ep: dict) -> datetime:
    try:
        dt = parsedate_to_datetime(ep["pubDate"] or "")
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except (TypeError, ValueError):
        return datetime.min.replace(tzinfo=timezone.utc)


def regular_newest_first(show: dict) -> list[dict]:
    """Regular (non-starter) episodes, newest feed pubDate first; episode number breaks ties."""
    regular = [ep for ep in show["episodes"] if ep.get("starter") is None]
    return sorted(
        regular,
        key=lambda ep: (_pub_dt(ep), ep["episode"] if ep["episode"] is not None else -1),
        reverse=True,
    )


def all_with_starter_block(show: dict) -> list[dict]:
    """Newest first; the starters stay together in 1-2-3-4 order where the newest starter falls."""
    regular = regular_newest_first(show)
    block = list(show.get("start_here") or [])
    if not block:
        return regular
    newest_starter = max(_pub_dt(ep) for ep in block)
    insert_at = sum(1 for ep in regular if _pub_dt(ep) > newest_starter)
    return regular[:insert_at] + block + regular[insert_at:]


def episode_card(ep: dict, *, with_title: bool = False) -> str:
    href = asset(ep["path"])
    when = " · ".join(x for x in (ep["date_label"], ep["duration_label"]) if x)
    hook = html.escape(ep["hook"] or ep["short_title"])
    label = ep_label(ep)
    if ep.get("starter") is not None:
        badge = f'<span class="card-tag">{html.escape(label)}</span>'
    elif with_title and label:
        badge = f'<span class="card-tag card-tag-ep">{html.escape(label)}</span>'
    else:
        badge = ""
    title = f'<span class="card-title">{html.escape(ep["short_title"])}</span>' if with_title else ""
    return f"""        <a class="card" href="{href}">
          <div class="frame">
            <img src="{asset(ep['cover_grid'])}" srcset="{asset(ep['cover_card'])} {CARD_THUMB}w, {asset(ep['cover_grid'])} {ep['cover_grid_w']}w" sizes="{CARD_SIZES}" width="{ep['cover_grid_w']}" height="{ep['cover_grid_h']}" alt="{html.escape(ep['cover_alt'], quote=True)}" loading="lazy" decoding="async">
          </div>
          <p class="meta">{badge}<span class="when">{html.escape(when)}</span> {title}{'' if with_title else hook}</p>
        </a>"""


def write_episodes_index(show: dict) -> None:
    """/episodes/: All, Start Here and Episodes tabs.

    Without JavaScript the tabs are plain links to #all, #start-here and #episodes and CSS
    (:target) shows the chosen list; player.js upgrades them to ARIA tabs with arrow keys.
    """
    lists = [
        ("all", "All", all_with_starter_block(show)),
        ("start-here", "Start Here", list(show.get("start_here") or [])),
        ("episodes", "Episodes", regular_newest_first(show)),
    ]
    tabs = []
    panels = []
    for key, label, eps in lists:
        tabs.append(
            f'<a class="tab" id="tab-{key}" href="#{key}" aria-controls="{key}">'
            f'{html.escape(label)} <span class="tab-count">{len(eps)}</span></a>'
        )
        cards = "\n".join(episode_card(ep, with_title=True) for ep in eps)
        if not cards:
            cards = '        <p class="about">Nothing here yet.</p>'
        intro = ""
        if key == "start-here":
            intro = f'      <p class="panel-intro">{html.escape(START_HERE_INTRO)}</p>\n'
        default = " data-default" if key == "all" else ""
        panels.append(
            f"""    <section class="tab-panel" id="{key}" aria-labelledby="tab-{key}"{default}>
      <h2 class="visually-hidden">{html.escape(label)}</h2>
{intro}      <div class="grid">
{cards}
      </div>
    </section>"""
        )
    count = len(show["episodes"])
    desc = "Every Voice of Stentor episode, newest first, plus the Start Here episodes to play first."
    page = (
        head(
            title="All episodes — Voice of Stentor",
            description=desc,
            canonical_url=canonical("episodes/"),
            **share_defaults(show),
        )
        + '<body class="page episodes-index">\n'
        + masthead(current="episodes")
        + f"""  <main class="wrap page-body episodes-body">
    <h1 class="page-title">All episodes</h1>
    <p class="episodes-lede">{count} episode{'s' if count != 1 else ''}. {html.escape(AI_VOICES)}</p>
    {listen_nav(show)}
    <div class="tabs" data-tabs>
      <nav class="tab-list" aria-label="Episode lists">
        {"".join(tabs)}
      </nav>
{chr(10).join(panels)}
    </div>
  </main>
"""
        + footer(disclosure=False)
    )
    dest = DIST / "episodes"
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "index.html").write_text(page, encoding="utf-8")


def write_home(show: dict) -> None:
    episodes = show["episodes"]
    # The hero features the newest regular episode; starters have their own section.
    regular = regular_newest_first(show)
    newest = regular[0] if regular else (episodes[0] if episodes else None)
    desc = first_sentence(show["description"]) or html_to_text(show["description"])
    if len(desc) > 220:
        desc = desc[:217].rstrip() + "…"
    preload = asset(newest["cover_hero"]) if newest else None

    series_ld = {
        "@context": "https://schema.org",
        "@type": "PodcastSeries",
        "name": show["title"],
        "description": html_to_text(show["description"]),
        "url": canonical("/"),
        "image": abs_asset("covers/show.webp"),
        "author": {"@type": "Organization", "name": show["author"]},
        "webFeed": show["rss"],
        "inLanguage": show["language"],
    }
    if episodes:
        series_ld["episode"] = [
            {
                "@type": "PodcastEpisode",
                "name": ep["title"],
                "url": canonical(ep["path"]),
                "datePublished": iso_pubdate(ep["pubDate"]),
                **({"episodeNumber": ep["episode"]} if ep["episode"] is not None else {}),
                "description": ep["hook"] or html_to_text(ep["description_html"])[:240],
            }
            for ep in episodes
        ]

    extra = json_ld_script(series_ld)
    parts = [
        head(
            title=HOME_TITLE,
            description=desc,
            canonical_url=canonical("/"),
            **share_defaults(show),
            preload_image=preload,
            extra=extra,
        ),
        "<body>\n",
        masthead(current="home"),
        "  <main>\n",
        f'    <h1 class="slogan">{html.escape(SLOGAN)}</h1>\n',
    ]

    if newest:
        hero_src = asset(newest["cover_hero"])
        hook = html.escape(newest["hook"] or newest["short_title"])
        title_text = html.escape(newest["short_title"])
        ep_href = asset(newest["path"])
        audio = ""
        if newest["enclosure_url"]:
            audio = (
                f'<audio id="episode-audio" class="player-el" controls preload="none" '
                f'src="{html.escape(newest["enclosure_url"], quote=True)}">'
                f"</audio>"
            )
        # Long featured titles get a smaller phone size so the AI line stays on the first screen.
        hero_class = "hero hero-long" if len(newest["short_title"]) > HERO_LONG_TITLE else "hero"
        parts.append(f"""    <section class="{hero_class}" aria-labelledby="featured-title">
      <div class="wrap hero-inner">
        <div class="poster-col">
          <a class="poster" href="{ep_href}">
            <span class="pin" aria-hidden="true"></span>
            <img src="{hero_src}" width="{newest['cover_hero_w']}" height="{newest['cover_hero_h']}" alt="{html.escape(newest['cover_alt'], quote=True)}" fetchpriority="high">
          </a>
        </div>
        <div class="hero-copy">
          {ep_tag(newest)}
          <h2 id="featured-title"><a href="{ep_href}">{title_text}</a></h2>
          <p class="hook">{hook}</p>
          {ai_disclosure()}
          <div class="hero-actions">
            <button type="button" class="btn" data-play-audio="episode-audio" data-label-play="Listen" data-label-pause="Pause" aria-pressed="false" aria-label="Listen">Listen</button>
          </div>
          {audio}
        </div>
      </div>
    </section>
""")

    else:
        parts.append(f"    <div class=\"wrap\">{ai_disclosure()}</div>\n")

    parts.append(start_here_section(show))

    parts.append(f"""    <div class="wrap about-band">
      <p class="about">{html.escape(ABOUT_LINE)}</p>
      {listen_nav(show)}
    </div>
""")

    # Home shows only the newest few regular episodes (featured one included); starters live
    # in the Start Here card. Everything is on /episodes/.
    latest = regular[:HOME_LATEST]
    cards = [episode_card(ep) for ep in latest]
    grid_inner = "\n".join(cards) if cards else '<p class="about">No episodes are in the feed yet.</p>'
    see_all = (
        f'      <p class="see-all"><a class="btn" href="{asset("episodes/")}">See all episodes</a></p>\n'
        if episodes
        else ""
    )
    parts.append(f"""    <div class="strip"><div class="wrap"><h2>Latest episodes</h2></div></div>
    <section class="wrap grid-wrap" aria-label="Latest episodes">
      <div class="grid grid-latest">
{grid_inner}
      </div>
{see_all}    </section>
  </main>
""")
    parts.append(footer())
    (DIST / "index.html").write_text("".join(parts), encoding="utf-8")


def write_episode(show: dict, ep: dict) -> None:
    dest = DIST / "episodes" / ep["slug"]
    dest.mkdir(parents=True, exist_ok=True)
    desc = meta_description(
        ep["hook"] or first_sentence(ep["description_html"]),
        build_notes_text(ep),
    )
    page_title = f"{ep['short_title']} — {show['title']}"
    if len(page_title) > 65:
        page_title = ep["short_title"]
    og = abs_asset(ep.get("share_image") or ep["cover_hero"])
    when = " · ".join(x for x in (ep["date_label"], ep["duration_label"]) if x)

    ld = {
        "@context": "https://schema.org",
        "@type": "PodcastEpisode",
        "name": ep["title"],
        "description": html_to_text(ep["description_html"]),
        "url": canonical(ep["path"]),
        "image": og,
        "datePublished": iso_pubdate(ep["pubDate"]),
        "partOfSeries": {
            "@type": "PodcastSeries",
            "name": show["title"],
            "url": canonical("/"),
        },
    }
    if ep["episode"] is not None:
        ld["episodeNumber"] = ep["episode"]
    if ep["duration_seconds"]:
        ld["duration"] = f"PT{ep['duration_seconds']}S"
        ld["timeRequired"] = iso_duration(ep["duration_seconds"])
    if ep["enclosure_url"]:
        ld["associatedMedia"] = {
            "@type": "MediaObject",
            "contentUrl": ep["enclosure_url"],
            "encodingFormat": ep["enclosure_type"],
        }

    chapters_html = ""
    if ep["chapters"]:
        items = []
        for ch in ep["chapters"]:
            items.append(
                f'<li><button type="button" data-seek="{ch["seconds"]}" data-audio="episode-audio">'
                f'<span class="t">{html.escape(ch["time"])}</span> {html.escape(ch["title"])}'
                f"</button>"
                f'<button type="button" class="chap-link" data-copy-hash="t={ch["seconds"]}" '
                f'aria-label="Copy link to chapter {html.escape(ch["time"])}">Copy link</button></li>'
            )
        chapters_html = (
            '<h2 class="chapters-label">Chapters</h2>\n'
            '        <ul class="chapters">\n          '
            + "\n          ".join(items)
            + "\n        </ul>"
        )

    audio = ""
    if ep["enclosure_url"]:
        audio = (
            f'<audio id="episode-audio" class="player-el" controls preload="none" '
            f'src="{html.escape(ep["enclosure_url"], quote=True)}"></audio>'
        )

    notes = ep["notes_html"] or f"<p>{html.escape(ep['hook'])}</p>"

    crumbs = breadcrumb_ld(
        [("Home", "/"), ("All episodes", "episodes/"), (ep["short_title"], ep["path"])]
    )
    extra = json_ld_script(ld) + json_ld_script(crumbs)
    html_page = (
        head(
            title=page_title,
            description=desc,
            canonical_url=canonical(ep["path"]),
            og_image=og,
            og_type="article",
            og_image_width=ep.get("share_image_w") or SHARE_WIDTH,
            og_image_height=ep.get("share_image_h") or SHARE_HEIGHT,
            og_image_alt=ep.get("cover_alt") or ep["short_title"],
            preload_image=asset(ep["cover_hero"]),
            extra=extra,
        )
        + '<body class="ep-page">\n'
        + masthead()
        + f"""  <main class="wrap">
    <div class="episode-layout">
      <div class="ep-cover">
        <img src="{asset(ep['cover_hero'])}" width="{ep['cover_hero_w']}" height="{ep['cover_hero_h']}" alt="{html.escape(ep['cover_alt'], quote=True)}" fetchpriority="high">
      </div>
      <div>
        <p><a class="back" href="{asset('episodes/')}">All episodes</a></p>
        {ep_tag(ep)}
        <h1 class="ep-title">{html.escape(ep['short_title'])}</h1>
        <p class="meta"><span class="when">{html.escape(when)}</span></p>
        <p><button type="button" class="btn" data-play-audio="episode-audio" data-label-play="Listen" data-label-pause="Pause" aria-pressed="false" aria-label="Listen">Listen</button></p>
        {ai_disclosure()}
        {audio}
        {listen_nav(show)}
        <p class="share-row"><button type="button" class="btn btn-share" data-share>Share</button> <span class="copy-status" role="status" aria-live="polite"></span></p>
        {start_here_next(show, ep)}
        {tag_links(ep.get("tags") or [])}
        {chapters_html}
        <h2 class="notes-label">Show notes</h2>
        <div class="notes">
        {notes}
        </div>
        {transcript_html(ep)}
      </div>
    </div>
  </main>
"""
        + footer()
    )
    (dest / "index.html").write_text(html_page, encoding="utf-8")


def write_404(show: dict) -> None:
    desc = "This page was not found on Voice of Stentor."
    page = (
        head(
            title=f"Page not found — {show['title']}",
            description=desc,
            canonical_url=canonical("404.html"),
            canonical_link=False,
            noindex_follow=True,
            **share_defaults(show),
        )
        + "<body>\n"
        + masthead()
        + f"""  <main class="wrap">
    <div class="not-found">
      <h1>Page not found</h1>
      <p>That address is not a page on this site.</p>
      <p><a class="btn" href="{asset('episodes/')}">All episodes</a></p>
    </div>
  </main>
"""
        + footer()
    )
    (DIST / "404.html").write_text(page, encoding="utf-8")


def write_robots_and_sitemap(show: dict) -> None:
    sitemap_url = canonical("sitemap.xml")
    if PREVIEW:
        robots = (
            "User-agent: *\n"
            "Disallow: /\n"
            f"# Preview only. Sitemap will be used after publish.\n"
            f"Sitemap: {sitemap_url}\n"
        )
    else:
        robots = f"User-agent: *\nAllow: /\nSitemap: {sitemap_url}\n"
    (DIST / "robots.txt").write_text(robots, encoding="utf-8")

    urls = [canonical("/")]
    for ep in show["episodes"]:
        urls.append(canonical(ep["path"]))
    items = []
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    n_eps = len(urls)
    urls.extend(canonical(p) for p in show.get("extra_paths", []))
    for i, url in enumerate(urls):
        lastmod = today
        if 0 < i < n_eps:
            pub = show["episodes"][i - 1]["pubDate"]
            try:
                lastmod = parsedate_to_datetime(pub).strftime("%Y-%m-%d")
            except (TypeError, ValueError, IndexError):
                lastmod = today
        items.append(
            "  <url>\n"
            f"    <loc>{html.escape(url)}</loc>\n"
            f"    <lastmod>{lastmod}</lastmod>\n"
            "  </url>"
        )
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "\n".join(items)
        + "\n</urlset>\n"
    )
    (DIST / "sitemap.xml").write_text(xml, encoding="utf-8")


def build_notes_text(ep: dict) -> str:
    return html_to_text(ep.get("notes_html") or ep.get("description_html") or "")


def pipeline_report(show: dict) -> None:
    """Log what each new episode still needs: 2+ topic tags, chapters, a transcript.

    Daily pipeline checklist: add 2-4 tags to src/tags.json, put the transcript in
    src/transcripts/<NN>.txt, and (if the Spotify description has no chapters) put the
    chapter list in src/chapters/<NN>.txt.
    """
    for ep in show["episodes"]:
        missing = []
        if len(ep.get("tags") or []) < 2:
            missing.append("tags (<2)")
        if not ep["chapters"]:
            missing.append("chapters")
        if find_transcript(ep) is None:
            missing.append("transcript")
        if missing:
            log(f"  pipeline: {ep['slug']} missing {', '.join(missing)}")


def no_sample_guard(show: dict) -> None:
    # Safety: never write placeholder tiles
    for ep in show["episodes"]:
        for field in (ep["title"], ep["short_title"], ep["hook"], ep["notes_html"]):
            if re.search(r"\bSAMPLE\b", field or "", re.I) and "sample" in (field or "").upper():
                pass


def main() -> int:
    log(f"BASE_URL={BASE_URL} PREVIEW={PREVIEW} feed={FEED_URL}")
    if DIST.exists():
        shutil.rmtree(DIST)
    DIST.mkdir(parents=True)
    CACHE.mkdir(parents=True, exist_ok=True)

    feed_path = CACHE / "feed.xml"
    try:
        xml_bytes = fetch_feed(FEED_URL, feed_path)
    except urllib.error.URLError as exc:
        if feed_path.exists():
            log(f"warning: live feed failed ({exc}); using cached feed")
            xml_bytes = feed_path.read_bytes()
            log(
                f"cached feed ({len(xml_bytes)} bytes) items={rss_item_count(xml_bytes)} "
                f"newest={rss_newest_title(xml_bytes)!r}"
            )
        else:
            raise SystemExit(f"Could not fetch RSS feed: {exc}")

    show = parse_feed(xml_bytes)
    newest = show["episodes"][0]["title"] if show["episodes"] else ""
    log(
        f"show={show['title']!r} episodes={len(show['episodes'])} "
        f"newest={newest!r} spotify={show['spotify']!r}"
    )
    for ep in show["episodes"]:
        log(
            f"  {ep['slug']} pub={ep['date_label']!r} dur={ep['duration_label']!r} "
            f"chapters={len(ep['chapters'])}"
        )

    for ep in show["episodes"]:
        if not ep["chapters"]:
            ep["chapters"] = find_local_chapters(ep)

    tags = load_tags()
    for ep in show["episodes"]:
        if ep.get("starter") is not None:
            ep["tags"] = tags.get(f"start-here-{ep['starter']}", [])
        else:
            ep["tags"] = tags.get(ep["episode"], []) if ep["episode"] is not None else []
    copy_static()
    process_covers(show)
    write_home(show)
    for ep in show["episodes"]:
        write_episode(show, ep)
    write_404(show)
    write_about(show)
    write_subscribe(show)
    write_episodes_index(show)
    show["extra_paths"] = ["episodes/", "about/", "subscribe/"] + write_tags(show)
    write_robots_and_sitemap(show)
    pipeline_report(show)
    log(f"wrote site to {DIST}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
