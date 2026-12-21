#!/usr/bin/env python3
"""Rebuild a newspaper EPUB with a flat, direct-to-article CrossPoint TOC."""

from __future__ import annotations

import argparse
import posixpath
import re
import subprocess
import sys
import zipfile
from pathlib import Path
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree as ET

CONTAINER_NS = "urn:oasis:names:tc:opendocument:xmlns:container"
OPF_NS = "http://www.idpf.org/2007/opf"
DC_NS = "http://purl.org/dc/elements/1.1/"
NCX_NS = "http://www.daisy.org/z3986/2005/ncx/"
XHTML_NS = "http://www.w3.org/1999/xhtml"
XML_NS = "http://www.w3.org/XML/1998/namespace"

ET.register_namespace("", OPF_NS)
ET.register_namespace("dc", DC_NS)


def q(ns: str, tag: str) -> str:
    return f"{{{ns}}}{tag}"


def serialize_with_default_namespace(root: ET.Element, namespace: str) -> bytes:
    ET.register_namespace("", namespace)
    data = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    ET.register_namespace("", OPF_NS)
    return data


def clean_text(node: ET.Element | None) -> str:
    if node is None:
        return ""
    return " ".join("".join(node.itertext()).split())


def child_named(parent: ET.Element, local_name: str) -> ET.Element | None:
    wanted = local_name.casefold()
    for child in parent:
        if child.tag.rsplit("}", 1)[-1].casefold() == wanted:
            return child
    return None


def children_named(parent: ET.Element, local_name: str) -> list[ET.Element]:
    wanted = local_name.casefold()
    return [child for child in parent if child.tag.rsplit("}", 1)[-1].casefold() == wanted]


def read_member(book: zipfile.ZipFile, name: str) -> bytes:
    try:
        return book.read(name)
    except KeyError as exc:
        raise ValueError(f"EPUB is missing required member: {name}") from exc


def package_paths(book: zipfile.ZipFile) -> tuple[str, str]:
    container = ET.fromstring(read_member(book, "META-INF/container.xml"))
    rootfile = container.find(f".//{q(CONTAINER_NS, 'rootfile')}")
    if rootfile is None or not rootfile.get("full-path"):
        raise ValueError("Could not find the EPUB package document")
    opf_path = rootfile.get("full-path", "")
    opf = ET.fromstring(read_member(book, opf_path))
    manifest = opf.find(q(OPF_NS, "manifest"))
    if manifest is None:
        raise ValueError("EPUB package has no manifest")
    ncx_path = ""
    for item in manifest.findall(q(OPF_NS, "item")):
        if item.get("media-type") == "application/x-dtbncx+xml":
            ncx_path = posixpath.normpath(posixpath.join(posixpath.dirname(opf_path), item.get("href", "")))
            break
    if not ncx_path:
        raise ValueError("EPUB package has no EPUB 2 NCX navigation file")
    return opf_path, ncx_path


def source_metadata(book: zipfile.ZipFile, opf_path: str) -> tuple[str, str]:
    opf = ET.fromstring(read_member(book, opf_path))
    metadata = opf.find(q(OPF_NS, "metadata"))
    if metadata is None:
        return "Newspaper", "nl"
    creator = clean_text(metadata.find(q(DC_NS, "creator"))) or "Newspaper"
    language = clean_text(metadata.find(q(DC_NS, "language"))) or "nl"
    return creator, language


def resolve_epub_href(base_path: str, href: str) -> str:
    parts = urlsplit(href)
    path = unquote(parts.path)
    return posixpath.normpath(posixpath.join(posixpath.dirname(base_path), path))


