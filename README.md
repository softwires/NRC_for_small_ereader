# NRC for a small e-reader

Convert newspaper EPUBs into editions that are easier to navigate on small e-readers, including the XTEINK X4 Classic running CrossPoint.

The converter creates a direct chapter entry for each article, adds the newspaper section to the chapter label, and groups direct article links on a readable contents page. Each article is a separate EPUB spine item. Its bold title starts on a new page, with the article text in a separate block below it. Source images and basic book metadata are retained.

## Requirements

- macOS or Linux with `uv`
- Python 3.12, launched by `uv`
- Pandoc on `PATH` for normalizing source article markup
- EPUBCheck (optional, for validating generated EPUBs)

No third-party Python packages are required. EPUBCheck is not needed to run the converter.

## Usage

Run the shell wrapper with an input newspaper EPUB:

```sh
./make_device_epub.sh newspaper.epub
```

The default output is `newspaper-x4.epub` in the input file's directory. To choose another destination:

```sh
./make_device_epub.sh newspaper.epub --output output/edition.epub
```

The converter refuses to overwrite an existing output. Remove or rename that file before rerunning.

You can also call the Python helper through `uv` directly:

```sh
uv run --python 3.12 python3 make_device_epub.py newspaper.epub
```

## Input format

The converter expects an EPUB 2 package with an NCX table of contents. Article destinations in the NCX should point to separate XHTML or HTML files named `article_*.html` or `article_*.htm`. Article images stored under `content/images/` are copied into the output.

Article order, titles, and section labels come from the NCX. If an NCX title is empty, the converter falls back to the article's first nonempty `h1`, then its filename.

## Validation

To check the generated EPUB package with EPUBCheck:

```sh
epubcheck newspaper-x4.epub
```

EPUBCheck verifies the package structure. Rendering and button navigation should also be checked on the target reader and firmware.

## Files

- `make_device_epub.sh` is the shell entry point.
- `make_device_epub.py` parses the source EPUB and builds the output.

Input EPUBs and generated EPUBs are ignored by Git.
