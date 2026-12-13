"""Write an Anki import file for the Badinagean Nomenclature (95.01.01 S-008, 2026-12-13).

The concept notes are the source; the deck is generated, never edited by hand.

    python obsidian_to_anki.py              write the deck to anki_file (config.toml)
    python obsidian_to_anki.py --out X.txt  write it somewhere else

Cards, in index order (templates/index.html), so Anki shows new cards suspension by suspension:
  - Explicate cards: one for every concept with a # Narrower list.
        front "Explicate <name>", back: its narrower concepts in order
  - Concept cards: one for every concept with a # Definition.
        front: the term (and its suspension, small); back: the first ~300 characters
        of the Definition, the same text as the page's meta description, plus a link

Each card's GUID is the note's concept-key (with "-explicate" for explicate cards).
Re-import after editing the vault, with "Existing notes: Update": cards change in
place and keep their review history. A concept that is deleted from the vault
leaves its card in Anki; the script lists nothing about that, so delete it there.

Tags: badinage::<suspension>, so one suspension can be studied as a filtered deck.
"""
import argparse
import re
import sys
import tomllib
from html import escape
from pathlib import Path

import sync_hierarchy
from obsidian_to_jsonld import parse_sections, plain_text
from vc_config import BASE_DIR, CONFIG_FILE, CONCEPT_DIR, DOMAIN, ROOT_CONCEPT_KEY, TEMPLATE_DIR

DECK = "Badinagean Nomenclature"
SECTION_RE = re.compile(r'section\("([A-Za-z0-9_-]{24})",\s*"([^"]+)"')


def anki_file():
    with open(CONFIG_FILE, "rb") as f:
        value = tomllib.load(f).get("anki_file")
    if not value:
        return None
    p = Path(value)
    return p if p.is_absolute() else (BASE_DIR / p).resolve()


def tag_for(display):
    """'The Labyrinth of Reasons' -> 'badinage::labyrinth_of_reasons'"""
    name = re.sub(r"^the\s+", "", display.strip(), flags=re.I).lower()
    return "badinage::" + re.sub(r"[^\w]+", "_", name).strip("_")


def field(text):
    """One Anki field: HTML-escaped, no tabs or newlines."""
    return escape(re.sub(r"\s+", " ", text).strip(), quote=False)


def main():
    parser = argparse.ArgumentParser(description="Write the Anki import file for the Badinagean Nomenclature.")
    parser.add_argument("--out", help="output file (default: anki_file in config.toml)")
    args = parser.parse_args()

    out = Path(args.out) if args.out else anki_file()
    if not out:
        print("❌ No output file: add  anki_file = '...'  to config.toml, or use --out")
        sys.exit(1)

    notes, resolve = sync_hierarchy.load(CONCEPT_DIR)
    by_key = {n.key: n for n in notes.values() if n.key}

    def children(note):
        kids = []
        for name in note.links("narrower"):
            c = resolve(name)
            if c and c.key and c.stem != note.stem:
                kids.append(c)
        return kids

    # Suspensions in index order, from the hand-crafted index template
    template = (TEMPLATE_DIR / "index.html").read_text(encoding="utf-8")
    suspensions = SECTION_RE.findall(template)

    # Walk each suspension depth-first in # Narrower order; a concept reached from
    # two suspensions gets one card with both tags.
    order, tags = [], {}
    def visit(note, tag, seen):
        if note.stem in seen:
            return
        seen.add(note.stem)
        if note.stem not in tags:
            order.append(note)
            tags[note.stem] = []
        if tag not in tags[note.stem]:
            tags[note.stem].append(tag)
        for c in children(note):
            visit(c, tag, seen)

    root = by_key.get(ROOT_CONCEPT_KEY)
    if root:
        order.append(root)
        tags[root.stem] = ["badinage::overview"]
    for key, display in suspensions:
        note = by_key.get(key)
        if not note:
            print(f"⚠️ index.html: no note with key {key} ({display})")
            continue
        visit(note, tag_for(display), set())
    unfiled = [n for n in sorted(by_key.values(), key=lambda n: n.stem.lower()) if n.stem not in tags]
    for n in unfiled:
        order.append(n)
        tags[n.stem] = ["badinage::unfiled"]

    display_of = {key: display for key, display in suspensions}
    tag_display = {tag_for(d): d for _, d in suspensions}
    tag_display["badinage::overview"] = DECK
    rows, no_definition = [], []
    for note in order:
        kids = children(note)
        label = display_of.get(note.key, note.stem)
        tag_str = " ".join(tags[note.stem])
        where = ", ".join(tag_display.get(t, t.split("::")[1]) for t in tags[note.stem])
        link = f'<br><br><a href="{DOMAIN}/latest/{note.key}/">graszp.info</a>'

        definition = plain_text(parse_sections(note.text).get("Definition"))
        if definition:
            front = f"{field(note.stem)}<br><small>{field(where)}</small>"
            rows.append((note.key, front, field(definition) + link, tag_str))
        else:
            no_definition.append(note.stem)

        if kids:
            back = ", ".join(field(c.stem) for c in kids)
            rows.append((f"{note.key}-explicate", f"Explicate {field(label)}", back + link, tag_str))

    header = [
        "#separator:tab",
        "#html:true",
        "#notetype:Basic",
        f"#deck:{DECK}",
        "#guid column:1",
        "#tags column:4",
    ]
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(header) + "\n")
        for r in rows:
            f.write("\t".join(r) + "\n")

    n_explicate = sum(1 for r in rows if r[0].endswith("-explicate"))
    print(f"✅ {len(rows)} cards ({len(rows) - n_explicate} concept, {n_explicate} explicate) -> {out}")
    print(f"   {len(suspensions)} suspensions from templates/index.html")
    if unfiled:
        print(f"ℹ️ {len(unfiled)} concepts under no suspension (tag badinage::unfiled): "
              + ", ".join(n.stem for n in unfiled[:10]) + (" …" if len(unfiled) > 10 else ""))
    if no_definition:
        print(f"ℹ️ {len(no_definition)} concepts have no # Definition, so no concept card: "
              + ", ".join(no_definition[:10]) + (" …" if len(no_definition) > 10 else ""))


if __name__ == "__main__":
    main()
