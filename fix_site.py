#!/usr/bin/env python3
"""
fix_site.py - mechanical SEO fixes for stepchangeanalysis.com (steps 1-3)

  1. Sitemap: drops redirect / noindex / missing pages, adds indexable pages
     that are missing, and writes the home page as https://stepchangeanalysis.com/
  2. Links that point at redirect pages are changed to point at the final page
     (redirect chains are followed; the redirect's #section anchor is kept)
  3. Links to index.html are changed to the home page itself

DRY RUN BY DEFAULT - nothing is changed until you add --apply.

    python fix_site.py .              # show what would change
    python fix_site.py . --apply      # make the changes (backs up first)

Commit to git before --apply. A backup copy of every changed file is also
written to a folder NEXT TO the site folder (not inside it, so it is never
published). A full list of changes is written to fix_site_changes.csv.

Only <a href="..."> links in .html files are rewritten. Canonical tags and the
redirect pages themselves are left alone. Any .js file that mentions index.html
or a redirect page is listed for you to check by hand.

Standard library only.
"""
import argparse
import csv
import os
import posixpath
import re
import shutil
import sys
from datetime import date, datetime
from fnmatch import fnmatch
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit
import xml.etree.ElementTree as ET

SITE = "https://stepchangeanalysis.com/"
HOSTS = {"stepchangeanalysis.com", "www.stepchangeanalysis.com"}
SKIP_DIRS = {".git", ".idea", "node_modules", "venv", ".venv", "__pycache__"}

# Header/footer fragments whose links are relative to the page that includes them
PARTIAL_DIRS = {"partials"}

# Never put these in the sitemap, even if they look indexable.
# Remove a line if you DO want that page indexed.
SITEMAP_EXCLUDE = [
    "partials/*", "assets/*", "tools/*",
    "404.html", "google*.html",
    "search.html", "search-test.html", "search-component.html",
    "link-snippets.html", "rca-diagram-rewrite.html",
    "strategic-bot.html",           # orphan, 217 words - your call
    "western-electric-rules.html",  # orphan, not finished? - your call
]

SM_NS = "http://www.sitemaps.org/schemas/sitemap/0.9"
A_TAG = re.compile(r"<a\b[^>]*>", re.I | re.S)
HREF = re.compile(r"""(\bhref\s*=\s*)(["'])(.*?)\2""", re.I | re.S)


class HeadParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.robots, self.canonical, self.refresh = "", "", ""

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "meta":
            if a.get("name", "").lower() in ("robots", "googlebot"):
                self.robots += " " + a.get("content", "").lower()
            if a.get("http-equiv", "").lower() == "refresh":
                self.refresh = a.get("content", "")
        elif tag == "link" and "canonical" in a.get("rel", "").lower().split():
            self.canonical = a.get("href", "").strip()


def read(p):
    with open(p, encoding="utf-8", errors="replace", newline="") as f:
        return f.read()


def write(p, text):
    with open(p, "w", encoding="utf-8", newline="") as f:
        f.write(text)


def page_url(rel):
    if rel == "index.html":
        return SITE
    if rel.endswith("/index.html"):
        return SITE + rel[: -len("index.html")]
    return SITE + rel


def base_url(rel):
    """URL that relative links in this file are resolved against."""
    if rel.split("/")[0] in PARTIAL_DIRS:
        return SITE
    return page_url(rel)


def split_internal(href, base):
    """(site path, fragment) for an internal link, else None."""
    h = href.strip()
    if not h or h.startswith(("#", "mailto:", "tel:", "javascript:", "data:")):
        return None
    p = urlsplit(urljoin(base, h))
    if p.scheme not in ("http", "https") or p.hostname not in HOSTS:
        return None
    return unquote(p.path).lstrip("/"), p.fragment, p.query


def resolve(path, files):
    if path in ("", "index.html"):
        cands = ["index.html"]
    elif path.endswith("/"):
        cands = [path + "index.html"]
    else:
        cands = [path, path + ".html", path + "/index.html"]
    for c in cands:
        if c in files:
            return c
    return None


def public_path(rel):
    """Path as it should appear in a URL: index.html -> '' / 'dir/'."""
    if rel == "index.html":
        return ""
    if rel.endswith("/index.html"):
        return rel[: -len("index.html")]
    return rel


