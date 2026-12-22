"""Write an Anki import file for the Badinagean Nomenclature.

First version 2026-12-13 (95.01.01 S-008); front labels and full definitions
2026-12-21 (94.09.02 S-003).

The concept notes are the source; the deck is generated, never edited by hand.

    python obsidian_to_anki.py              write the deck to anki_file (config.toml)
    python obsidian_to_anki.py --out X.txt  write it somewhere else
    python obsidian_to_anki.py --limit 300  shorten definitions to about 300 characters

Cards, in index order (templates/index.html), so Anki shows new cards suspension by suspension:
  - Explicate cards: one for every concept with a # Definition.
        front "Explicate <name>" (and its suspension, small)
        back: the SKOS Definition in full, plus a link
  - List cards: one for every concept with a # Narrower list.
        front "List the ..."; back: its SKOS Narrower concepts, in order, plus a link
        A triad gets none: its name already gives the answer (recept-aspect-object)

"the" is used for a suspension ("Explicate the Unsayables"), for a concept whose
Definition itself opens with a/an/the ("A sentence is ..."), and for the names in
TAKES_THE. Everything else stands bare ("Explicate time"). To change one label,
add the concept to TAKES_THE or NO_ARTICLE.

Each card's GUID is the note's concept-key (with "-list" for list cards).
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
from obsidian_to_jsonld import jsonld_embed, parse_sections
from vault_clean import MD_LINK, skos_text
from vc_config import BASE_DIR, CONFIG_FILE, CONCEPT_DIR, DOMAIN, ROOT_CONCEPT_KEY, TEMPLATE_DIR

DECK = "Badinagean Nomenclature"
MAGISTERIA = "The Magisteria"   # its members' lists are "categories": "List the WORLD categories"
# Concepts that need "the" although their Definition does not open with an article
TAKES_THE = {
    "badinagean nomenclature", "deistic gambit", "ego gap", "ego toss", "ego trope",
    "first person", "second person", "third person", "protocol sentence",
    "shepherd's crook", "socratic miscarriage", "token illusion",
}
# Concepts that stay bare although their Definition opens with an article
NO_ARTICLE = {"civilization"}
# Suspensions whose heading is not a plural, so "List the Grammar" would read oddly
LIST_AS = {
    "The Labyrinth of Reasons": "the concepts of the Labyrinth of Reasons",
    "The Grammar": "the concepts of the Grammar",
    "The Semantics": "the concepts of the Semantics",
}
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


def quoted(text):
    """A field as Anki reads it: always in quotes, so one that starts with " is safe."""
    return '"' + text.replace('"', '""') + '"'


def definition_text(lines, limit=0):
    """The # Definition as plain text, one line per paragraph or list item. Embedded
    quotations are included, as on the site; a [label](url) keeps only its label."""
    text = skos_text([MD_LINK.sub(r"\1", l) for l in lines or []], embed=jsonld_embed) or ""
    if limit and len(text) > limit:
        text = text[:limit].rsplit(None, 1)[0] + " …"
    return text


def explicate_label(stem, display, definition):
    """What follows "Explicate": a suspension's heading, or the concept's name."""
    if display:
        return re.sub(r"^The\s+", "the ", display)
    if stem.lower() in NO_ARTICLE:
        return stem
    article = re.match(rf"(?:an?|the)\s+{re.escape(stem)}\b", definition, flags=re.I)
    return f"the {stem}" if article or stem.lower() in TAKES_THE else stem


def list_label(stem, display, is_root, is_magisterium):
    """What follows "List"."""
    if is_root:
        return f"the suspensions of the {stem}"
    if display in LIST_AS:
        return LIST_AS[display]
    if display:
        return re.sub(r"^The\s+", "the ", display)
    if is_magisterium:
        return f"the {stem} categories"
    return f"the narrower concepts of {stem}"


def is_triad(stem, kids):
    """True if the concept's name is just its narrower concepts, joined by hyphens."""
    return len(kids) > 1 and sorted(stem.lower().split("-")) == sorted(k.lower() for k in kids)


def main():
    parser = argparse.ArgumentParser(description="Write the Anki import file for the Badinagean Nomenclature.")
    parser.add_argument("--out", help="output file (default: anki_file in config.toml)")
    parser.add_argument("--limit", type=int, default=0, metavar="N",
                        help="shorten definitions to about N characters (default: in full)")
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
    magisteria = {c.stem for key, d in suspensions if d == MAGISTERIA and key in by_key
                  for c in children(by_key[key])}
    explicate, lists, rows, no_definition = 0, 0, [], []
    for note in order:
        kids = children(note)
        display = display_of.get(note.key)
        tag_str = " ".join(tags[note.stem])
        where = ", ".join(tag_display.get(t, t.split("::")[1]) for t in tags[note.stem])
        small = f"<br><small>{field(where)}</small>"
        link = f'<br><br><a href="{DOMAIN}/latest/{note.key}/">graszp.info</a>'

        definition = definition_text(parse_sections(note.text).get("Definition"), args.limit)
        if definition:
            label = explicate_label(note.stem, display, definition)
            back = "<br><br>".join(field(p) for p in definition.split("\n") if p.strip())
            rows.append((note.key, f"Explicate {field(label)}{small}", back + link, tag_str))
            explicate += 1
        else:
            no_definition.append(note.stem)

        if kids and not is_triad(note.stem, [c.stem for c in kids]):
            label = list_label(note.stem, display, note.key == ROOT_CONCEPT_KEY, note.stem in magisteria)
            back = ", ".join(field(c.stem) for c in kids)
            rows.append((f"{note.key}-list", f"List {field(label)}{small}", back + link, tag_str))
            lists += 1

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
            f.write("\t".join(quoted(x) for x in r) + "\n")

    print(f"✅ {len(rows)} cards ({explicate} explicate, {lists} list) -> {out}")
    print(f"   {len(suspensions)} suspensions from templates/index.html")
    if unfiled:
        print(f"ℹ️ {len(unfiled)} concepts under no suspension (tag badinage::unfiled): "
              + ", ".join(n.stem for n in unfiled[:10]) + (" …" if len(unfiled) > 10 else ""))
    if no_definition:
        print(f"ℹ️ {len(no_definition)} concepts have no # Definition, so no explicate card: "
              + ", ".join(no_definition[:10]) + (" …" if len(no_definition) > 10 else ""))


if __name__ == "__main__":
    main()