def collect_articles(book: zipfile.ZipFile, ncx_path: str) -> tuple[list[dict[str, str]], str]:
    ncx = ET.fromstring(read_member(book, ncx_path))
    navmap = child_named(ncx, "navMap")
    if navmap is None:
        raise ValueError("EPUB NCX has no navMap")

    articles: list[dict[str, str]] = []
    seen: set[str] = set()
    doc_title = child_named(ncx, "docTitle")
    issue_title = clean_text(child_named(doc_title, "text") if doc_title is not None else None) or "Newspaper"

    def walk(point: ET.Element, parent_label: str) -> None:
        nav_label = child_named(point, "navLabel")
        label = clean_text(child_named(nav_label, "text") if nav_label is not None else None)
        content = child_named(point, "content")
        href = content.get("src", "") if content is not None else ""
        full_path = resolve_epub_href(ncx_path, href) if href else ""
        is_article = bool(re.search(r"(?:^|/)article_[^/]+\.html?$", full_path, re.I))

        if is_article and full_path not in seen:
            seen.add(full_path)
            title = label or title_from_document(book, full_path) or Path(full_path).stem
            articles.append({"path": full_path, "section": parent_label, "title": title})
        elif label and not is_article and parent_label == "":
            # Newspaper section entries are the top-level NCX points.
            for child in children_named(point, "navPoint"):
                walk(child, label)
            return

        for child in children_named(point, "navPoint"):
            walk(child, parent_label or label)

    for point in children_named(navmap, "navPoint"):
        walk(point, "")

    if not articles:
        raise ValueError("No article entries found in the EPUB navigation")
    return articles, issue_title


def title_from_document(book: zipfile.ZipFile, path: str) -> str:
    try:
        root = ET.fromstring(read_member(book, path))
    except (ET.ParseError, ValueError):
        return ""
    for node in root.iter(q(XHTML_NS, "h1")):
        title = clean_text(node)
        if title:
            return title
    return ""


