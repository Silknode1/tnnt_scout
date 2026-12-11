#!/usr/bin/env python3
"""Add repos featured in new episodes of The Next New Thing to the index.

Reads the channel's public RSS feed (latest 15 uploads, no key needed), finds GitHub links in
each video description, and merges them into data/repos.json and data/episodes.json:
  - a repo already in the index gets the episode added (times_featured, first_featured updated;
    a scout find that the show then features stops counting as a "new find")
  - a repo not in the index is added from the GitHub API, with its category from Jev when
    TYPESAFE_API_KEY is set (otherwise "Uncategorized", to be labeled later)
Running it twice changes nothing: episodes and links already recorded are skipped.

Usage (from the repo root):
  python scout/episodes.py                   # live: fetch the feed
  python scout/episodes.py --feed-file f.xml # a saved feed (tests)
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import constants as C  # noqa: E402

import scout  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
NS = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015",
      "media": "http://search.yahoo.com/mrss/"}
GH_LINK = re.compile(r"https?://(?:www\.)?github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)")
SKIP_OWNERS = {"sponsors", "orgs", "features", "topics", "marketplace", "apps", "settings", "collections", "trending"}


# ---------------- feed ----------------
def fetch_feed() -> str:
    req = urllib.request.Request(C.EPISODE_FEED_URL, headers={"User-Agent": "tnnt-scout"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8")


def parse_feed(xml: str) -> list[dict]:
    root = ET.fromstring(xml)
    out = []
    for e in root.findall("a:entry", NS):
        stats = e.find("media:group/media:community/media:statistics", NS)
        out.append({
            "video_id": e.findtext("yt:videoId", default="", namespaces=NS),
            "title": e.findtext("a:title", default="", namespaces=NS),
            "published_at": e.findtext("a:published", default="", namespaces=NS),
            "description": e.findtext("media:group/media:description", default="", namespaces=NS),
            "view_count": int(stats.get("views", 0)) if stats is not None else None,
        })
    return out


def extract_repos(description: str) -> list[dict]:
    """GitHub repo links in a description, with the label before each link and the nearest section header above it."""
    section, found, seen = "", [], set()
    for line in description.splitlines():
        s = line.strip()
        if s and not GH_LINK.search(s) and not s.startswith("-") and "http" not in s and len(s) < 80 and not re.match(r"^\d\d:\d\d", s):
            section = s.rstrip(":")
        for m in GH_LINK.finditer(s):
            owner, repo = m.group(1), re.sub(r"\.git$", "", m.group(2)).rstrip(".")
            if owner.lower() in SKIP_OWNERS or owner.lower() in C.EPISODE_SKIP_OWNERS:
                continue
            slug = f"{owner}/{repo}"
            if slug.lower() in seen:
                continue
            seen.add(slug.lower())
            label = re.sub(r"^\d+[.)]\s*", "", s[: m.start()].strip(" -•:*\u2013\u2014")).strip(" -:")
            found.append({"slug": slug, "label": label[:120], "section": section[:80]})
    return found


# ---------------- merge ----------------
def lookup(slug: str) -> dict | None:
    """GitHub repo metadata; follows renames (the API answers with the new full_name). None if gone."""
    try:
        return scout.gh_get(f"/repos/{slug}")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def new_record(slug: str, link: dict, it: dict | None) -> dict:
    if it is None:
        return {"slug": slug, "url": f"https://github.com/{slug}", "labels": [link["label"]] if link["label"] else [],
                "moved_from": [], "link_source": "link in video description", "found_on_github": False,
                "description": None, "stars": None, "forks": None, "language": None, "license": None, "topics": [],
                "last_push": None, "created": None, "archived": False, "homepage": None, "times_featured": 0,
                "first_featured": None, "episodes": [], "category": "Uncategorized", "tags": [],
                "summary": link["label"] or None, "replaces": None, "is_new": False, "why_fit": None, "discovery_type": None}
    lic = (it.get("license") or {}).get("spdx_id")
    moved = [slug] if it["full_name"].lower() != slug.lower() else []
    return {"slug": it["full_name"], "url": it["html_url"], "labels": [link["label"]] if link["label"] else [],
            "moved_from": moved, "link_source": "link in video description", "found_on_github": True,
            "description": it.get("description"), "stars": it["stargazers_count"], "forks": it["forks_count"],
            "language": it.get("language"), "license": lic if lic and lic != "NOASSERTION" else None,
            "topics": it.get("topics") or [], "last_push": (it.get("pushed_at") or "")[:10] or None,
            "created": (it.get("created_at") or "")[:10] or None, "archived": bool(it.get("archived")),
            "homepage": it.get("homepage"), "times_featured": 0, "first_featured": None, "episodes": [],
            "category": "Uncategorized", "tags": (it.get("topics") or [])[:4], "summary": it.get("description"),
            "replaces": None, "is_new": False, "why_fit": None, "discovery_type": None}


def add_episode(rec: dict, ep: dict, link: dict) -> bool:
    if any(e["video_id"] == ep["video_id"] for e in rec.get("episodes") or []):
        return False
    rec.setdefault("episodes", []).append({"video_id": ep["video_id"], "title": ep["title"], "date": ep["published_at"][:10],
                                           "url": f"https://www.youtube.com/watch?v={ep['video_id']}",
                                           "views": ep.get("view_count"), "section": link["section"]})
    rec["episodes"].sort(key=lambda e: e["date"])
    rec["times_featured"] = len(rec["episodes"])
    rec["first_featured"] = rec["episodes"][0]["date"]
    if link["label"] and link["label"] not in (rec.get("labels") or []):
        rec.setdefault("labels", []).append(link["label"])
    if rec.get("is_new"):  # a scout or adjacent find that the show has now featured
        rec["is_new"] = False
        rec["link_source"] = "link in video description"
    return True


def categorize(recs: list[dict], client=None) -> None:
    """Jev picks the category for repos the show just featured; summaries stay the repo's own description."""
    cands = [{"slug": r["slug"], "description": r["description"], "topics": r["topics"], "language": r["language"],
              "homepage": r["homepage"], "readme": scout.readme_excerpt(r["slug"]) if client is None else ""}
             for r in recs if r["found_on_github"]]
    if not cands:
        return
    scout.judge_all(cands, client=client)
    by = {c["slug"]: c for c in cands}
    for r in recs:
        j = by.get(r["slug"], {}).get("jev")
        if j and j["nouls"]["injection"] <= C.INJECTION_BLOCK:
            r["category"] = j["category"]


