#!/usr/bin/env python3
"""Check internal links, required preview bits, and leftover sample copy."""

from __future__ import annotations

import os
import re
import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlparse, unquote

ROOT = Path(__file__).resolve().parent
DIST = ROOT / "dist"
PREVIEW = os.environ.get("PREVIEW", "0").strip().lower() in {"1", "true", "yes"}

AI_DISCLOSURE = "The hosts are AI voices. Teddy picks and checks every topic."


def disclosure_near_player(html: str) -> bool:
    # Look at the visible disclosure element only. The same sentence can also be in
    # the head (JSON-LD/meta) when the RSS description includes it, which is expected.
    audio = html.find("<audio")
    body = html.find("<body")
    line = html.find('class="ai-disclosure"', max(body, 0))
    return audio >= 0 and line >= 0 and abs(line - audio) <= 800


SAMPLE_RE = re.compile(r"\bSAMPLE\b", re.I)
FORBIDDEN_RE = re.compile(r"creators\.spotify\.com", re.I)
ATTRS = {"href", "src", "poster"}


class LinkParser(HTMLParser):
    def __init__(self, page: Path) -> None:
        super().__init__()
        self.page = page
        self.refs: list[tuple[str, str]] = []
        self.text_chunks: list[str] = []
        self.has_noindex = False
        self.has_preview = False
        self.canonical = None
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        ad = {k.lower(): (v or "") for k, v in attrs}
        if tag == "meta" and ad.get("name", "").lower() == "robots":
            if "noindex" in ad.get("content", "").lower():
                self.has_noindex = True
        if tag == "link" and ad.get("rel", "").lower() == "canonical":
            self.canonical = ad.get("href")
        for key in ATTRS:
            if key in ad and ad[key]:
                self.refs.append((key, ad[key]))
        if tag == "title":
            self._in_title = True

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        self.text_chunks.append(data)
        if "Preview only" in data:
            self.has_preview = True


def resolve(page: Path, url: str) -> Path | None:
    if url.startswith(("http://", "https://", "mailto:", "data:", "javascript:")):
        return None
    if url.startswith("#"):
        return page
    path = url.split("#", 1)[0].split("?", 1)[0]
    path = unquote(path)
    if not path:
        return page
    # Site is served under /voiceofstentor/ or /
    for prefix in ("/voiceofstentor/",):
        if path.startswith(prefix):
            path = path[len(prefix) - 1:]  # keep leading slash as site-relative in dist
            path = path.lstrip("/")
            candidate = DIST / path
            return candidate
    if path.startswith("/"):
        candidate = DIST / path.lstrip("/")
        return candidate
    return (page.parent / path).resolve()


def exists(target: Path) -> bool:
    if target.is_file():
        return True
    if target.is_dir() and (target / "index.html").is_file():
        return True
    # trailing-slash pages
    if not target.suffix and (Path(str(target) + ".html")).is_file():
        return True
    if not target.suffix and (Path(str(target)) / "index.html").is_file():
        return True
    return False


