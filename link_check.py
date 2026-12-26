"""Link check for the Badinagean Nomenclature (95.01.01 S-008, P-009, 2026-12-13).

    python link_check.py              vault and local build of the version in config.toml
    python link_check.py --external   also fetch every external URL (slow: a minute or two)

Writes link_check_report.txt next to this script and prints a summary.

Vault side (the concept notes, published sections only):
  - [[links]] that match no concept. The generator turns these into plain text
    without a warning, so they never show up as broken on the site.
  - [[note#heading]] links: the generator looks up "note#heading" as a concept
    name, so these are dropped too.
  - Definitions that open with a pronoun ("It", "This", "We" …): the first ~300
    characters become the page's meta description and must stand alone.
  - Work backlog: every line tagged #Rewrite, #Edit, #Cite, #Index or #Thesis, by
    tag, and every untagged item under # Work in Progress (2026-12-15).
Site side (<site_dir>/<version>/, the site-level pages and the IRI pages):
  - every href and src that points inside graszp.info must exist in the local build;
    /latest/<x> is checked as /<version>/<x>, as the Amplify rule redirects it
  - #fragments on internal links must match an id on the target page
  - external links are listed; with --external each one is fetched
"""
import argparse
import re
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlparse, unquote, quote, urlsplit, urlunsplit
from http.client import HTTPException
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

import sync_hierarchy
from vault_clean import publishable_sections
from vc_config import BASE_DIR, CONCEPT_DIR, DOMAIN, SITE_DIR, VERSION, OUTPUT_DIR

REPORT = BASE_DIR / "link_check_report.txt"
WIKI = re.compile(r"(?<!!)\[\[([^\]]+)\]\]")
PRONOUN = re.compile(r"^(it|its|this|that|these|those|they|their|we|our|he|his|she|her)\b", re.I)
TASK_TAGS = ("Rewrite", "Edit", "Cite", "Index", "Thesis")
TASK_TAG = re.compile(r"(?<![\w`])#(" + "|".join(TASK_TAGS) + r")\b", re.I)
HOST = urlparse(DOMAIN).netloc


# --- vault side -------------------------------------------------------------

def check_vault():
    notes, resolve = sync_hierarchy.load(CONCEPT_DIR)
    unresolved, heading_links, pronouns = [], [], []
    for n in sorted(notes.values(), key=lambda n: n.stem.lower()):
        if not n.key:
            continue
        sections = publishable_sections(n.text)
        for heading, lines in sections.items():
            for line in lines:
                for inner in WIKI.findall(line):
                    target = inner.split("|", 1)[0].strip()
                    if "#" in target:
                        heading_links.append(f"{n.stem} [{heading}]: [[{inner}]]")
                        continue
                    c = resolve(target)
                    if not (c and c.key):
                        unresolved.append(f"{n.stem} [{heading}]: [[{inner}]]")
        definition = sections.get("Definition")
        if definition:
            first = definition[0].lstrip("-*+> ").strip()
            if PRONOUN.match(first):
                pronouns.append(f"{n.stem}: {first[:90]}")
    return unresolved, heading_links, pronouns


def check_backlog():
    """Tagged task lines anywhere in a concept note, and untagged # Work in Progress items."""
    notes, _ = sync_hierarchy.load(CONCEPT_DIR)
    tagged, untagged = defaultdict(list), []
    for n in sorted(notes.values(), key=lambda n: n.stem.lower()):
        heading = None
        for raw in n.text.splitlines():
            line = raw.strip()
            if line.startswith("# "):
                heading = line[2:].strip()
                continue
            text = re.sub(r"`[^`]*`", "", line)
            tags = {t.capitalize() for t in TASK_TAG.findall(text)}
            item = re.sub(r"^[-*+]\s*(\[.\]\s*)?", "", line)[:140]
            if tags:
                for t in tags:
                    tagged[t].append(f"{n.stem}: {item}")
            elif heading and heading.lower() == "work in progress" and re.match(r"^[-*+]\s", line):
                untagged.append(f"{n.stem}: {item}")
    return tagged, untagged


# --- site side --------------------------------------------------------------

class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links, self.ids = [], set()

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if a.get("id"):
            self.ids.add(a["id"])
        if tag == "a" and a.get("name"):
            self.ids.add(a["name"])
        for attr in ("href", "src"):
            if a.get(attr) and not (tag == "link" and a.get("rel") in ("canonical", "alternate")):
                self.links.append((tag, a[attr]))


def parse(path):
    p = Links()
    p.feed(path.read_text(encoding="utf-8", errors="replace"))
    return p


def site_pages():
    """The version folder, plus unversioned pages (site-level and permanent IRI pages)."""
    pages = list(OUTPUT_DIR.rglob("*.html"))
    version_re = re.compile(r"^\d+\.\d+\.\d+$")
    for p in SITE_DIR.rglob("*.html"):
        rel = p.relative_to(SITE_DIR).parts
        if rel and not version_re.match(rel[0]) and ".git" not in rel:
            pages.append(p)
    return pages


def url_of(path):
    rel = path.relative_to(SITE_DIR).as_posix()
    if rel.endswith("index.html"):
        rel = rel[: -len("index.html")]
    return f"{DOMAIN}/{rel}"


def local_file(url):
    """Local file for a graszp.info URL, or None if it would not exist."""
    path = unquote(urlparse(url).path)
    if path.startswith("/latest/"):
        path = f"/{VERSION}/" + path[len("/latest/"):]
    f = SITE_DIR / path.lstrip("/")
    if path.endswith("/") or f.is_dir():
        f = f / "index.html"
    return f if f.is_file() else None