def ingest(db: dict, episodes: list[dict], feed: list[dict], fetch=lookup) -> tuple[list[dict], list[dict]]:
    """Merge feed entries into db/episodes in place. Returns (new episodes with repos, new repo records)."""
    idx = {}
    for r in db["repos"]:
        idx[r["slug"].lower()] = r
        for m in r.get("moved_from") or []:
            idx[m.lower()] = r
    known = {e["video_id"] for e in episodes}
    new_eps, new_recs = [], []
    for ep in sorted(feed, key=lambda e: e["published_at"]):
        if ep["video_id"] in known:
            continue
        links = extract_repos(ep["description"])
        if not links:
            continue
        for link in links:
            rec = idx.get(link["slug"].lower())
            if rec is None:
                rec = new_record(link["slug"], link, fetch(link["slug"]))
                if rec["slug"].lower() in idx:  # renamed repo that is already indexed under its new name
                    rec = idx[rec["slug"].lower()]
                else:
                    db["repos"].append(rec)
                    new_recs.append(rec)
                    idx[rec["slug"].lower()] = idx[link["slug"].lower()] = rec
            add_episode(rec, ep, link)
        episodes.append({"video_id": ep["video_id"], "title": ep["title"], "published_at": ep["published_at"],
                         "view_count": ep.get("view_count"), "url": f"https://www.youtube.com/watch?v={ep['video_id']}",
                         "resource_link": None, "repo_count": len(links)})
        known.add(ep["video_id"])
        new_eps.append(ep)
    return new_eps, new_recs


def run(argv: list[str] | None = None, client=None) -> dict:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--db", default=str(ROOT / "data" / "repos.json"))
    ap.add_argument("--episodes", default=str(ROOT / "data" / "episodes.json"))
    ap.add_argument("--feed-file", help="a saved RSS feed instead of fetching it (tests)")
    ap.add_argument("--no-jev", action="store_true", help="leave new repos Uncategorized")
    a = ap.parse_args(argv)

    scout.load_dotenv()
    db = json.loads(Path(a.db).read_text())
    episodes = json.loads(Path(a.episodes).read_text())
    feed = parse_feed(Path(a.feed_file).read_text() if a.feed_file else fetch_feed())
    fetch = (lambda s: None) if a.feed_file else lookup
    new_eps, new_recs = ingest(db, episodes, feed, fetch=fetch)
    if new_recs and not a.no_jev and (client is not None or os.environ.get("TYPESAFE_API_KEY")):
        try:
            categorize(new_recs, client=client)
        except Exception as e:  # a Jev outage must not lose the episode data
            print(f"Jev categorization skipped: {type(e).__name__}")
    if new_eps:
        episodes.sort(key=lambda e: e["published_at"])
        db["generated"] = dt.date.today().isoformat()
        Path(a.db).write_text(json.dumps(db, indent=1))
        Path(a.episodes).write_text(json.dumps(episodes, indent=1, ensure_ascii=False))
    summary = {"feed_entries": len(feed), "new_episodes": len(new_eps), "new_repos": len(new_recs)}
    print(f"{summary['feed_entries']} feed entries · {summary['new_episodes']} new episodes with repos · {summary['new_repos']} new repos")
    return summary


if __name__ == "__main__":
    run()