def main() -> int:
    if not DIST.exists():
        print("dist/ is missing; run build.py first", file=sys.stderr)
        return 1
    pages = list(DIST.rglob("*.html"))
    errors: list[str] = []
    if not pages:
        errors.append("no HTML pages in dist/")

    required = [
        DIST / "index.html",
        DIST / "404.html",
        DIST / "sitemap.xml",
        DIST / "robots.txt",
        DIST / "favicon.ico",
        DIST / "assets/css/site.css",
        DIST / "assets/js/player.js",
        DIST / "assets/fonts/Oswald-Variable.woff2",
        DIST / "assets/fonts/source-serif-4-latin.woff2",
        DIST / "assets/fonts/source-serif-4-latin-italic.woff2",
    ]
    for p in required:
        if not p.is_file():
            errors.append(f"missing required file: {p.relative_to(DIST)}")

    robots = (DIST / "robots.txt").read_text(encoding="utf-8") if (DIST / "robots.txt").exists() else ""
    if PREVIEW:
        if "Disallow: /" not in robots:
            errors.append("preview robots.txt must disallow crawling")
    else:
        if "Disallow: /" in robots:
            errors.append("robots.txt must not disallow crawling after publish")
        if "Allow: /" not in robots:
            errors.append("robots.txt should allow crawling")
        if "Sitemap: https://voiceofstentor.com/sitemap.xml" not in robots:
            errors.append("robots.txt should point to https://voiceofstentor.com/sitemap.xml")
        cname = (DIST / "CNAME").read_text(encoding="utf-8").strip() if (DIST / "CNAME").exists() else ""
        if cname != "voiceofstentor.com":
            errors.append(f"dist/CNAME should be voiceofstentor.com, got {cname!r}")

    sample_hits = 0
    for page in pages:
        rel = page.relative_to(DIST)
        text = page.read_text(encoding="utf-8")
        parser = LinkParser(page)
        parser.feed(text)

        if SAMPLE_RE.search(text):
            # allow the word only if it appears inside a URL or font name? flag all
            sample_hits += 1
            errors.append(f"{rel}: contains SAMPLE text")
        if FORBIDDEN_RE.search(text):
            errors.append(f"{rel}: contains creators.spotify.com (not allowed)")
        if PREVIEW:
            if not parser.has_noindex:
                errors.append(f"{rel}: preview page is missing noindex")
            if not parser.has_preview:
                errors.append(f"{rel}: preview page is missing the Preview only banner")
        else:
            if parser.has_noindex and str(rel) != "404.html":
                errors.append(f"{rel}: still has noindex; this is a published build")
            if parser.has_preview:
                errors.append(f"{rel}: still has a Preview only banner")
            if "Preview only" in text:
                errors.append(f"{rel}: still contains Preview only")
        if parser.canonical and not parser.canonical.startswith("https://voiceofstentor.com/"):
            errors.append(f"{rel}: canonical is not on voiceofstentor.com: {parser.canonical}")
        if 'thesniki5-web.github.io' in text:
            errors.append(f"{rel}: still points at the github.io origin")
        if "totinmypack.com" in text.lower() or "totin my pack" in text.lower():
            errors.append(f"{rel}: still mentions Totin My Pack")
        def meta_content(attr: str, value: str) -> str | None:
            m = re.search(
                rf'<meta[^>]+{attr}="{re.escape(value)}"[^>]+content="([^"]*)"',
                text,
            )
            if not m:
                m = re.search(
                    rf'<meta[^>]+content="([^"]*)"[^>]+{attr}="{re.escape(value)}"',
                    text,
                )
            return m.group(1) if m else None
        required = [
            ("property", "og:title"),
            ("property", "og:description"),
            ("property", "og:type"),
            ("property", "og:url"),
            ("property", "og:site_name"),
            ("property", "og:image"),
            ("property", "og:image:secure_url"),
            ("property", "og:image:type"),
            ("property", "og:image:width"),
            ("property", "og:image:height"),
            ("property", "og:image:alt"),
            ("name", "twitter:card"),
            ("name", "twitter:title"),
            ("name", "twitter:description"),
            ("name", "twitter:image"),
            ("name", "twitter:image:alt"),
            ("name", "twitter:site"),
        ]
        tags = {f"{a}:{v}": meta_content(a, v) for a, v in required}
        for key, val in tags.items():
            if not val:
                errors.append(f"{rel}: missing {key}")
        if tags.get("property:og:site_name") not in (None, "Voice of Stentor"):
            errors.append(f"{rel}: og:site_name should be Voice of Stentor")
        if tags.get("name:twitter:card") not in (None, "summary_large_image"):
            errors.append(f"{rel}: twitter:card should be summary_large_image")
        if tags.get("name:twitter:site") not in (None, "@VoiceOfStentor"):
            errors.append(f"{rel}: twitter:site should be @VoiceOfStentor")
        if tags.get("property:og:image:type") not in (None, "image/jpeg"):
            errors.append(f"{rel}: og:image:type should be image/jpeg")
        if tags.get("property:og:image:width") not in (None, "1200"):
            errors.append(f"{rel}: og:image:width should be 1200, got {tags.get('property:og:image:width')!r}")
        if tags.get("property:og:image:height") not in (None, "630"):
            errors.append(f"{rel}: og:image:height should be 630, got {tags.get('property:og:image:height')!r}")
        og_image = tags.get("property:og:image") or ""
        tw_image = tags.get("name:twitter:image") or ""
        for label, url in (("og:image", og_image), ("twitter:image", tw_image), ("og:image:secure_url", tags.get("property:og:image:secure_url") or "")):
            if not url:
                continue
            if ".webp" in url.lower():
                errors.append(f"{rel}: {label} still uses webp ({url})")
            if not url.startswith("https://voiceofstentor.com/covers/") or not url.endswith("-share-wide.jpg"):
                errors.append(f"{rel}: {label} should be a live-domain -share-wide.jpg, got {url!r}")
            rel_path = urlparse(url).path.lstrip("/")
            share_file = DIST / rel_path
            if url.startswith("https://voiceofstentor.com/") and not share_file.is_file():
                errors.append(f"{rel}: {label} file missing at {rel_path}")
        rel_s = rel.as_posix()
        if rel_s in {"index.html", "about/index.html", "subscribe/index.html", "episodes/index.html"}:
            if og_image and not og_image.endswith("/covers/show-share-wide.jpg"):
                errors.append(f"{rel}: home/About/Subscribe should use the show share image, got {og_image!r}")
        if rel_s.startswith("episodes/") and rel_s.endswith("/index.html") and rel_s != "episodes/index.html":
            slug = Path(rel_s).parent.name
            expected = f"https://voiceofstentor.com/covers/{slug}-share-wide.jpg"
            if og_image and og_image != expected:
                errors.append(f"{rel}: episode share image should be {expected}, got {og_image!r}")
        nav = re.search(r'<nav class="site-nav"[^>]*>(.*?)</nav>', text, re.S)
        if not nav:
            errors.append(f"{rel}: missing site nav")
        else:
            items = re.findall(r'<a\s[^>]*href="([^"]+)"[^>]*>([^<]*)</a>', nav.group(1))
            if not items or items[0][1].strip() != "Home":
                errors.append(f"{rel}: Home is not the first site-nav item")
            elif items[0][0] != "/":
                errors.append(f"{rel}: Home nav href should be /, got {items[0][0]!r}")
            home_tag = re.search(r'<a[^>]*>Home</a>', nav.group(1))
            on_home = rel.as_posix() == "index.html"
            has_current = bool(home_tag and 'aria-current="page"' in home_tag.group(0))
            if on_home and not has_current:
                errors.append(f"{rel}: Home nav item should have aria-current on the home page")
            if not on_home and has_current:
                errors.append(f"{rel}: Home should not have aria-current off the home page")
        if not re.search(r'<a class="brand" href="/"', text):
            errors.append(f"{rel}: masthead title/logo should link to /")
        rel_s = rel.as_posix()
        if rel_s == "index.html" or rel_s.startswith("episodes/"):
            if "https://open.spotify.com/show/" not in text:
                errors.append(f"{rel}: missing Listen on Spotify link")
        if "application/ld+json" not in text and rel.as_posix() in {"index.html"}:

            errors.append(f"{rel}: missing podcast JSON-LD")
        if 'preload="none"' not in text and rel.as_posix() == "index.html":
            if "<audio" in text and 'preload="none"' not in text:
                errors.append(f"{rel}: audio is missing preload='none'")

        for kind, url in parser.refs:
            if url.startswith(("http://", "https://", "mailto:", "data:")):
                if url.startswith("https://creators.spotify.com"):
                    errors.append(f"{rel}: forbidden listen link {url}")
                continue
            if url.startswith("#"):
                continue
            target = resolve(page, url)
            if target is None:
                continue
            try:
                target.relative_to(DIST)
            except ValueError:
                # may resolve outside; still check
                pass
            if not exists(target):
                errors.append(f"{rel}: broken {kind} -> {url}")

        if "<audio" in text and 'controls' not in text:
            errors.append(f"{rel}: audio element is missing controls")

    # Episode pages should exist when the feed has items
    episode_dirs = [p for p in (DIST / "episodes").glob("*") if p.is_dir()] if (DIST / "episodes").exists() else []
    for d in episode_dirs:
        if not (d / "index.html").is_file():
            errors.append(f"episode folder {d.name} has no index.html")
        page = (d / "index.html").read_text(encoding="utf-8") if (d / "index.html").exists() else ""
        if "data-seek" not in page and "Chapters" in page:
            errors.append(f"episodes/{d.name}/: chapters are not seek buttons")
        if AI_DISCLOSURE not in page:
            errors.append(f"episodes/{d.name}/: missing AI disclosure line")
        if not re.search(r'<a class="back" href="/episodes/">All episodes</a>', page):
            errors.append(f"episodes/{d.name}/: All episodes back link should point to /episodes/")
        if "Pick any episode" in page and not re.search(r'<a href="/episodes/">Pick any episode</a>', page):
            errors.append(f"episodes/{d.name}/: Pick any episode should point to /episodes/")
        if "<audio" in page and not disclosure_near_player(page):
            errors.append(f"episodes/{d.name}/: AI disclosure is not next to the player")
        # Transcripts are optional; if a numbered file exists, the section must be present and closed.
        ep_num = None
        m = re.match(r"ep-(\d+)-", d.name)
        if m:
            ep_num = int(m.group(1))
        transcript_file = None
        tdir = ROOT / "src" / "transcripts"
        if ep_num is not None and tdir.is_dir():
            for cand in (
                tdir / f"{ep_num:02d}.txt",
                tdir / f"{ep_num}.txt",
                tdir / f"ep-{ep_num:02d}.txt",
            ):
                if cand.is_file() and cand.stat().st_size > 0:
                    transcript_file = cand
                    break
        sm = re.match(r"start-here-(\d+)-", d.name)
        if sm and tdir.is_dir():
            cand = tdir / f"start-here-{int(sm.group(1))}.txt"
            if cand.is_file() and cand.stat().st_size > 0:
                transcript_file = cand
        if transcript_file is not None:
            if "<details" not in page or "Read the transcript" not in page:
                errors.append(f"episodes/{d.name}/: missing transcript section")
            if re.search(r"<details[^>]*\sopen\b", page, re.I):
                errors.append(f"episodes/{d.name}/: transcript section should start closed")
        elif "Read the transcript" in page:
            errors.append(f"episodes/{d.name}/: transcript section present without a transcript file")
        if 'property="og:image"' not in page:
            errors.append(f"episodes/{d.name}/: missing og:image")

    home = DIST / "index.html"
    if home.is_file():
        text = home.read_text(encoding="utf-8")
        if AI_DISCLOSURE not in text:
            errors.append("index.html: missing AI disclosure line")
        if "<audio" in text and not disclosure_near_player(text):
            errors.append("index.html: AI disclosure is not next to the latest-episode player")

    about = DIST / "about" / "index.html"
    if about.is_file():
        text = about.read_text(encoding="utf-8")
        if AI_DISCLOSURE not in text:
            errors.append("about/index.html: missing AI disclosure line")
        elif text.count(AI_DISCLOSURE) != 1:
            errors.append("about/index.html: AI disclosure should appear once (in the body, not also in the footer)")

    not_found = DIST / "404.html"
    if not_found.is_file():
        text404 = not_found.read_text(encoding="utf-8")
        if not re.search(r'<a class="btn" href="/episodes/">All episodes</a>', text404):
            errors.append("404.html: All episodes button should point to /episodes/")

    if errors:
        print(f"LINK CHECK FAILED ({len(errors)} issues):")
        for e in errors:
            print(" -", e)
        return 1
    print(f"LINK CHECK PASSED ({len(pages)} pages, no broken internal links)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