def article_document(book: zipfile.ZipFile, article: dict[str, str], source_to_output: dict[str, str]) -> bytes:
    try:
        root = ET.fromstring(read_member(book, article["path"]))
    except ET.ParseError as exc:
        raise ValueError(f"Could not parse article XHTML {article['path']}: {exc}") from exc
    source_body = root.find(f".//{q(XHTML_NS, 'body')}")
    if source_body is None:
        raise ValueError(f"Article has no XHTML body: {article['path']}")

    target_body = ET.Element(q(XHTML_NS, "body"))
    heading = ET.SubElement(target_body, q(XHTML_NS, "h1"), {"class": "article-title"})
    ET.SubElement(heading, q(XHTML_NS, "strong")).text = article["title"]

    bodytext = next((child for child in source_body if child.get("id") == "bodytext"), None)
    source_nodes = list(bodytext) if bodytext is not None else list(source_body)
    for node in source_nodes:
        if node.tag == q(XHTML_NS, "h1") and node.get("id"):
            heading.set("id", node.get("id", ""))
            break
    raw_markup = bodytext.text if bodytext is not None and bodytext.text else ""
    for node in source_nodes:
        if node.get("id") == "header":
            continue
        if node.tag == q(XHTML_NS, "h1"):
            # The first heading is represented by our normalized heading above.
            continue
        raw_markup += ET.tostring(node, encoding="unicode")
    try:
        normalized_markup = subprocess.run(
            ["pandoc", "-f", "html", "-t", "html"],
            input=raw_markup,
            text=True,
            capture_output=True,
            check=True,
        ).stdout
    except FileNotFoundError as exc:
        raise ValueError("pandoc is required to normalize malformed newspaper article markup") from exc
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.strip() or f"exit status {exc.returncode}"
        raise ValueError(f"pandoc could not normalize {article['path']}: {detail}") from exc
    try:
        normalized_root = ET.fromstring(f'<div xmlns="{XHTML_NS}">{normalized_markup}</div>')
    except ET.ParseError as exc:
        raise ValueError(f"pandoc produced invalid markup for {article['path']}: {exc}") from exc
    content = ET.SubElement(target_body, q(XHTML_NS, "div"), {"class": "article-body"})
    block_tags = {"address", "blockquote", "div", "dl", "h1", "h2", "h3", "h4", "h5", "h6", "hr", "ol", "p", "pre", "table", "ul"}
    current_paragraph: ET.Element | None = None

    def append_inline_text(text: str | None) -> None:
        nonlocal current_paragraph
        if not text:
            return
        if current_paragraph is None:
            current_paragraph = ET.SubElement(content, q(XHTML_NS, "p"))
        previous = list(current_paragraph)[-1] if list(current_paragraph) else None
        if previous is None:
            current_paragraph.text = (current_paragraph.text or "") + text
        else:
            previous.tail = (previous.tail or "") + text

    append_inline_text(normalized_root.text)
    for node in list(normalized_root):
        local_name = node.tag.rsplit("}", 1)[-1].casefold()
        if local_name == "section":
            node.tag = q(XHTML_NS, "div")
            local_name = "div"
        if local_name in block_tags:
            current_paragraph = None
            content.append(node)
        else:
            if current_paragraph is None:
                current_paragraph = ET.SubElement(content, q(XHTML_NS, "p"))
            current_paragraph.append(node)
        append_inline_text(node.tail)
        node.tail = None

    for element in content.iter():
        if element.tag == q(XHTML_NS, "section"):
            element.tag = q(XHTML_NS, "div")
        if element.tag == q(XHTML_NS, "img") and "alt" not in element.attrib:
            element.set("alt", "")
        for attribute in list(element.attrib):
            if attribute.startswith("data-"):
                del element.attrib[attribute]

    ids = {element.get("id") for element in target_body.iter() if element.get("id")}
    for element in list(content.iter(q(XHTML_NS, "a"))):
        href = element.get("href", "")
        parts = urlsplit(href)
        if parts.scheme or parts.netloc:
            continue
        if not parts.path and parts.fragment and parts.fragment not in ids:
            parent = next((node for node in content.iter() if element in list(node)), None)
            if parent is not None:
                index = list(parent).index(element)
                parent.remove(element)
                for child in list(element):
                    parent.insert(index, child)
                    index += 1
                if element.text:
                    if index:
                        previous = list(parent)[index - 1]
                        previous.tail = (previous.tail or "") + element.text
                    else:
                        parent.text = (parent.text or "") + element.text
            continue
        if not parts.path:
            continue
        source_target = resolve_epub_href(article["path"], href)
        if source_target in source_to_output:
            element.set("href", source_to_output[source_target] + (f"#{parts.fragment}" if parts.fragment else ""))
        elif re.search(r"(?:^|/)(?:section-[^/]+|contents)\.html?$", source_target, re.I):
            element.set("href", "contents.xhtml")

    root_out = ET.Element(q(XHTML_NS, "html"))
    root_out.set(q(XML_NS, "lang"), "nl")
    head = ET.SubElement(root_out, q(XHTML_NS, "head"))
    title = ET.SubElement(head, q(XHTML_NS, "title"))
    title.text = article["title"]
    ET.SubElement(head, q(XHTML_NS, "link"), {"rel": "stylesheet", "type": "text/css", "href": "style.css"})
    root_out.append(target_body)
    return serialize_with_default_namespace(root_out, XHTML_NS)


def toc_label(article: dict[str, str]) -> str:
    return article["title"].strip()


def group_articles(articles: list[dict[str, str]]) -> list[tuple[str, list[tuple[int, dict[str, str]]]]]:
    groups: list[tuple[str, list[tuple[int, dict[str, str]]]]] = []
    for index, article in enumerate(articles, start=1):
        section = article["section"] or "Artikelen"
        if not groups or groups[-1][0] != section:
            groups.append((section, []))
        groups[-1][1].append((index, article))
    return groups


def article_list(parent: ET.Element, members: list[tuple[int, dict[str, str]]]) -> None:
    ordered = ET.SubElement(parent, q(XHTML_NS, "ol"), {"class": "chapter-list"})
    for index, article in members:
        item = ET.SubElement(ordered, q(XHTML_NS, "li"))
        link = ET.SubElement(item, q(XHTML_NS, "a"), {"href": f"article-{index:03d}.xhtml"})
        link.text = article["title"]