def check_site():
    broken, bad_fragment, external = [], [], defaultdict(set)
    ids_cache = {}
    pages = site_pages()
    for page in pages:
        base = url_of(page)
        for tag, link in parse(page).links:
            if link.startswith(("mailto:", "tel:", "javascript:", "data:")):
                continue
            url = urljoin(base, link)
            u = urlparse(url)
            where = f"{page.relative_to(SITE_DIR).as_posix()}: {link}"
            if u.scheme in ("http", "https") and u.netloc != HOST:
                external[url.split("#")[0]].add(page.relative_to(SITE_DIR).as_posix())
                continue
            if link.startswith("#") and not u.fragment:
                continue
            target = local_file(url)
            if not target:
                broken.append(where)
                continue
            if u.fragment and target.suffix == ".html":
                if target not in ids_cache:
                    ids_cache[target] = parse(target).ids
                if unquote(u.fragment) not in ids_cache[target]:
                    bad_fragment.append(where)
    return len(pages), broken, bad_fragment, external


def encoded(url):
    """Percent-encode spaces and other unsafe characters in the path and query, as a browser does."""
    s = urlsplit(url)
    return urlunsplit((s.scheme, s.netloc, quote(s.path, safe="/%:@!$&'()*+,;=~"),
                       quote(s.query, safe="/%:@!$&'()*+,;=?~"), ""))


def fetch(url):
    headers = {"User-Agent": "Mozilla/5.0 (link check for graszp.info)"}
    try:
        with urlopen(Request(encoded(url), headers=headers), timeout=20) as r:
            return url, r.status, ""
    except HTTPError as e:
        return url, e.code, str(e.reason)
    except (URLError, TimeoutError, OSError, ValueError, HTTPException) as e:
        # ValueError and HTTPException cover malformed URLs (InvalidURL, bad hosts):
        # report them as failures instead of stopping the whole run
        return url, None, f"{type(e).__name__}: {getattr(e, 'reason', e)}"


# --- report -----------------------------------------------------------------

def section(out, title, items):
    out.append(f"\n## {title} ({len(items)})")
    out.extend(f"- {i}" for i in items)


def main():
    parser = argparse.ArgumentParser(description="Link check for the nomenclature (vault and local build).")
    parser.add_argument("--external", action="store_true", help="fetch every external URL")
    args = parser.parse_args()

    if not OUTPUT_DIR.is_dir():
        print(f"❌ No local build of {VERSION} at {OUTPUT_DIR}")
        sys.exit(1)

    unresolved, heading_links, pronouns = check_vault()
    n_pages, broken, bad_fragment, external = check_site()
    tagged, untagged = check_backlog()

    out = [f"# Link check, version {VERSION}", f"{n_pages} pages in {SITE_DIR}"]
    targets = defaultdict(int)
    for u in unresolved:
        targets[re.search(r"\[\[([^\]|]+)", u.split(": ", 1)[1]).group(1).strip()] += 1
    section(out, "Vault: unresolved link targets, most frequent first (create the concept, fix the link, or leave as text)",
            [f"{t}  ({n})" for t, n in sorted(targets.items(), key=lambda x: (-x[1], x[0].lower()))])
    section(out, "Vault: [[links]] that match no concept (published as plain text)", unresolved)
    section(out, "Vault: [[note#heading]] links (published as plain text)", heading_links)
    section(out, "Vault: Definitions that open with a pronoun (meta description)", pronouns)
    out.append("\n# Work backlog (concept notes)")
    out.append(", ".join(f"#{t} {len(tagged.get(t, []))}" for t in TASK_TAGS)
               + f", untagged Work in Progress items {len(untagged)}")
    for t in TASK_TAGS:
        section(out, f"Backlog: #{t}", tagged.get(t, []))
    section(out, "Backlog: untagged items under # Work in Progress", untagged)
    out.append("\n# Site")
    section(out, "Site: internal links with no file in the local build", sorted(set(broken)))
    section(out, "Site: internal links whose #fragment matches no id", sorted(set(bad_fragment)))

    failed = []
    if args.external:
        print(f"🌐 Fetching {len(external)} external URLs …")
        with ThreadPoolExecutor(max_workers=8) as pool:
            for url, status, reason in pool.map(fetch, sorted(external)):
                if status is None or status >= 400:
                    pages = sorted(external[url])
                    failed.append(f"{status or 'no answer'} {reason} {url}  (on {len(pages)} pages, e.g. {pages[0]})")
        section(out, "External: URLs that failed (check by hand: some sites refuse scripts)", failed)
    section(out, "External: every URL, with the number of pages that link to it",
            [f"{url}  ({len(p)})" for url, p in sorted(external.items())])

    REPORT.write_text("\n".join(out) + "\n", encoding="utf-8", newline="\n")
    print(f"✅ {n_pages} pages checked -> {REPORT.name}")
    print(f"   vault: {len(unresolved)} unresolved [[links]] to {len(targets)} targets, {len(heading_links)} heading links, "
          f"{len(pronouns)} pronoun openings")
    print("   backlog: " + ", ".join(f"#{t} {len(tagged.get(t, []))}" for t in TASK_TAGS)
          + f", untagged WIP {len(untagged)}")
    print(f"   site: {len(set(broken))} broken internal links, {len(set(bad_fragment))} bad fragments, "
          f"{len(external)} external URLs" + (f", {len(failed)} failed" if args.external else ""))


if __name__ == "__main__":
    main()
