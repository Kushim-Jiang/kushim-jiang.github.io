#!/usr/bin/env python3
"""Turn a build of the Mongolian documentation into the archive this site serves.

The documentation lives in the `Kushim-Jiang/mongolian` repository and is published at
https://mongolian.kushim.workers.dev/. That host is unreachable from some networks, so
this site keeps a copy of it under `mongolian/`, which GitHub Pages publishes as part of
the user site.

The source is the documentation's own build, made with `SITE_BASE=/mongolian/` so that
its internal URLs already point at `/mongolian/`. Three adjustments make the result a
plain Jekyll subtree, which is all this site needs:

* the build's asset directory is named `_astro`, and Jekyll skips every path whose name
  begins with an underscore, so the directory is renamed `assets` and the references to
  it in the pages, the stylesheets and the scripts are rewritten;
* the base path is left alone: `/mongolian/` is where the directory is served from;
* an archive banner is injected into every page: which copy this is, and when it was
  taken, with a link to the current version. It borrows the styling of Starlight's own
  banner — the accent strip the documentation renders for a page's `banner` frontmatter,
  `.sl-banner` — so it looks like part of the site rather than a note. Jekyll has no
  banner of its own, and the archive pages carry no front matter for a layout to read,
  so the markup and the style are emitted by this script.

Only the standard library is used, so the workflow can run it with the system Python.

The build is staged in a temporary directory and only replaces an existing archive when
something other than Pagefind's search index changed. Pagefind names and shards its
index files non-deterministically, so without this a scheduled rebuild of an unchanged
site would keep committing a different index (Pagefind/pagefind#1395).

Usage:

    python3 archive_mongolian.py --source dist --dest mongolian --date 2026-12-01
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import re
import shutil
import sys
import tempfile
from pathlib import Path

ASSET_DIR = "_astro"
ASSET_DIR_REPLACED = "assets"
BANNER_CLASS = "mn-archive-banner"
TEXT_SUFFIXES = {
    ".html",
    ".css",
    ".js",
    ".json",
    ".svg",
    ".xml",
    ".txt",
    ".webmanifest",
}

BANNER_STYLE = """<style>
.%(cls)s{--__banner-text:var(--sl-color-banner-text,var(--sl-color-text-invert));padding:var(--sl-nav-pad-y) var(--sl-nav-pad-x);background-color:var(--sl-color-banner-bg,var(--sl-color-bg-accent));color:var(--__banner-text);line-height:var(--sl-line-height-headings);text-align:center;text-wrap:balance;box-shadow:var(--sl-shadow-sm)}
.%(cls)s a{color:var(--__banner-text);text-decoration:underline!important}
@media print{.%(cls)s{display:none}}
</style>
""" % {"cls": BANNER_CLASS}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--source",
        required=True,
        type=Path,
        help="the documentation build (its `dist/`, built with SITE_BASE=/mongolian/)",
    )
    parser.add_argument(
        "--dest",
        required=True,
        type=Path,
        help="the directory to write, such as `mongolian/` in this site",
    )
    parser.add_argument(
        "--date",
        default=datetime.date.today().isoformat(),
        help="the date the copy is taken, as YYYY-MM-DD (default: today)",
    )
    parser.add_argument(
        "--origin",
        default="https://mongolian.kushim.workers.dev/",
        help="the address the copy was taken from",
    )
    return parser.parse_args()


def readable_date(iso: str) -> str:
    """`2026-12-01` as `1 December 2026`, spelled out for the banner."""
    day = datetime.date.fromisoformat(iso)
    return f"{day.day} {day.strftime('%B %Y')}"


def banner(iso: str, origin: str) -> str:
    """The archive notice, as one element, styled by `BANNER_STYLE`."""
    host = re.sub(r"^https?://", "", origin).rstrip("/")
    return (
        f'<div class="{BANNER_CLASS}" role="note">'
        f"<strong>Archive</strong> · This is a static copy, taken on "
        f'<time datetime="{iso}">{readable_date(iso)}</time>, of the documentation '
        f'published at <a href="{origin}">{host}</a>. The current version is there.'
        f"</div>"
    )


def copy_tree(source: Path, dest: Path) -> None:
    """Copy the build, renaming the asset directory on the way."""
    dest.mkdir(parents=True)
    for entry in source.iterdir():
        target = dest / (ASSET_DIR_REPLACED if entry.name == ASSET_DIR else entry.name)
        if entry.is_dir():
            shutil.copytree(entry, target)
        else:
            shutil.copy2(entry, target)


def is_search_index_churn(rel: Path) -> bool:
    """Whether a file in the archive is part of Pagefind's volatile search index."""
    parts = rel.parts
    if not parts or parts[0] != "pagefind":
        return False
    if len(parts) == 2 and parts[1] == "pagefind-entry.json":
        return True
    if len(parts) == 2 and rel.suffix == ".pf_meta":
        return True
    return len(parts) >= 3 and parts[1] == "index"