def contents_document(articles: list[dict[str, str]], issue_title: str) -> bytes:
    root = ET.Element(q(XHTML_NS, "html"))
    root.set(q(XML_NS, "lang"), "nl")
    head = ET.SubElement(root, q(XHTML_NS, "head"))
    ET.SubElement(head, q(XHTML_NS, "title")).text = "Inhoud — " + issue_title
    ET.SubElement(head, q(XHTML_NS, "link"), {"rel": "stylesheet", "type": "text/css", "href": "style.css"})
    body = ET.SubElement(root, q(XHTML_NS, "body"))
    ET.SubElement(body, q(XHTML_NS, "h1")).text = issue_title
    ET.SubElement(body, q(XHTML_NS, "p")).text = "Kies een artikel. Elk artikel is ook rechtstreeks beschikbaar in het hoofdstukkenmenu."

    for section, members in group_articles(articles):
        ET.SubElement(body, q(XHTML_NS, "h2")).text = section
        article_list(body, members)
    return serialize_with_default_namespace(root, XHTML_NS)


def ncx_document(articles: list[dict[str, str]], issue_title: str, identifier: str) -> bytes:
    root = ET.Element(q(NCX_NS, "ncx"), {"version": "2005-1"})
    head = ET.SubElement(root, q(NCX_NS, "head"))
    ET.SubElement(head, q(NCX_NS, "meta"), {"name": "dtb:uid", "content": identifier})
    ET.SubElement(head, q(NCX_NS, "meta"), {"name": "dtb:depth", "content": "1"})
    ET.SubElement(head, q(NCX_NS, "meta"), {"name": "dtb:totalPageCount", "content": "0"})
    ET.SubElement(head, q(NCX_NS, "meta"), {"name": "dtb:maxPageNumber", "content": "0"})
    doc_title = ET.SubElement(root, q(NCX_NS, "docTitle"))
    ET.SubElement(doc_title, q(NCX_NS, "text")).text = issue_title
    navmap = ET.SubElement(root, q(NCX_NS, "navMap"))

    for index, article in enumerate(articles, start=1):
        point = ET.SubElement(navmap, q(NCX_NS, "navPoint"), {"id": f"article-{index:03d}", "playOrder": str(index)})
        nav_label = ET.SubElement(point, q(NCX_NS, "navLabel"))
        section = article["section"].strip()
        label = f"{section} — {toc_label(article)}" if section else toc_label(article)
        ET.SubElement(nav_label, q(NCX_NS, "text")).text = label
        ET.SubElement(point, q(NCX_NS, "content"), {"src": f"article-{index:03d}.xhtml"})
    return serialize_with_default_namespace(root, NCX_NS)


def opf_document(issue_title: str, creator: str, language: str, identifier: str, articles: list[dict[str, str]], image_paths: list[str]) -> bytes:
    package = ET.Element(q(OPF_NS, "package"), {"version": "2.0", "unique-identifier": "bookid"})
    metadata = ET.SubElement(package, q(OPF_NS, "metadata"))
    ET.SubElement(metadata, q(DC_NS, "title")).text = issue_title
    ET.SubElement(metadata, q(DC_NS, "creator")).text = creator
    ET.SubElement(metadata, q(DC_NS, "language")).text = language
    ET.SubElement(metadata, q(DC_NS, "identifier"), {"id": "bookid"}).text = identifier

    manifest = ET.SubElement(package, q(OPF_NS, "manifest"))
    ET.SubElement(manifest, q(OPF_NS, "item"), {"id": "ncx", "href": "toc.ncx", "media-type": "application/x-dtbncx+xml"})
    ET.SubElement(manifest, q(OPF_NS, "item"), {"id": "style", "href": "style.css", "media-type": "text/css"})
    ET.SubElement(manifest, q(OPF_NS, "item"), {"id": "contents", "href": "contents.xhtml", "media-type": "application/xhtml+xml"})
    for index in range(1, len(articles) + 1):
        ET.SubElement(manifest, q(OPF_NS, "item"), {"id": f"article-{index:03d}", "href": f"article-{index:03d}.xhtml", "media-type": "application/xhtml+xml"})
    image_types = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".gif": "image/gif", ".svg": "image/svg+xml", ".webp": "image/webp"}
    for index, image_path in enumerate(image_paths, start=1):
        extension = Path(image_path).suffix.lower()
        media_type = image_types.get(extension)
        if media_type:
            ET.SubElement(manifest, q(OPF_NS, "item"), {"id": f"image-{index:04d}", "href": image_path.removeprefix("content/"), "media-type": media_type})
    spine = ET.SubElement(package, q(OPF_NS, "spine"), {"toc": "ncx"})
    ET.SubElement(spine, q(OPF_NS, "itemref"), {"idref": "contents"})
    for article_index in range(1, len(articles) + 1):
        ET.SubElement(spine, q(OPF_NS, "itemref"), {"idref": f"article-{article_index:03d}"})
    return serialize_with_default_namespace(package, OPF_NS)