def make_href(original, src_rel, target_rel, fragment, query):
    """Write the new link in the same style as the original (absolute or relative)."""
    tail = (("?" + query) if query else "") + (("#" + fragment) if fragment else "")
    tpath = public_path(target_rel)
    o = original.strip()
    if o.lower().startswith(("http://", "https://", "//")):
        return SITE + tpath + tail
    if o.startswith("/"):
        return "/" + tpath + tail
    src_dir = "" if src_rel.split("/")[0] in PARTIAL_DIRS else posixpath.dirname(src_rel)
    if tpath == "" or tpath.endswith("/"):
        rel = posixpath.relpath(tpath or ".", src_dir or ".")
        rel = "./" if rel == "." else rel.rstrip("/") + "/"
    else:
        rel = posixpath.relpath(tpath, src_dir or ".")
    return rel + tail


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("site", nargs="?", default=".", help="local site folder")
    ap.add_argument("--apply", action="store_true", help="actually change files (default is a dry run)")
    ap.add_argument("--no-sitemap", action="store_true", help="skip step 1")
    ap.add_argument("--no-links", action="store_true", help="skip steps 2 and 3")
    args = ap.parse_args()

    root = Path(args.site).resolve()
    if not root.is_dir():
        sys.exit(f"Not a folder: {root}")

    files = set()
    for f in root.rglob("*"):
        if f.is_file() and not any(p in SKIP_DIRS for p in f.relative_to(root).parts):
            files.add(f.relative_to(root).as_posix())
    html = sorted(f for f in files if f.lower().endswith((".html", ".htm")))
    if "index.html" not in files:
        sys.exit(f"No index.html in {root} - is this the site folder?")

    # ---- classify pages
    info = {}
    for rel in html:
        hp = HeadParser()
        hp.feed(read(root / rel))
        d = {"status": "INDEXABLE", "to": None, "frag": ""}
        if hp.refresh:
            m = re.search(r"url\s*=\s*['\"]?([^'\";]+)", hp.refresh, re.I)
            s = split_internal(m.group(1), page_url(rel)) if m else None
            d["status"] = "REDIRECT"
            if s:
                d["to"], d["frag"] = resolve(s[0], files), s[1]
        elif "noindex" in hp.robots:
            d["status"] = "NOINDEX"
            if hp.canonical:
                s = split_internal(hp.canonical, page_url(rel))
                t = resolve(s[0], files) if s else None
                if t and t != rel:
                    d["status"], d["to"] = "MOVED", t
        elif hp.canonical:
            s = split_internal(hp.canonical, page_url(rel))
            t = resolve(s[0], files) if s else None
            if t and t != rel:
                d["status"], d["to"] = "CANONICAL", t
        info[rel] = d

    def final(rel):
        """Follow redirects / moved pages to the page that should be linked."""
        frag, seen = "", set()
        while rel in info and info[rel]["status"] in ("REDIRECT", "MOVED") and info[rel]["to"]:
            if rel in seen:
                return None, ""
            seen.add(rel)
            frag = info[rel]["frag"] or frag
            rel = info[rel]["to"]
        return rel, frag

    changes = []        # (file, old, new, reason)
    new_text = {}

    # ---- steps 2 and 3: links
    if not args.no_links:
        for rel in html:
            if info[rel]["status"] in ("REDIRECT", "MOVED"):
                continue
            text = read(root / rel)

            def fix_a(m_a):
                tag = m_a.group(0)

                def fix_href(m):
                    old = m.group(3)
                    s = split_internal(old, base_url(rel))
                    if not s:
                        return m.group(0)
                    path, frag, query = s
                    t = resolve(path, files)
                    if t is None:
                        return m.group(0)
                    reason = None
                    if t in info and info[t]["status"] in ("REDIRECT", "MOVED"):
                        dest, rfrag = final(t)
                        if not dest:
                            return m.group(0)
                        reason = f"was a redirect ({t})"
                        t, frag = dest, (rfrag or frag)
                    if t == "index.html" or t.endswith("/index.html"):
                        if path.endswith("index.html"):
                            reason = reason or "index.html -> home"
                    if not reason:
                        return m.group(0)
                    new = make_href(old, rel, t, frag, query)
                    if new == old:
                        return m.group(0)
                    changes.append((rel, old, new, reason))
                    return m.group(1) + m.group(2) + new + m.group(2)

                return HREF.sub(fix_href, tag)

            updated = A_TAG.sub(fix_a, text)
            if updated != text:
                new_text[rel] = updated

    # ---- step 1: sitemap
    sm_path = root / "sitemap.xml"
    sm_new, sm_report = None, []
    if not args.no_sitemap:
        old_entries = []    # (loc, {lastmod, changefreq, priority})
        if sm_path.exists():
            try:
                tree = ET.parse(sm_path)
                for u in tree.getroot():
                    rec = {}
                    for c in u:
                        tag = c.tag.split("}")[-1]
                        if tag in ("loc", "lastmod", "changefreq", "priority") and c.text:
                            rec[tag] = c.text.strip()
                        elif tag not in ("loc", "lastmod", "changefreq", "priority"):
                            sm_report.append(f"  note: <{tag}> inside a <url> will not be kept")
                    if rec.get("loc"):
                        old_entries.append(rec)
            except ET.ParseError as e:
                sys.exit(f"Could not read sitemap.xml: {e}")
        excluded = lambda r: any(fnmatch(r, pat) for pat in SITEMAP_EXCLUDE)
        keep, seen = [], set()
        for rec in old_entries:
            s = split_internal(rec["loc"], SITE)
            t = resolve(s[0], files) if s else None
            if t is None:
                sm_report.append(f"  REMOVE  {rec['loc']}  (no such page)")
                continue
            if info.get(t, {}).get("status", "INDEXABLE") != "INDEXABLE":
                sm_report.append(f"  REMOVE  {rec['loc']}  ({info[t]['status'].lower()})")
                continue
            if excluded(t):
                sm_report.append(f"  REMOVE  {rec['loc']}  (in SITEMAP_EXCLUDE)")
                continue
            if t in seen:
                sm_report.append(f"  REMOVE  {rec['loc']}  (duplicate)")
                continue
            seen.add(t)
            loc = page_url(t)
            if loc != rec["loc"]:
                sm_report.append(f"  CHANGE  {rec['loc']}  ->  {loc}")
            rec = dict(rec, loc=loc)
            keep.append(rec)
        for rel in html:
            if rel in seen or info[rel]["status"] != "INDEXABLE" or excluded(rel):
                continue
            mtime = date.fromtimestamp((root / rel).stat().st_mtime).isoformat()
            keep.append({"loc": page_url(rel), "lastmod": mtime})
            sm_report.append(f"  ADD     {page_url(rel)}")
        lines = ['<?xml version="1.0" encoding="UTF-8"?>', f'<urlset xmlns="{SM_NS}">']
        for rec in keep:
            lines.append("  <url>")
            for k in ("loc", "lastmod", "changefreq", "priority"):
                if k in rec:
                    v = rec[k].replace("&", "&amp;").replace("<", "&lt;")
                    lines.append(f"    <{k}>{v}</{k}>")
            lines.append("  </url>")
        lines.append("</urlset>\n")
        sm_new = "\n".join(lines)
        sm_report.insert(0, f"Sitemap: {len(old_entries)} entries -> {len(keep)}")

    # ---- JS files to check by hand
    js_hits = []
    watch = ["index.html"] + [r for r in html if info[r]["status"] in ("REDIRECT", "MOVED")]
    for rel in sorted(f for f in files if f.endswith(".js")):
        t = read(root / rel)
        found = sorted({w for w in watch if w in t})
        if found:
            js_hits.append((rel, found))

    # ---- report
    mode = "APPLYING" if args.apply else "DRY RUN - nothing changed"
    print(f"\n{mode}   site: {root}\n")
    if not args.no_sitemap:
        print("\n".join(sm_report) + "\n")
    if not args.no_links:
        by_reason = {}
        for c in changes:
            key = "index.html -> home" if c[3].startswith("index") else c[3]
            by_reason[key] = by_reason.get(key, 0) + 1
        print(f"Links: {len(changes)} changes in {len(new_text)} files")
        for k, v in sorted(by_reason.items(), key=lambda x: -x[1]):
            print(f"  {v:>4}  {k}")
        for c in changes[:12]:
            print(f"    {c[0]}:  {c[1]}  ->  {c[2]}")
        if len(changes) > 12:
            print(f"    ... {len(changes) - 12} more in fix_site_changes.csv")
    if js_hits:
        print("\nCheck these .js files by hand (not changed):")
        for rel, found in js_hits:
            print(f"  {rel}: mentions {', '.join(found)}")

    out_csv = root.parent / "fix_site_changes.csv"
    with open(out_csv, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["file", "old_href", "new_href", "reason"])
        w.writerows(changes)
    print(f"\nChange list: {out_csv}")

    if not args.apply:
        print("\nRe-run with --apply to make these changes.\n")
        return

    backup = root.parent / f"{root.name}_backup_{datetime.now():%Y%m%d_%H%M%S}"
    to_write = dict(new_text)
    if sm_new is not None:
        to_write["sitemap.xml"] = sm_new
    for rel, text in to_write.items():
        src = root / rel
        if src.exists():
            dst = backup / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        write(src, text)
    print(f"\nWrote {len(to_write)} files. Backups in: {backup}\n")


if __name__ == "__main__":
    main()