def file_digest(path: Path) -> bytes:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.digest()


def only_search_index_differs(old: Path, new: Path) -> bool:
    """Whether two archives are identical apart from Pagefind's search index."""
    old_digests = {
        path.relative_to(old): file_digest(path)
        for path in old.rglob("*")
        if path.is_file()
    }
    new_digests = {
        path.relative_to(new): file_digest(path)
        for path in new.rglob("*")
        if path.is_file()
    }
    for rel in set(old_digests) | set(new_digests):
        if is_search_index_churn(rel):
            continue
        if old_digests.get(rel) != new_digests.get(rel):
            return False
    return True


def is_text(path: Path) -> bool:
    return path.suffix.lower() in TEXT_SUFFIXES


def rewrite_asset_references(text: str) -> str:
    """Point every reference at the renamed asset directory."""
    return text.replace(f"{ASSET_DIR}/", f"{ASSET_DIR_REPLACED}/")


def insert_before(html: str, marker: str, fragment: str) -> str:
    """Insert `fragment` at the first `marker`; leave the text alone if it is absent."""
    index = html.find(marker)
    if index < 0:
        return html
    return html[:index] + fragment + html[index:]


def insert_after_tag(html: str, tag: str, fragment: str) -> str:
    """Insert `fragment` just after the first `<tag ...>` opening tag."""
    match = re.search(rf"<{tag}\b[^>]*>", html)
    if match is None:
        return html
    return html[: match.end()] + fragment + html[match.end() :]


NOTICE_TAG = f'<div class="{BANNER_CLASS}"'


def inject_banner(html: str, notice: str) -> str:
    """Add the notice to a page: its style in the head, the notice above the title.

    The notice goes before the first content panel, which is where the page title sits,
    so a banner the page sets for itself (Starlight's `banner` frontmatter, rendered as
    `.sl-banner` at the top of the same column) keeps its place and the archive notice
    follows it. A page without a content panel, or without a `main`, still gets one.
    """
    if NOTICE_TAG in html:
        return html
    html = insert_before(html, "</head>", BANNER_STYLE)
    html = insert_before(html, '<div class="content-panel"', notice)
    if NOTICE_TAG not in html:
        html = insert_after_tag(html, "main", notice)
    if NOTICE_TAG not in html:  # a page without a `main`, such as a redirect page
        html = insert_after_tag(html, "body", notice)
    return html


def check_jekyll_safe(dest: Path) -> None:
    """Jekyll silently drops names beginning with an underscore, a dot or a tilde.

    A dropped name would publish a page without its assets, so the script refuses to
    leave one behind rather than let the archive break quietly.
    """
    unsafe = [
        path
        for path in dest.rglob("*")
        if path.name[0] in {"_", ".", "~", "#"}
    ]
    if unsafe:
        names = ", ".join(sorted(str(path.relative_to(dest)) for path in unsafe))
        raise SystemExit(f"Jekyll would drop these paths: {names}")


def main() -> int:
    args = parse_args()
    source: Path = args.source
    dest: Path = args.dest

    if not (source / "index.html").is_file():
        raise SystemExit(f"{source} does not look like a built site: no index.html")
    if not (source / ASSET_DIR).is_dir():
        raise SystemExit(f"{source} has no {ASSET_DIR}/ directory")

    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix=f".{dest.name}.", dir=dest.parent
    ) as temporary:
        staged = Path(temporary) / dest.name
        copy_tree(source, staged)

        pages = 0
        rewritten = 0
        notice = banner(args.date, args.origin)
        for path in staged.rglob("*"):
            if not path.is_file() or not is_text(path):
                continue
            text = path.read_text(encoding="utf-8")
            new_text = rewrite_asset_references(text)
            if path.suffix.lower() == ".html":
                new_text = inject_banner(new_text, notice)
                pages += 1
            if new_text != text:
                path.write_text(new_text, encoding="utf-8")
                rewritten += 1

        check_jekyll_safe(staged)

        if dest.exists() and only_search_index_differs(dest, staged):
            print(
                f"{dest}: only the Pagefind search index changed; "
                "keeping the existing archive."
            )
            return 0

        if dest.exists():
            shutil.rmtree(dest)
        staged.rename(dest)

    files = sum(1 for path in dest.rglob("*") if path.is_file())
    print(
        f"{dest}: {files} files, {pages} pages, {rewritten} rewritten, "
        f"archive dated {args.date}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