CSS = """body { font-family: serif; margin: 0.6em; line-height: 1.5; }
h1 { font-size: 1.5em; line-height: 1.25; margin: 0 0 0.9em; }
h1.article-title { font-weight: bold; page-break-before: always; }
h2 { font-size: 1.28em; line-height: 1.25; margin: 1.6em 0 0.7em; }
p { margin: 0.85em 0; }
ol.chapter-list { padding-left: 1.5em; margin: 0 0 1.6em; }
ol.chapter-list li { margin: 1.15em 0; padding-left: 0.15em; }
ol.chapter-list a { text-decoration: none; }
img { max-width: 100%; height: auto; }
table { width: 100%; border-collapse: collapse; }
td, th { padding: 0.15em; }
"""


def convert(source: Path, destination: Path) -> int:
    if source.resolve() == destination.resolve():
        raise ValueError("Output path must differ from the source EPUB")
    if destination.exists():
        raise ValueError(f"Output already exists: {destination} (remove it or choose another path)")
    destination.parent.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(source, "r") as book:
        bad_member = book.testzip()
        if bad_member:
            raise ValueError(f"Source EPUB has a corrupt ZIP member: {bad_member}")
        opf_path, ncx_path = package_paths(book)
        creator, language = source_metadata(book, opf_path)
        articles, issue_title = collect_articles(book, ncx_path)
        source_to_output = {article["path"]: f"article-{index:03d}.xhtml" for index, article in enumerate(articles, 1)}
        image_paths = sorted(member.filename for member in book.infolist() if member.filename.startswith("content/images/") and not member.is_dir())
        date_match = re.search(r"\b20\d{2}-\d{2}-\d{2}\b", issue_title) or re.search(r"\b20\d{2}-\d{2}-\d{2}\b", source.stem)
        date_part = date_match.group(0) if date_match else "undated"
        identifier = f"device-newspaper-{date_part}"

        with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as output:
            output.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
            output.writestr("META-INF/container.xml", f'''<?xml version="1.0" encoding="UTF-8"?>
<container version="1.0" xmlns="{CONTAINER_NS}">
  <rootfiles><rootfile full-path="content/package.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>''')
            output.writestr("content/package.opf", opf_document(issue_title, creator, language, identifier, articles, image_paths))
            output.writestr("content/toc.ncx", ncx_document(articles, issue_title, identifier))
            output.writestr("content/contents.xhtml", contents_document(articles, issue_title))
            output.writestr("content/style.css", CSS)
            for index, article in enumerate(articles, start=1):
                output.writestr(f"content/article-{index:03d}.xhtml", article_document(book, article, source_to_output))
            # Preserve the source's image assets. Original links such as
            # images/foo.jpg remain valid from the rebuilt article location.
            for member in book.infolist():
                if member.filename.startswith("content/images/") and not member.is_dir():
                    output.writestr(member.filename, book.read(member.filename))

    return len(articles)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="source newspaper EPUB")
    parser.add_argument("-o", "--output", type=Path, help="output EPUB (default: INPUT-x4.epub)")
    args = parser.parse_args(argv)
    source = args.input
    destination = args.output or source.with_name(f"{source.stem}-x4.epub")
    try:
        count = convert(source, destination)
    except (OSError, zipfile.BadZipFile, ET.ParseError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"Created {destination} with {count} directly selectable articles")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
